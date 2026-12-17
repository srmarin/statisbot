"""LLM gateway.

One adapter covers every OpenAI-compatible provider, so OpenRouter, Groq or a
local server differ only in configuration. What this layer adds is the part that
matters operationally:

* candidate models come from the ZDR catalog, cheapest first;
* requests carry ``provider.zdr``, ``data_collection: deny`` and a price-sorted
  routing preference capped by the role's maximum price;
* failures advance to the next model, with a circuit breaker per model;
* every call reserves its worst-case cost in ``llm_usage`` before it is sent,
  and the monthly cap refuses work whose reservation would not fit;
* long conversations are map-reduced so a busy day cannot blow the context.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Protocol, cast

import httpx

from statisbot.config import RoleConfig, Settings
from statisbot.db.connection import Database
from statisbot.domain.models import Message
from statisbot.domain.roasts import ROAST_SYSTEM
from statisbot.domain.time import iso_utc
from statisbot.services.catalog import ModelCatalog

logger = logging.getLogger(__name__)


class Role(StrEnum):
    FAST = "fast"
    SMART = "smart"
    GAME = "game"


class Purpose(StrEnum):
    """What a call was for, recorded in ``llm_usage.purpose``."""

    SUMMARY = "summary"
    ROAST = "roast"
    GAME = "game"


class LLMFailure(StrEnum):
    """Why a call produced nothing, for a caller that wants to say so."""

    BUDGET = "budget"
    NO_MODEL = "no_model"
    PROVIDER = "provider"
    TIMEOUT = "timeout"


MAX_TEXT_CHARS = 500
# One short paragraph, before REASONING_HEADROOM.
ROAST_MAX_TOKENS = 160
# Added to every call's max_tokens. Reasoning models spend completion tokens
# thinking before they write, and with a tight limit they run out and answer
# with nothing. Only used tokens are billed, the prompts are what keep the text
# short, and the reservation counts this in full.
REASONING_HEADROOM = 1_000
# timeout_seconds suits short answers. One that may be long, such as everybody's
# fate in a full /sobrevive, gets a second per this many tokens of its limit:
# about 50s there, which still leaves time for another model in the deadline.
TOKENS_PER_TIMEOUT_SECOND = 80
FAILURE_THRESHOLD = 3
COOLDOWN = timedelta(minutes=5)
# How long a reserved-but-unfinished call keeps counting against the budget.
# A crashed or cancelled call leaves its reservation behind; the next call
# deletes it once this window has passed.
RESERVATION_TTL = timedelta(hours=1)
# Finish reasons that mean the provider did not produce the text we asked for.
# Counting them as a failure makes the gateway fail over instead of returning an
# empty paragraph (or a tool-call payload) as if it were a summary.
UNUSABLE_FINISH_REASONS = frozenset({"tool_calls", "content_filter"})

FINAL_SYSTEM = (
    "Eres el cronista de un grupo de amigos en Telegram. Resumes conversaciones "
    "en español, con tono cercano y algo de guasa, sin inventar nada y sin "
    "adjetivos publicitarios. Máximo 100 palabras. No uses markdown."
)
CHUNK_SYSTEM = (
    "Resume este trozo de conversación en dos frases, en español, sin inventar nada y sin markdown."
)
REDUCE_SYSTEM = (
    "Te doy resúmenes parciales de una conversación. Escribe el resumen final "
    "en español, cercano y algo gamberro, de 100 palabras como máximo. No uses "
    "markdown."
)


@dataclass(frozen=True, slots=True)
class Completion:
    text: str
    # ``None`` means the provider did not report usage, which is different from
    # a genuine zero. The gateway prices such a call from the request instead of
    # recording it as free.
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    # Filled in by the provider adapter when it knows them. ``cost`` is the
    # exact amount charged, which is the only reliable figure when a preset
    # hides the underlying model.
    model: str | None = None
    cost: float | None = None
    # "stop" for a normal answer; "tool_calls" or "content_filter" mean the text
    # is missing or truncated, so the gateway treats it as a failed attempt.
    finish_reason: str | None = None


class ChatClient(Protocol):
    async def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        extra_body: dict[str, Any],
    ) -> Completion: ...


class UnusableCompletion(RuntimeError):
    """The provider answered, but not with text a summary can use."""


class OpenRouterClient:
    """OpenAI-compatible adapter for OpenRouter.

    The underlying ``AsyncOpenAI`` is created on first use, inside the running
    loop, and closed by :meth:`aclose`. Constructing it eagerly at startup
    binds an HTTP client to a loop that does not exist yet.
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        app_url: str,
        app_title: str,
        timeout: float,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._app_url = app_url
        self._app_title = app_title
        self._timeout = timeout
        # Injected only by tests (``httpx.MockTransport``). Production leaves it
        # ``None`` and the SDK builds its own client on first use.
        self._http_client = http_client
        self._client: Any | None = None

    def _client_instance(self) -> Any:
        if self._client is None:
            from openai import AsyncOpenAI

            self._client = AsyncOpenAI(
                api_key=self._api_key,
                base_url=self._base_url,
                timeout=self._timeout,
                max_retries=0,  # the gateway owns retries and failover
                default_headers={"HTTP-Referer": self._app_url, "X-Title": self._app_title},
                # The SDK types this parameter as its vendored ``httpx2``
                # client; the API is httpx-compatible, and production passes
                # ``None`` anyway.
                http_client=cast("Any", self._http_client),
            )
        return self._client

    async def complete(
        self,
        *,
        model: str,
        system: str,
        user: str,
        temperature: float,
        max_tokens: int,
        extra_body: dict[str, Any],
    ) -> Completion:
        response = await self._client_instance().chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
            extra_body=extra_body,
            timeout=max(self._timeout, max_tokens / TOKENS_PER_TIMEOUT_SECOND),
        )
        choice = response.choices[0]
        usage = response.usage
        return Completion(
            text=(choice.message.content or "").strip(),
            prompt_tokens=int(usage.prompt_tokens) if usage is not None else None,
            completion_tokens=int(usage.completion_tokens) if usage is not None else None,
            model=response.model,
            cost=_usage_cost(usage),
            finish_reason=choice.finish_reason,
        )

    async def aclose(self) -> None:
        client = self._client
        self._client = None
        if client is None:
            return
        close = getattr(client, "aclose", None) or getattr(client, "close", None)
        if close is None:
            return
        result = close()
        if inspect.isawaitable(result):
            await result


class LLMGateway:
    """Implements the :class:`~statisbot.services.summarizer.Summarizer` contract."""

    def __init__(
        self,
        *,
        settings: Settings,
        db: Database,
        catalog: ModelCatalog,
        client: ChatClient,
    ) -> None:
        self._settings = settings
        self._db = db
        self._catalog = catalog
        self._client = client
        self._failures: dict[str, int] = {}
        self._blocked_until: dict[str, datetime] = {}
        # Serialises "read committed spend, then reserve" so two concurrent
        # summaries cannot both see the same remaining budget.
        self._budget_lock = asyncio.Lock()
        # Last failure per purpose. Two chats failing at once may read each
        # other's reason; it only picks the wording of an apology.
        self._last_failure: dict[Purpose, LLMFailure] = {}

    # -- public ------------------------------------------------------------

    async def summarize(
        self,
        messages: Sequence[Message],
        *,
        chat_id: int | None = None,
    ) -> str | None:
        # The deadline covers the whole flow: a map-reduce run makes several
        # calls, and any one of them can be slow. Exceeding it costs only the
        # paragraph; the caller still renders the statistics report.
        deadline = self._settings.llm.summary_deadline_seconds
        try:
            async with asyncio.timeout(deadline):
                return await self._summarize(messages, chat_id=chat_id)
        except TimeoutError:
            logger.warning(
                "summary for chat %s exceeded its %.1fs deadline; skipping the LLM paragraph",
                chat_id,
                deadline,
            )
            return None

    async def _summarize(
        self,
        messages: Sequence[Message],
        *,
        chat_id: int | None,
    ) -> str | None:
        # Store filter, not just "has text": a legacy service row can carry
        # text and must never reach a third-party provider.
        usable = [
            message
            for message in messages
            if message.visible and message.kind.storable and message.text
        ]
        if not usable:
            return None

        limit = self._settings.llm.max_messages_per_summary
        usable = usable[-limit:]

        chunk_size = self._settings.llm.chunk_size
        if len(usable) <= chunk_size:
            return await self._complete(
                role=Role.FAST,
                system=FINAL_SYSTEM,
                user=_transcript(usable),
                chat_id=chat_id,
                temperature=0.3,
                max_tokens=400,
            )

        partial: list[str] = []
        for start in range(0, len(usable), chunk_size):
            piece = usable[start : start + chunk_size]
            summary = await self._complete(
                role=Role.FAST,
                system=CHUNK_SYSTEM,
                user=_transcript(piece),
                chat_id=chat_id,
                temperature=0.2,
                max_tokens=160,
            )
            if summary:
                partial.append(summary)

        if not partial:
            return None

        return await self._complete(
            role=Role.SMART,
            system=REDUCE_SYSTEM,
            user="\n\n".join(partial),
            chat_id=chat_id,
            temperature=0.4,
            max_tokens=400,
        )

    async def roast(self, prompt: str, *, chat_id: int | None = None) -> str | None:
        """One roast paragraph, or ``None`` when the LLM cannot or must not run.

        Same ZDR routing, reservation and failover as a summary, plus its own
        monthly sub-cap (``roast_budget_usd``) so jokes can never eat the
        summaries' budget.
        """
        deadline = self._settings.llm.summary_deadline_seconds
        try:
            async with asyncio.timeout(deadline):
                return await self._complete(
                    role=Role.FAST,
                    system=ROAST_SYSTEM,
                    user=prompt,
                    chat_id=chat_id,
                    temperature=0.8,
                    max_tokens=ROAST_MAX_TOKENS,
                    purpose=Purpose.ROAST,
                    purpose_budget=self._settings.llm.roast_budget_usd,
                )
        except TimeoutError:
            logger.warning("roast for chat %s exceeded its %.1fs deadline", chat_id, deadline)
            return None

    def game_failure(self) -> LLMFailure | None:
        """Why the last :meth:`play` returned None."""
        return self._last_failure.get(Purpose.GAME)

    async def play(
        self,
        *,
        system: str,
        prompt: str,
        chat_id: int,
        temperature: float,
        max_tokens: int,
    ) -> str | None:
        """One call for a game (/juicio, /porra), under its own monthly sub-cap."""
        deadline = self._settings.llm.summary_deadline_seconds
        try:
            async with asyncio.timeout(deadline):
                return await self._complete(
                    role=Role.GAME,
                    system=system,
                    user=prompt,
                    chat_id=chat_id,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    purpose=Purpose.GAME,
                    purpose_budget=self._settings.llm.games_budget_usd,
                )
        except TimeoutError:
            logger.warning("game call for chat %s exceeded its %.1fs deadline", chat_id, deadline)
            self._last_failure[Purpose.GAME] = LLMFailure.TIMEOUT
            return None

    async def spent_this_month(self, purpose: Purpose | None = None) -> float:
        now = datetime.now(UTC)
        start = datetime(now.year, now.month, 1, tzinfo=UTC)
        if purpose is None:
            value = await self._db.scalar(
                "SELECT COALESCE(SUM(cost_usd), 0) FROM llm_usage WHERE created_at >= ?",
                (iso_utc(start),),
            )
        else:
            value = await self._db.scalar(
                """
                SELECT COALESCE(SUM(cost_usd), 0) FROM llm_usage
                WHERE created_at >= ? AND purpose = ?
                """,
                (iso_utc(start), purpose.value),
            )
        return float(value or 0.0)

    async def remaining_budget(self) -> float:
        return max(0.0, self._settings.llm.monthly_budget_usd - await self.spent_this_month())

    async def usage_summary(self) -> dict[str, float]:
        models = await self._catalog.all_models()
        return {
            "models": len(models),
            "strict_models": sum(1 for model in models if model.strict_zdr),
            "spent": await self.spent_this_month(),
            "remaining": await self.remaining_budget(),
            "roast_spent": await self.spent_this_month(Purpose.ROAST),
            "games_spent": await self.spent_this_month(Purpose.GAME),
        }

    async def aclose(self) -> None:
        close = getattr(self._client, "aclose", None)
        if close is not None:
            await close()

    # -- internals ---------------------------------------------------------

    async def _complete(
        self,
        *,
        role: Role,
        system: str,
        user: str,
        chat_id: int | None,
        temperature: float,
        max_tokens: int,
        purpose: Purpose = Purpose.SUMMARY,
        purpose_budget: float | None = None,
    ) -> str | None:
        max_tokens += REASONING_HEADROOM
        # Checked per call, not once per summary: a map-reduce run makes several
        # calls and must not overshoot the monthly cap mid-way.
        candidates = (await self.candidates_for(role, min_completion_tokens=max_tokens))[
            : self._settings.llm.max_candidates
        ]
        if not candidates:
            logger.warning("no model in the catalog fits role %s (%s)", role, purpose)
            self._last_failure[purpose] = LLMFailure.NO_MODEL
            return None

        # Reserve the worst case before the provider sees the request, so two
        # calls racing for the last dollars cannot both be approved and then
        # overshoot.
        reservation_id = await self._reserve(
            chat_id,
            role,
            candidates,
            system,
            user,
            max_tokens,
            purpose=purpose,
            purpose_budget=purpose_budget,
        )
        if reservation_id is None:
            self._last_failure[purpose] = LLMFailure.BUDGET
            return None

        attempted = False
        for model in candidates:
            if self._is_blocked(model):
                continue
            attempted = True
            try:
                result = await self._client.complete(
                    model=model,
                    system=system,
                    user=user,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    extra_body=self.provider_options(role),
                )
            except Exception as exc:
                self._register_failure(model, exc)
                continue

            # A provider can answer with a 200 and still have produced nothing
            # usable. Treat that as a failed attempt, so the next candidate gets
            # a chance instead of the caller receiving an empty paragraph.
            if not result.text.strip():
                self._register_failure(
                    model,
                    UnusableCompletion(
                        # All tokens and no text is a model that spent its
                        # allowance reasoning.
                        f"empty response from {result.model or model} "
                        f"(finish_reason={result.finish_reason}, "
                        f"{result.completion_tokens} tokens)"
                    ),
                )
                continue
            if result.finish_reason in UNUSABLE_FINISH_REASONS:
                self._register_failure(
                    model,
                    UnusableCompletion(f"finish_reason={result.finish_reason}"),
                )
                continue

            self._failures.pop(model, None)
            self._blocked_until.pop(model, None)
            await self._finalise_usage(
                reservation_id,
                model,
                result,
                system=system,
                user=user,
                max_tokens=max_tokens,
            )
            logger.info(
                "llm ok: %s with %s (%s tokens out, finish %s)",
                purpose,
                result.model or model,
                result.completion_tokens,
                result.finish_reason,
            )
            return result.text

        self._last_failure[purpose] = LLMFailure.PROVIDER
        if not attempted:
            # No request left this process, so the reservation never bought a
            # call; release it instead of charging the budget for nothing.
            await self._release_reservation(reservation_id)
            logger.warning("every candidate for role %s is circuit-broken", role)
            return None

        # Every attempt failed. The reservation stays and expires after
        # RESERVATION_TTL; the next call deletes it before reserving again.
        logger.warning(
            "no model available for role %s; reservation %s left to expire",
            role,
            reservation_id,
        )
        return None

    # -- budget reservation ------------------------------------------------

    async def _reserve(
        self,
        chat_id: int | None,
        role: Role,
        candidates: Sequence[str],
        system: str,
        user: str,
        max_tokens: int,
        *,
        purpose: Purpose = Purpose.SUMMARY,
        purpose_budget: float | None = None,
    ) -> int | None:
        """Write a worst-case reservation row under the budget lock.

        Returns its id, or ``None`` when the call must not happen. The lock is
        released before the network call, so a slow provider never blocks other
        summaries.
        """
        reserve = await self._reservation_amount(candidates, system, user, max_tokens)
        now = datetime.now(UTC)
        budget = self._settings.llm.monthly_budget_usd

        async with self._budget_lock:
            try:
                await self._db.execute(
                    """
                    DELETE FROM llm_usage
                    WHERE status = 'reserved'
                      AND reserved_until IS NOT NULL
                      AND reserved_until < ?
                    """,
                    (iso_utc(now),),
                )
                spent = await self.spent_this_month()
                purpose_spent = (
                    await self.spent_this_month(purpose) if purpose_budget is not None else 0.0
                )
            except Exception:
                logger.exception("could not read the LLM budget; refusing the call")
                return None

            # ``spent`` already includes live reservations, so the comparison is
            # against committed spend, not just money already billed.
            if spent + reserve > budget:
                logger.warning(
                    "monthly LLM budget exhausted: $%.6f committed + $%.6f reserve "
                    "would exceed $%.6f",
                    spent,
                    reserve,
                    budget,
                )
                return None

            if purpose_budget is not None and purpose_spent + reserve > purpose_budget:
                logger.warning(
                    "monthly %s budget exhausted: $%.6f committed + $%.6f reserve "
                    "would exceed $%.6f",
                    purpose,
                    purpose_spent,
                    reserve,
                    purpose_budget,
                )
                return None

            try:
                return await self._insert_reservation(
                    chat_id, role, candidates[0], reserve, now, purpose
                )
            except Exception:
                logger.exception(
                    "could not reserve $%.6f of the LLM budget; refusing the call",
                    reserve,
                )
                return None

    async def _reservation_amount(
        self,
        candidates: Sequence[str],
        system: str,
        user: str,
        max_tokens: int,
    ) -> float:
        """Worst-case cost of the call, at the most expensive candidate's rates."""
        estimated_prompt_tokens = max(1, (len(system) + len(user)) // 4)
        prompt_price = await self._max_price(candidates, completion=False)
        completion_price = await self._max_price(candidates, completion=True)
        return (
            estimated_prompt_tokens * prompt_price / 1_000_000
            + max_tokens * completion_price / 1_000_000
        )

    async def _max_price(self, candidates: Sequence[str], *, completion: bool) -> float:
        """Highest finite known price among ``candidates``, or the ceiling rate."""
        prices: list[float] = []
        for model in candidates:
            prompt_price, completion_price = await self._catalog.price_of(model)
            price = completion_price if completion else prompt_price
            if math.isfinite(price) and price > 0.0:
                prices.append(price)
        if not prices:
            return self._settings.llm.unknown_cost_price_per_m
        return max(prices)

    async def _insert_reservation(
        self,
        chat_id: int | None,
        role: Role,
        model: str,
        reserve: float,
        now: datetime,
        purpose: Purpose = Purpose.SUMMARY,
    ) -> int:
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO llm_usage (
                    chat_id, role, model, prompt_tokens, completion_tokens, cost_usd,
                    created_at, status, reserved_until, purpose
                ) VALUES (?, ?, ?, 0, 0, ?, ?, 'reserved', ?, ?)
                """,
                (
                    chat_id,
                    role,
                    model,
                    reserve,
                    iso_utc(now),
                    iso_utc(now + RESERVATION_TTL),
                    purpose.value,
                ),
            )
            reservation_id = cursor.lastrowid
        if reservation_id is None:
            raise RuntimeError("reservation insert did not return an id")
        return int(reservation_id)

    async def _release_reservation(self, reservation_id: int) -> None:
        await self._db.execute("DELETE FROM llm_usage WHERE id = ?", (reservation_id,))

    async def candidates_for(self, role: str, *, min_completion_tokens: int = 0) -> list[str]:
        config = self._role_config(role)
        found = await self._catalog.candidates(
            min_context=config.min_context,
            max_price_in_per_m=config.max_price_in_per_m,
            # The provider enforces this one too (see provider_options), so a
            # model above it would be a candidate that can only ever fail.
            max_price_out_per_m=_completion_cap(config),
            min_uptime=self._settings.llm.min_uptime,
            min_completion_tokens=min_completion_tokens,
            strict_zdr=self._settings.llm.policy != "non_zdr_fallback",
        )
        # Discovery has the last word: a preferred model it did not return is
        # too expensive, down or not ZDR, and is skipped.
        preferred = [model for model in config.prefer if model in found]
        preset = self._settings.llm.model.strip()
        if not preset:
            return preferred or found
        # An explicit preset goes before discovery, but not before a role's own
        # preference: "cheapest" is a fine summary and a terrible judge. It is
        # never the only candidate if there is another, because a preset that
        # answers with nothing would leave the caller with nothing. Routing
        # carries the same provider options, so it cannot weaken the policy.
        return [*preferred, preset] if preferred else [preset, *found]

    def provider_options(self, role: str) -> dict[str, Any]:
        """Provider routing options for ``role``.

        Strict mode pins ZDR, denies data collection and requires the endpoint
        to support the parameters we send. ``sort: price`` plus ``max_price``
        keeps OpenRouter from routing to an endpoint above the role's ceiling.
        """
        options: dict[str, Any] = {"data_collection": "deny"}
        if self._settings.llm.policy != "non_zdr_fallback":
            options["zdr"] = True
            options["require_parameters"] = True
            options["sort"] = "price"
            config = self._role_config(role)
            cap = config.max_price_in_per_m
            if cap is not None and math.isfinite(cap):
                options["max_price"] = {"prompt": cap, "completion": _completion_cap(config)}
        return {"provider": options}

    def _role_config(self, role: str) -> RoleConfig:
        return self._settings.llm.roles.get(role) or self._settings.llm.roles["fast"]

    def _is_blocked(self, model: str) -> bool:
        until = self._blocked_until.get(model)
        return until is not None and until > datetime.now(UTC)

    def _register_failure(self, model: str, exc: Exception) -> None:
        failures = self._failures.get(model, 0) + 1
        self._failures[model] = failures
        if failures >= FAILURE_THRESHOLD:
            self._blocked_until[model] = datetime.now(UTC) + COOLDOWN
        logger.warning("model %s failed (%s/%s): %s", model, failures, FAILURE_THRESHOLD, exc)

    async def _finalise_usage(
        self,
        reservation_id: int,
        requested_model: str,
        completion: Completion,
        *,
        system: str,
        user: str,
        max_tokens: int,
    ) -> None:
        """Turn the reservation row into the billed one, in place."""
        served = completion.model or requested_model
        prompt_tokens, completion_tokens, cost = await self._final_cost(
            served,
            completion,
            system=system,
            user=user,
            max_tokens=max_tokens,
        )
        # The provider's own figure is the only reliable one (a preset hides
        # the underlying model), so it wins over any price maths.
        if completion.cost is not None:
            cost = completion.cost
        await self._db.execute(
            """
            UPDATE llm_usage
            SET model = ?, prompt_tokens = ?, completion_tokens = ?, cost_usd = ?,
                status = 'final', reserved_until = NULL
            WHERE id = ?
            """,
            (served, prompt_tokens, completion_tokens, cost, reservation_id),
        )

    async def _final_cost(
        self,
        served: str,
        completion: Completion,
        *,
        system: str,
        user: str,
        max_tokens: int,
    ) -> tuple[int, int, float]:
        prompt_price, completion_price = await self._catalog.price_of(served)
        if prompt_price == 0.0 and completion_price == 0.0:
            # Never record an unknown call as free: that is a budget bypass.
            rate = self._settings.llm.unknown_cost_price_per_m
            prompt_price = completion_price = rate
            logger.warning("no price metadata for %s; pricing at $%.2f/M", served, rate)

        # Missing usage is not zero usage: estimate from the request so the
        # ledger stays honest. ``max(1, ...)`` keeps a tiny prompt from vanishing.
        prompt_tokens = completion.prompt_tokens
        if prompt_tokens is None:
            prompt_tokens = max(1, (len(system) + len(user)) // 4)
        completion_tokens = completion.completion_tokens
        if completion_tokens is None:
            completion_tokens = max_tokens

        cost = (
            prompt_tokens * prompt_price / 1_000_000
            + completion_tokens * completion_price / 1_000_000
        )
        return prompt_tokens, completion_tokens, cost


def _completion_cap(config: RoleConfig) -> float | None:
    out = config.max_price_out_per_m
    return config.max_price_in_per_m if out is None else out


def _usage_cost(usage: Any) -> float | None:
    """Exact charged amount from OpenRouter's ``usage.cost``.

    The OpenAI SDK models unknown fields into ``model_extra``, so both places
    have to be checked.
    """
    if usage is None:
        return None
    cost = getattr(usage, "cost", None)
    if cost is None:
        extra = getattr(usage, "model_extra", None) or {}
        cost = extra.get("cost")
    if cost is None:
        return None
    try:
        return float(cost)
    except (TypeError, ValueError):
        return None


def _transcript(messages: Sequence[Message]) -> str:
    lines = []
    for message in messages:
        text = (message.text or "").strip()
        if not text:
            continue
        if len(text) > MAX_TEXT_CHARS:
            text = text[:MAX_TEXT_CHARS] + "…"
        lines.append(f"{message.username}: {text}")
    return "\n".join(lines)
