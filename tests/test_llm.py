"""LLM gateway: failover, budget, chunking and usage accounting.

No network: the provider is a fake that records calls and can fail on demand.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest

from statisbot.config import Settings
from statisbot.domain.models import Message, MessageKind
from statisbot.domain.time import iso_utc
from statisbot.services.llm import (
    FINAL_SYSTEM,
    REASONING_HEADROOM,
    Completion,
    LLMGateway,
    OpenRouterClient,
    Role,
)


class FakeCatalog:
    def __init__(self, models: list[str], prices: dict[str, tuple[float, float]] | None = None):
        self.models = models
        self.prices = prices or {}
        self.queries: list[dict] = []

    async def candidates(self, **kwargs) -> list[str]:
        self.queries.append(kwargs)
        return list(self.models)

    async def price_of(self, model: str) -> tuple[float, float]:
        return self.prices.get(model, (0.0, 0.0))

    async def all_models(self) -> list:
        return []


class FakeClient:
    def __init__(
        self,
        *,
        failing: set[str] | None = None,
        reply: str = "resumen",
        cost: float | None = None,
        served_model: str | None = None,
        finish_reason: str | None = None,
        delay: float = 0.0,
        script: dict[str, Completion] | None = None,
    ) -> None:
        self.failing = failing or set()
        self.reply = reply
        self.cost = cost
        self.served_model = served_model
        self.finish_reason = finish_reason
        self.delay = delay
        # Per-model canned answers, for tests that need different results from
        # different candidates.
        self.script = script or {}
        self.calls: list[str] = []
        # The exact prompt is what leaves the process, so tests assert on it
        # rather than on the in-memory message list.
        self.user_texts: list[str] = []

    async def complete(self, *, model: str, **kwargs) -> Completion:
        self.calls.append(model)
        self.user_texts.append(kwargs.get("user", ""))
        if model in self.failing:
            raise RuntimeError("provider exploded")
        if self.delay:
            await asyncio.sleep(self.delay)
        scripted = self.script.get(model)
        if scripted is not None:
            return scripted
        return Completion(
            text=self.reply,
            prompt_tokens=1_000,
            completion_tokens=100,
            model=self.served_model,
            cost=self.cost,
            finish_reason=self.finish_reason,
        )


def settings(**llm) -> Settings:
    base = {"api_key": "test-key", "monthly_budget_usd": 1.0}
    return Settings(llm={**base, **llm})


def gateway(db, catalog, client, settings_override=None) -> LLMGateway:
    return LLMGateway(
        settings=settings_override or settings(),
        db=db,
        catalog=catalog,  # type: ignore[arg-type]
        client=client,
    )


def messages(count: int) -> list[Message]:
    return [
        Message(
            chat_id=-100,
            message_id=index,
            user_id=1,
            username="pablo",
            ts_utc=datetime(2026, 6, 1, 10, index % 60, tzinfo=UTC),
            local_date=date(2026, 6, 1),
            local_hour=10 + index % 12,
            text=f"mensaje {index}",
        )
        for index in range(count)
    ]


async def test_single_chunk_returns_summary_and_records_usage(db) -> None:
    catalog = FakeCatalog(["cheap/model"], {"cheap/model": (0.02, 0.2)})
    client = FakeClient(reply="os reísteis mucho")
    llm = gateway(db, catalog, client)

    result = await llm.summarize(messages(3), chat_id=-100)

    assert result == "os reísteis mucho"
    assert client.calls == ["cheap/model"]

    row = await db.fetchone("SELECT * FROM llm_usage")
    assert row is not None
    assert row["prompt_tokens"] == 1_000
    assert row["cost_usd"] == pytest.approx(1_000 * 0.02 / 1e6 + 100 * 0.2 / 1e6)


async def test_failover_to_the_next_model(db) -> None:
    catalog = FakeCatalog(["broken/model", "working/model"])
    client = FakeClient(failing={"broken/model"})
    llm = gateway(db, catalog, client)

    assert await llm.summarize(messages(2)) == "resumen"
    assert client.calls == ["broken/model", "working/model"]


async def test_no_candidates_returns_none(db) -> None:
    client = FakeClient()
    llm = gateway(db, FakeCatalog([]), client)
    assert await llm.summarize(messages(2)) is None
    assert client.calls == []


async def test_budget_is_enforced_before_calling_any_provider(db) -> None:
    catalog = FakeCatalog(["cheap/model"])
    client = FakeClient()
    llm = gateway(db, catalog, client, settings_override=settings(monthly_budget_usd=1.0))

    await db.execute(
        """
        INSERT INTO llm_usage (chat_id, role, model, prompt_tokens, completion_tokens, cost_usd, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (-100, "fast", "x", 0, 0, 2.0, datetime.now(UTC).isoformat()),
    )

    assert await llm.summarize(messages(2)) is None
    assert client.calls == []


async def test_long_conversations_are_map_reduced(db) -> None:
    catalog = FakeCatalog(["cheap/model"])
    client = FakeClient()
    llm = gateway(db, catalog, client, settings_override=settings(chunk_size=2))

    result = await llm.summarize(messages(5))

    assert result is not None
    # 5 messages in chunks of 2 -> 3 map calls, then 1 reduce call.
    assert len(client.calls) == 4


async def test_messages_are_capped(db) -> None:
    catalog = FakeCatalog(["cheap/model"])
    client = FakeClient()
    llm = gateway(
        db,
        catalog,
        client,
        settings_override=settings(chunk_size=10, max_messages_per_summary=3),
    )

    await llm.summarize(messages(50))
    # 3 messages -> a single chunk, so a single call.
    assert len(client.calls) == 1


async def test_messages_without_text_are_skipped(db) -> None:
    catalog = FakeCatalog(["cheap/model"])
    client = FakeClient()
    llm = gateway(db, catalog, client)

    silent = [
        Message(
            chat_id=-100,
            message_id=1,
            user_id=1,
            username="pablo",
            ts_utc=datetime(2026, 6, 1, 10, tzinfo=UTC),
            local_date=date(2026, 6, 1),
            local_hour=10,
            text=None,
        )
    ]
    assert await llm.summarize(silent) is None
    assert client.calls == []


async def test_legacy_service_rows_are_never_sent_to_the_provider(db) -> None:
    """A legacy ``kind='other'`` row with text must not reach OpenRouter."""
    catalog = FakeCatalog(["cheap/model"])
    client = FakeClient()
    llm = gateway(db, catalog, client)

    service = Message(
        chat_id=-100,
        message_id=1,
        user_id=1,
        username="pablo",
        ts_utc=datetime(2026, 6, 1, 10, tzinfo=UTC),
        local_date=date(2026, 6, 1),
        local_hour=10,
        kind=MessageKind.OTHER,
        text="se unió al grupo",
    )
    normal = Message(
        chat_id=-100,
        message_id=2,
        user_id=1,
        username="pablo",
        ts_utc=datetime(2026, 6, 1, 10, 1, tzinfo=UTC),
        local_date=date(2026, 6, 1),
        local_hour=10,
        text="hola",
    )

    assert await llm.summarize([service, normal]) == "resumen"
    assert client.user_texts == ["pablo: hola"]


async def test_provider_options_send_zdr_and_a_price_cap(db) -> None:
    llm = gateway(db, FakeCatalog([]), FakeClient())
    provider = llm.provider_options(Role.FAST)["provider"]
    assert provider["zdr"] is True
    assert provider["data_collection"] == "deny"
    assert provider["require_parameters"] is True
    assert provider["sort"] == "price"
    assert provider["max_price"] == {"prompt": 0.10, "completion": 0.40}


async def test_provider_options_use_the_smart_role_cap(db) -> None:
    llm = gateway(db, FakeCatalog([]), FakeClient())
    provider = llm.provider_options(Role.SMART)["provider"]
    assert provider["max_price"] == {"prompt": 0.50, "completion": 0.50}


async def test_non_zdr_policy_drops_the_zdr_flag(db) -> None:
    llm = gateway(
        db,
        FakeCatalog([]),
        FakeClient(),
        settings_override=settings(policy="non_zdr_fallback"),
    )
    provider = llm.provider_options(Role.FAST)["provider"]
    assert "zdr" not in provider
    assert "sort" not in provider
    assert "max_price" not in provider


async def test_repeated_failures_open_the_breaker(db) -> None:
    catalog = FakeCatalog(["broken/model"])
    client = FakeClient(failing={"broken/model"})
    llm = gateway(db, catalog, client)

    for _ in range(3):
        assert await llm.summarize(messages(2)) is None

    calls_before = len(client.calls)
    assert await llm.summarize(messages(2)) is None
    assert len(client.calls) == calls_before  # blocked, so not attempted again


async def test_preset_goes_before_the_catalog(db) -> None:
    catalog = FakeCatalog(["catalog/model"])
    client = FakeClient()
    llm = gateway(db, catalog, client, settings_override=settings(model="@preset/cheapest"))

    assert await llm.summarize(messages(2)) == "resumen"
    assert client.calls == ["@preset/cheapest"]


async def test_an_empty_preset_answer_falls_back_to_discovery(db) -> None:
    empty = Completion(text="", completion_tokens=400, finish_reason="length")
    client = FakeClient(script={"@preset/cheapest": empty})
    llm = gateway(
        db,
        FakeCatalog(["catalog/model"]),
        client,
        settings_override=settings(model="@preset/cheapest"),
    )

    assert await llm.summarize(messages(2)) == "resumen"
    assert client.calls == ["@preset/cheapest", "catalog/model"]


async def test_games_try_their_own_models_before_the_preset(db) -> None:
    preferred = "mistralai/mistral-large-2512"
    override = settings(model="@preset/cheapest")
    llm = gateway(db, FakeCatalog(["tiny/cheap", preferred]), FakeClient(), override)
    assert await llm.candidates_for(Role.GAME) == [preferred, "@preset/cheapest"]
    llm = gateway(db, FakeCatalog(["tiny/cheap"]), FakeClient(), override)
    assert await llm.candidates_for(Role.GAME) == ["@preset/cheapest", "tiny/cheap"]


async def test_preset_still_sends_zdr_options(db) -> None:
    llm = gateway(
        db,
        FakeCatalog([]),
        FakeClient(),
        settings_override=settings(model="@preset/cheapest"),
    )
    provider = llm.provider_options(Role.FAST)["provider"]
    assert provider["zdr"] is True
    assert provider["data_collection"] == "deny"
    assert provider["sort"] == "price"


async def test_candidates_request_the_completion_budget(db) -> None:
    catalog = FakeCatalog(["cheap/model"])
    llm = gateway(db, catalog, FakeClient(), settings_override=settings(chunk_size=10))

    await llm.summarize(messages(2))

    assert catalog.queries[0]["min_completion_tokens"] == 400 + REASONING_HEADROOM


async def test_budget_is_rechecked_between_calls(db) -> None:
    """A map-reduce run makes several calls; it must stop when the cap is hit."""
    catalog = FakeCatalog(["cheap/model"])
    client = FakeClient(cost=0.02)
    llm = gateway(
        db,
        catalog,
        client,
        settings_override=settings(monthly_budget_usd=0.01, chunk_size=2),
    )

    assert await llm.summarize(messages(5)) is None
    assert len(client.calls) == 1  # the second call was refused, not billed


async def test_exact_provider_cost_is_preferred_over_price_maths(db) -> None:
    catalog = FakeCatalog(["requested/model"], {"requested/model": (1_000.0, 1_000.0)})
    client = FakeClient(cost=0.0123, served_model="actual/model")
    llm = gateway(db, catalog, client, settings_override=settings(monthly_budget_usd=100.0))

    await llm.summarize(messages(2))

    row = await db.fetchone("SELECT model, cost_usd FROM llm_usage")
    assert row is not None
    assert row["model"] == "actual/model"
    assert row["cost_usd"] == pytest.approx(0.0123)


async def test_missing_cost_metadata_is_estimated_not_free(db) -> None:
    """A call with no cost and no catalog price must not be recorded as free."""
    catalog = FakeCatalog(["unknown/model"], {"unknown/model": (0.0, 0.0)})
    client = FakeClient(cost=None, served_model="unknown/model")
    llm = gateway(
        db,
        catalog,
        client,
        settings_override=settings(monthly_budget_usd=100.0, unknown_cost_price_per_m=1_000.0),
    )

    await llm.summarize(messages(2))

    row = await db.fetchone("SELECT cost_usd FROM llm_usage")
    assert row is not None
    # 1_000 prompt + 100 completion tokens at $1000/M.
    assert row["cost_usd"] == pytest.approx(1_100 * 1_000 / 1_000_000)


async def test_empty_completion_fails_over_to_the_next_model(db) -> None:
    catalog = FakeCatalog(["empty/model", "working/model"])
    client = FakeClient(script={"empty/model": Completion(text="   ")})
    llm = gateway(db, catalog, client)

    assert await llm.summarize(messages(2)) == "resumen"
    assert client.calls == ["empty/model", "working/model"]

    row = await db.fetchone("SELECT model FROM llm_usage")
    assert row is not None
    assert row["model"] == "working/model"


async def test_tool_call_completion_fails_over(db) -> None:
    catalog = FakeCatalog(["tools/model", "working/model"])
    client = FakeClient(script={"tools/model": Completion(text="", finish_reason="tool_calls")})
    llm = gateway(db, catalog, client)

    assert await llm.summarize(messages(2)) == "resumen"
    assert client.calls == ["tools/model", "working/model"]


async def test_content_filtered_completion_fails_over(db) -> None:
    catalog = FakeCatalog(["filtered/model", "working/model"])
    client = FakeClient(
        script={"filtered/model": Completion(text="recortado", finish_reason="content_filter")}
    )
    llm = gateway(db, catalog, client)

    assert await llm.summarize(messages(2)) == "resumen"
    assert client.calls == ["filtered/model", "working/model"]


async def test_repeated_empty_completions_open_the_breaker(db) -> None:
    catalog = FakeCatalog(["empty/model"])
    client = FakeClient(script={"empty/model": Completion(text="")})
    llm = gateway(db, catalog, client)

    for _ in range(3):
        assert await llm.summarize(messages(2)) is None

    calls_before = len(client.calls)
    assert await llm.summarize(messages(2)) is None
    assert len(client.calls) == calls_before


async def test_candidate_list_is_capped(db) -> None:
    models = [f"model/{index}" for index in range(10)]
    client = FakeClient(failing=set(models))
    llm = gateway(
        db,
        FakeCatalog(models),
        client,
        settings_override=settings(max_candidates=2),
    )

    assert await llm.summarize(messages(2)) is None
    assert client.calls == models[:2]


async def test_summary_deadline_returns_none_promptly(db) -> None:
    client = FakeClient(delay=5.0)
    llm = gateway(
        db,
        FakeCatalog(["slow/model"]),
        client,
        settings_override=settings(summary_deadline_seconds=0.05),
    )

    started = time.monotonic()
    assert await llm.summarize(messages(2), chat_id=-100) is None
    elapsed = time.monotonic() - started

    assert elapsed < 1.0  # the 5s call was cut short, not awaited
    # A cancelled call keeps its reservation: it may already be billing, and a
    # later call reclaims the row once it expires.
    row = await db.fetchone("SELECT * FROM llm_usage")
    assert row is not None
    assert row["status"] == "reserved"
    assert row["reserved_until"] is not None


async def test_missing_usage_is_estimated_not_recorded_as_free(db) -> None:
    catalog = FakeCatalog(["unknown/model"], {"unknown/model": (0.0, 0.0)})
    client = FakeClient(
        script={
            "unknown/model": Completion(
                text="resumen",
                prompt_tokens=None,
                completion_tokens=None,
                model="unknown/model",
                cost=None,
            )
        }
    )
    llm = gateway(
        db,
        catalog,
        client,
        settings_override=settings(monthly_budget_usd=100.0, unknown_cost_price_per_m=1_000.0),
    )

    assert await llm.summarize(messages(2)) == "resumen"

    row = await db.fetchone("SELECT * FROM llm_usage")
    assert row is not None
    assert row["status"] == "final"
    # Tokens are estimated from the request, not left at zero.
    user = "pablo: mensaje 0\npablo: mensaje 1"
    expected_prompt = max(1, (len(FINAL_SYSTEM) + len(user)) // 4)
    assert row["prompt_tokens"] == expected_prompt
    # max_tokens of the final call
    assert row["completion_tokens"] == 400 + REASONING_HEADROOM
    expected_cost = expected_prompt * 1_000 / 1e6 + (400 + REASONING_HEADROOM) * 1_000 / 1e6
    assert row["cost_usd"] == pytest.approx(expected_cost)
    assert row["cost_usd"] > 0.0


async def test_openrouter_completion_without_usage_reports_none(db) -> None:
    response = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="hola"), finish_reason="stop")],
        usage=None,
        model="some/model",
    )

    class FakeCompletions:
        async def create(self, **kwargs) -> object:
            return response

    client = OpenRouterClient(
        api_key="k",
        base_url="http://example.invalid",
        app_url="u",
        app_title="t",
        timeout=5.0,
    )
    client._client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))

    completion = await client.complete(
        model="some/model",
        system="s",
        user="u",
        temperature=0.0,
        max_tokens=10,
        extra_body={},
    )

    assert completion.prompt_tokens is None
    assert completion.completion_tokens is None
    assert completion.cost is None


async def test_concurrent_summaries_reserve_budget_before_calling(db) -> None:
    """Only one of two racing calls may spend the last of the budget."""
    catalog = FakeCatalog(["expensive/model"], {"expensive/model": (1_000.0, 1_000.0)})
    client = FakeClient(delay=0.05, cost=0.05)
    llm = gateway(
        db,
        catalog,
        client,
        settings_override=settings(monthly_budget_usd=2.0),
    )

    results = await asyncio.gather(
        llm.summarize(messages(2), chat_id=-100),
        llm.summarize(messages(2), chat_id=-100),
    )

    assert sum(result is not None for result in results) == 1
    assert len(client.calls) == 1
    spent = await db.scalar("SELECT COALESCE(SUM(cost_usd), 0) FROM llm_usage")
    assert spent == pytest.approx(0.05)
    assert spent <= 2.0
    assert await db.scalar("SELECT COUNT(*) FROM llm_usage WHERE status = 'reserved'") == 0


async def test_expired_reservation_is_deleted_before_reserving(db) -> None:
    catalog = FakeCatalog(["cheap/model"], {"cheap/model": (0.02, 0.2)})
    client = FakeClient()
    llm = gateway(db, catalog, client, settings_override=settings(monthly_budget_usd=1.0))

    expired = datetime.now(UTC) - timedelta(hours=2)
    await db.execute(
        """
        INSERT INTO llm_usage (
            chat_id, role, model, prompt_tokens, completion_tokens, cost_usd,
            created_at, status, reserved_until
        ) VALUES (?, ?, ?, 0, 0, 50.0, ?, 'reserved', ?)
        """,
        (-100, "fast", "stale/model", iso_utc(expired), iso_utc(expired)),
    )

    assert await llm.summarize(messages(2)) == "resumen"

    rows = await db.fetchall("SELECT * FROM llm_usage")
    assert len(rows) == 1
    assert rows[0]["status"] == "final"
    assert rows[0]["model"] == "cheap/model"


async def test_exhausted_budget_inserts_no_reservation(db) -> None:
    client = FakeClient()
    llm = gateway(
        db,
        FakeCatalog(["cheap/model"]),
        client,
        settings_override=settings(monthly_budget_usd=1.0),
    )
    await db.execute(
        """
        INSERT INTO llm_usage (
            chat_id, role, model, prompt_tokens, completion_tokens, cost_usd, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (-100, "fast", "x", 0, 0, 2.0, datetime.now(UTC).isoformat()),
    )

    assert await llm.summarize(messages(2)) is None
    assert client.calls == []

    rows = await db.fetchall("SELECT * FROM llm_usage")
    assert len(rows) == 1
    assert rows[0]["status"] == "final"


async def test_failed_call_leaves_a_reservation_that_expires(db) -> None:
    catalog = FakeCatalog(["broken/model"])
    client = FakeClient(failing={"broken/model"})
    llm = gateway(db, catalog, client)

    assert await llm.summarize(messages(2)) is None

    row = await db.fetchone("SELECT * FROM llm_usage")
    assert row is not None
    assert row["status"] == "reserved"
    assert row["reserved_until"] is not None
    reservation_id = row["id"]

    # Expire it, then let the provider work again.
    await db.execute(
        "UPDATE llm_usage SET reserved_until = ? WHERE id = ?",
        (iso_utc(datetime.now(UTC) - timedelta(hours=2)), reservation_id),
    )
    client.failing = set()

    assert await llm.summarize(messages(2)) == "resumen"

    rows = await db.fetchall("SELECT * FROM llm_usage")
    assert len(rows) == 1
    assert rows[0]["status"] == "final"
    assert rows[0]["reserved_until"] is None
    assert await db.scalar("SELECT COUNT(*) FROM llm_usage WHERE status = 'reserved'") == 0


async def test_circuit_broken_call_releases_its_reservation(db) -> None:
    catalog = FakeCatalog(["broken/model"])
    client = FakeClient(failing={"broken/model"})
    llm = gateway(db, catalog, client)

    for _ in range(3):
        assert await llm.summarize(messages(2)) is None

    assert await db.scalar("SELECT COUNT(*) FROM llm_usage") == 3
    calls_before = len(client.calls)

    assert await llm.summarize(messages(2)) is None
    # No request left the process, so the fourth reservation was released
    # instead of being charged for nothing.
    assert len(client.calls) == calls_before
    assert await db.scalar("SELECT COUNT(*) FROM llm_usage") == 3
