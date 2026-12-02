"""LLM gateway.

One adapter covers every OpenAI-compatible provider, so OpenRouter, Groq or a
local server differ only in configuration. What this layer adds is the part that
matters operationally:

* candidate models come from the ZDR catalog, cheapest first;
* requests carry ``provider.zdr``, ``data_collection: deny`` and a price-sorted
  routing preference capped by the role's maximum price;
* failures advance to the next model, with a circuit breaker per model;
* every call is priced and written to ``llm_usage``, and a monthly cap refuses
  new work instead of quietly billing;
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
from typing import Any, Protocol

from statisbot.config import RoleConfig, Settings
from statisbot.db.connection import Database
from statisbot.domain.models import Message
from statisbot.domain.time import iso_utc
from statisbot.services.catalog import ModelCatalog

logger = logging.getLogger(__name__)


class Role(StrEnum):
    FAST = "fast"
    SMART = "smart"


MAX_TEXT_CHARS = 500
FAILURE_THRESHOLD = 3
COOLDOWN = timedelta(minutes=5)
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
    prompt_tokens: int = 0
    completion_tokens: int = 0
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
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._app_url = app_url
        self._app_title = app_title
        self._timeout = timeout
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
        )
        choice = response.choices[0]
        usage = response.usage
        return Completion(
            text=(choice.message.content or "").strip(),
            prompt_tokens=int(usage.prompt_tokens) if usage else 0,
            completion_tokens=int(usage.completion_tokens) if usage else 0,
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
        usable = [message for message in messages if message.text]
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

    async def spent_this_month(self) -> float:
        now = datetime.now(UTC)
        start = datetime(now.year, now.month, 1, tzinfo=UTC)
        value = await self._db.scalar(
            "SELECT COALESCE(SUM(cost_usd), 0) FROM llm_usage WHERE created_at >= ?",
            (iso_utc(start),),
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
    ) -> str | None:
        # Checked per call, not once per summary: a map-reduce run makes several
        # calls and must not overshoot the monthly cap mid-way.
        if await self.spent_this_month() >= self._settings.llm.monthly_budget_usd:
            logger.warning("monthly LLM budget exhausted; refusing further calls")
            return None

        candidates = (await self.candidates_for(role, min_completion_tokens=max_tokens))[
            : self._settings.llm.max_candidates
        ]
        for model in candidates:
            if self._is_blocked(model):
                continue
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
                self._register_failure(model, UnusableCompletion("empty response"))
                continue
            if result.finish_reason in UNUSABLE_FINISH_REASONS:
                self._register_failure(
                    model,
                    UnusableCompletion(f"finish_reason={result.finish_reason}"),
                )
                continue

            self._failures.pop(model, None)
            self._blocked_until.pop(model, None)
            await self._record_usage(model, role, chat_id, result)
            return result.text

        logger.warning("no model available for role %s", role)
        return None

    async def candidates_for(self, role: str, *, min_completion_tokens: int = 0) -> list[str]:
        preset = self._settings.llm.model.strip()
        if preset:
            # An explicit preset owns model selection; routing still carries the
            # same provider options, so it cannot weaken the policy.
            return [preset]

        config = self._role_config(role)
        return await self._catalog.candidates(
            min_context=config.min_context,
            max_price_in_per_m=config.max_price_in_per_m,
            min_uptime=self._settings.llm.min_uptime,
            min_completion_tokens=min_completion_tokens,
            strict_zdr=self._settings.llm.policy != "non_zdr_fallback",
        )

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
            cap = self._role_config(role).max_price_in_per_m
            if cap is not None and math.isfinite(cap):
                options["max_price"] = {"prompt": cap, "completion": cap}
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

    async def _record_usage(
        self,
        model: str,
        role: Role,
        chat_id: int | None,
        completion: Completion,
    ) -> None:
        served = completion.model or model
        if completion.cost is not None:
            cost = completion.cost
        else:
            prompt_price, completion_price = await self._catalog.price_of(served)
            if prompt_price == 0.0 and completion_price == 0.0:
                # Never record an unknown call as free: that is a budget bypass.
                rate = self._settings.llm.unknown_cost_price_per_m
                tokens = completion.prompt_tokens + completion.completion_tokens
                cost = tokens * rate / 1_000_000
                logger.warning(
                    "no cost metadata for %s; estimating at $%.2f/M (%s tokens)",
                    served,
                    rate,
                    tokens,
                )
            else:
                cost = (
                    completion.prompt_tokens * prompt_price / 1_000_000
                    + completion.completion_tokens * completion_price / 1_000_000
                )
        await self._db.execute(
            """
            INSERT INTO llm_usage (
                chat_id, role, model, prompt_tokens, completion_tokens, cost_usd, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                chat_id,
                role,
                served,
                completion.prompt_tokens,
                completion.completion_tokens,
                cost,
                iso_utc(datetime.now(UTC)),
            ),
        )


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
