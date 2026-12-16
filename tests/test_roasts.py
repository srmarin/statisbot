"""Weekly roast: target choice, LLM budget, canned fallback, storage and report."""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import aiosqlite

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.migrations import migrate, table_columns
from statisbot.db.roasts import RoastRepository
from statisbot.domain.activity import Activity, MemberDayActivity
from statisbot.domain.models import Message, MessageKind
from statisbot.domain.prefs import JOKES_PREF, PREF_OFF, PREF_ON
from statisbot.domain.roasts import (
    ROAST_MAX_CHARS,
    ROAST_MIN_MESSAGES,
    RoastFacts,
    RoastSource,
    StoredRoast,
    canned_roast,
    clean_roast,
    pick_target,
    roast_prompt,
    weekly_facts,
)
from statisbot.domain.time import ChatClock
from statisbot.handlers.admin import AdminHandlers
from statisbot.handlers.roasts import build_roast_service
from statisbot.rendering.format import split_message
from statisbot.rendering.reports import help_text, privacy_text
from statisbot.rendering.roasts import roast_section
from statisbot.rendering.titles import jokes_off_text, jokes_text
from statisbot.services.llm import (
    REASONING_HEADROOM,
    ROAST_MAX_TOKENS,
    Completion,
    LLMGateway,
    Purpose,
)
from statisbot.services.reports import WeeklyReportTask
from statisbot.services.roasts import RoastService

CHAT_ID = -100
MADRID = ZoneInfo("Europe/Madrid")
# 2026-06-01 is a Monday; the week runs to Sunday 2026-06-07.
WEEK = date(2026, 6, 1)
SECRET = "mi contraseña es hunter2"


@dataclass(frozen=True)
class FrozenClock(ChatClock):
    fixed: datetime = datetime(2026, 6, 8, 10, tzinfo=UTC)

    def now(self) -> datetime:
        return self.fixed


def settings(tmp_path: Path, **llm: object) -> Settings:
    return Settings(
        telegram={
            "bot_token": "123:abc",
            "allowed_chat_ids": {CHAT_ID},
            "admin_user_ids": {1},
        },
        app={"db_path": tmp_path / "live.db"},
        llm=llm,
    )


def build_app(db, tmp_path: Path, summarizer=None, **llm: object) -> AppContext:
    app = AppContext.build(settings(tmp_path, **llm), db=db, summarizer=summarizer)
    app.clock = FrozenClock("Europe/Madrid")
    return app


def local(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID).astimezone(UTC)


async def store_week(app: AppContext, counts: dict[int, int], names: dict[int, str]) -> None:
    """``counts[user]`` messages on Monday at noon, each carrying SECRET."""
    clock = ChatClock("Europe/Madrid")
    messages: list[Message] = []
    next_id = 1
    for user_id, count in counts.items():
        for offset in range(count):
            instant = local(WEEK, 12) + timedelta(seconds=next_id)
            local_date, local_hour = clock.local_parts(instant)
            messages.append(
                Message(
                    chat_id=CHAT_ID,
                    message_id=next_id,
                    user_id=user_id,
                    username=names[user_id],
                    ts_utc=instant,
                    local_date=local_date,
                    local_hour=local_hour,
                    kind=MessageKind.TEXT,
                    text=f"{SECRET} {offset}",
                )
            )
            next_id += 1
    await app.messages.insert_many(messages)
    for user_id, name in names.items():
        await app.users.touch(CHAT_ID, user_id, name, None, local(WEEK, 12))


async def opt_in(app: AppContext, *user_ids: int) -> None:
    for user_id in user_ids:
        await app.prefs.set(CHAT_ID, user_id, JOKES_PREF, PREF_ON, local(WEEK, 9))


class FakeRoaster:
    def __init__(self, reply: str | None = "Ana escribe como si cobrara por mensaje.") -> None:
        self.reply = reply
        self.prompts: list[str] = []
        self.fail = False

    async def roast(self, prompt: str, *, chat_id: int | None = None) -> str | None:
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError("boom")
        return self.reply


def service(app: AppContext, roaster: FakeRoaster | None) -> RoastService:
    return RoastService(
        RoastRepository(app.db),
        app.activity,
        app.prefs,
        app.users,
        app.clock,
        roaster,
    )


# -- pure ---------------------------------------------------------------------


def day_row(user_id: int, offset: int, **counters: int) -> MemberDayActivity:
    return MemberDayActivity(
        chat_id=CHAT_ID,
        user_id=user_id,
        local_date=WEEK + timedelta(days=offset),
        activity=Activity(**counters),
    )


def test_weekly_facts_only_include_opted_in_members_and_cap_each_day() -> None:
    rows = [
        day_row(1, 0, messages=500, late_night=3),
        day_row(1, 1, messages=10),
        day_row(2, 0, messages=40),
    ]
    facts = weekly_facts(rows, {1: "Ana  López", 2: "Luis"}, frozenset({1}))
    assert facts == (
        RoastFacts(user_id=1, name="Ana López", messages=60, late_night=3, active_days=2),
    )


def test_pick_target_needs_activity_and_prefers_a_new_face() -> None:
    quiet = RoastFacts(user_id=1, name="Ana", messages=ROAST_MIN_MESSAGES - 1)
    assert pick_target([quiet], random.Random(0)) is None

    ana = RoastFacts(user_id=1, name="Ana", messages=20)
    luis = RoastFacts(user_id=2, name="Luis", messages=20)
    for seed in range(10):
        assert pick_target([ana, luis], random.Random(seed), previous=1) == luis
    # Alone, the same member can be roasted again.
    assert pick_target([ana], random.Random(0), previous=1) == ana
    # Stable for a given seed, whatever the input order.
    assert pick_target([luis, ana], random.Random(3)) == pick_target([ana, luis], random.Random(3))


def test_prompt_is_a_name_and_numbers_only() -> None:
    prompt = roast_prompt(RoastFacts(user_id=1, name="Ana", messages=42, late_night=7))
    assert "Ana" in prompt
    assert "42" in prompt and "7" in prompt


def test_clean_roast_is_one_bounded_paragraph_without_mentions() -> None:
    assert clean_roast(None) is None
    assert clean_roast("  \n ") is None
    assert clean_roast('"Hola @ana,\n\nqué tal"') == "Hola ana, qué tal"
    long = "Frase corta. " * 100
    cleaned = clean_roast(long)
    assert cleaned is not None
    assert len(cleaned) <= ROAST_MAX_CHARS + 1
    assert "\n" not in cleaned


def test_canned_lines_are_gentle_and_use_the_display_name() -> None:
    facts = RoastFacts(
        user_id=1, name="Ana", messages=80, late_night=4, replies_given=2, media=3, active_days=5
    )
    for seed in range(20):
        line = canned_roast(facts, random.Random(seed))
        assert "Ana" in line
        assert "@" not in line


def test_roast_section_escapes_and_stays_on_one_element() -> None:
    assert roast_section(None) is None
    block = roast_section(StoredRoast(WEEK, 1, "Ana <script> &\n escribe mucho", RoastSource.LLM))
    assert block is not None
    assert "&lt;script&gt; &amp; escribe mucho" in block
    assert block.count("\n") == 1


# -- service ------------------------------------------------------------------


async def test_llm_roast_is_stored_once_and_never_sees_message_text(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    await store_week(app, {1: 30, 2: 30}, {1: "Ana", 2: "Luis"})
    await opt_in(app, 1)
    roaster = FakeRoaster()
    roasts = service(app, roaster)

    first = await roasts.roast_week(CHAT_ID, WEEK, random.Random(0))
    again = await roasts.roast_week(CHAT_ID, WEEK, random.Random(1))

    assert first is not None and first == again
    assert first.user_id == 1
    assert first.source is RoastSource.LLM
    assert first.text == "Ana escribe como si cobrara por mensaje."
    # One LLM call for the week, however many times it is computed.
    assert len(roaster.prompts) == 1
    assert "Ana" in roaster.prompts[0]
    assert "Luis" not in roaster.prompts[0]
    assert SECRET not in roaster.prompts[0]


async def test_no_roast_without_an_opted_in_member(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    await store_week(app, {1: 30}, {1: "Ana"})
    await app.prefs.set(CHAT_ID, 1, JOKES_PREF, PREF_OFF, local(WEEK, 9))
    roaster = FakeRoaster()

    assert await service(app, roaster).roast_week(CHAT_ID, WEEK, random.Random(0)) is None
    assert roaster.prompts == []


async def test_degrades_to_a_canned_line_when_the_llm_is_off(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    await store_week(app, {1: 30}, {1: "Ana"})
    await opt_in(app, 1)

    roast = await service(app, None).roast_week(CHAT_ID, WEEK, random.Random(0))

    assert roast is not None
    assert roast.source is RoastSource.CANNED
    assert "Ana" in roast.text


async def test_degrades_when_the_llm_is_over_budget(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    await store_week(app, {1: 30}, {1: "Ana"})
    await opt_in(app, 1)

    over_budget = FakeRoaster(reply=None)
    roast = await service(app, over_budget).roast_week(CHAT_ID, WEEK, random.Random(0))
    assert roast is not None and roast.source is RoastSource.CANNED
    assert len(over_budget.prompts) == 1


async def test_a_raising_roaster_still_gets_a_canned_line(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    await store_week(app, {1: 30}, {1: "Ana"})
    await opt_in(app, 1)
    broken = FakeRoaster()
    broken.fail = True

    roast = await service(app, broken).roast_week(CHAT_ID, WEEK, random.Random(0))

    assert roast is not None and roast.source is RoastSource.CANNED


async def test_bromas_off_hides_a_stored_roast(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    await store_week(app, {1: 30}, {1: "Ana"})
    await opt_in(app, 1)
    roasts = service(app, FakeRoaster())
    await roasts.roast_week(CHAT_ID, WEEK, random.Random(0))
    assert await roasts.for_week(CHAT_ID, WEEK) is not None

    await app.prefs.set(CHAT_ID, 1, JOKES_PREF, PREF_OFF, local(WEEK, 20))
    assert await roasts.for_week(CHAT_ID, WEEK) is None


async def test_forget_deletes_the_roast(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    repo = RoastRepository(db)
    now = datetime(2026, 6, 8, tzinfo=UTC)
    await repo.save(CHAT_ID, WEEK, 1, "texto", RoastSource.CANNED, now)
    assert await repo.save(CHAT_ID, WEEK, 2, "otro", RoastSource.CANNED, now) is False

    await app.privacy.opt_out_progression(CHAT_ID, 1)
    assert await repo.for_week(CHAT_ID, WEEK) is not None

    await app.privacy.forget_user([CHAT_ID], 1)
    assert await repo.for_week(CHAT_ID, WEEK) is None


# -- weekly report --------------------------------------------------------------


async def test_weekly_report_carries_the_roast(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    await store_week(app, {1: 30}, {1: "Ana"})
    await opt_in(app, 1)
    task = WeeklyReportTask(app.messages, roasts=service(app, FakeRoaster("Ana <3 el chat.")))

    await task.compute(CHAT_ID, WEEK, random.Random(0))
    report = await task.render(CHAT_ID, WEEK)

    assert "El roast de la semana" in report
    assert "Ana &lt;3 el chat." in report
    assert len(split_message(report)) == 1


async def test_weekly_report_survives_a_broken_roast_service(db, tmp_path: Path) -> None:
    class Broken:
        async def roast_week(self, *args: object) -> None:
            raise RuntimeError("boom")

        async def for_week(self, *args: object) -> None:
            raise RuntimeError("boom")

    app = build_app(db, tmp_path)
    task = WeeklyReportTask(app.messages, roasts=Broken())  # type: ignore[arg-type]
    await task.compute(CHAT_ID, WEEK, random.Random(0))
    report = await task.render(CHAT_ID, WEEK)
    assert "Resumen del chat semanal" in report
    assert "roast" not in report


# -- LLM gateway and /estado -----------------------------------------------------


class FakeCatalog:
    async def candidates(self, **kwargs: object) -> list[str]:
        return ["cheap/model"]

    async def price_of(self, model: str) -> tuple[float, float]:
        return (0.0, 0.0)

    async def all_models(self) -> list[object]:
        return []


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def complete(self, *, model: str, **kwargs: object) -> Completion:
        self.calls.append({"model": model, **kwargs})
        return Completion(text="Párrafo @Ana\ncon guasa.", cost=0.0002, finish_reason="stop")


def gateway(db, tmp_path: Path, client: FakeClient, **llm: object) -> LLMGateway:
    return LLMGateway(
        settings=settings(tmp_path, api_key="test-key", **llm),
        db=db,
        catalog=FakeCatalog(),  # type: ignore[arg-type]
        client=client,
    )


async def test_roast_goes_through_the_zdr_gateway_and_is_accounted(db, tmp_path: Path) -> None:
    client = FakeClient()
    llm = gateway(db, tmp_path, client)

    text = await llm.roast("Persona: Ana", chat_id=CHAT_ID)

    assert text == "Párrafo @Ana\ncon guasa."
    call = client.calls[0]
    assert call["max_tokens"] == ROAST_MAX_TOKENS + REASONING_HEADROOM
    assert call["extra_body"]["provider"]["zdr"] is True  # type: ignore[index]
    assert call["extra_body"]["provider"]["data_collection"] == "deny"  # type: ignore[index]
    row = await db.fetchone("SELECT purpose, status, cost_usd FROM llm_usage")
    assert (row["purpose"], row["status"], row["cost_usd"]) == ("roast", "final", 0.0002)
    assert await llm.spent_this_month(Purpose.ROAST) == 0.0002
    assert await llm.spent_this_month(Purpose.SUMMARY) == 0.0


async def test_roast_budget_is_a_hard_sub_cap(db, tmp_path: Path) -> None:
    client = FakeClient()
    llm = gateway(db, tmp_path, client, roast_budget_usd=0.0)

    assert await llm.roast("Persona: Ana", chat_id=CHAT_ID) is None
    assert client.calls == []
    assert await db.scalar("SELECT COUNT(*) FROM llm_usage") == 0


async def test_roast_budget_counts_only_roasts(db, tmp_path: Path) -> None:
    client = FakeClient()
    llm = gateway(db, tmp_path, client, roast_budget_usd=0.002)
    # Earlier summary spend does not eat the roast's cap...
    await db.execute(
        """
        INSERT INTO llm_usage (chat_id, role, model, prompt_tokens, completion_tokens,
                               cost_usd, created_at, status, purpose)
        VALUES (?, 'fast', 'm', 0, 0, 0.5, ?, 'final', 'summary')
        """,
        (CHAT_ID, datetime.now(UTC).isoformat()),
    )
    assert await llm.roast("Persona: Ana") is not None
    # ...but earlier roast spend does.
    await db.execute("UPDATE llm_usage SET cost_usd = 0.002 WHERE purpose = 'roast'")
    assert await llm.roast("Persona: Ana") is None
    assert len(client.calls) == 1


async def test_the_whole_feature_with_the_real_gateway(db, tmp_path: Path) -> None:
    client = FakeClient()
    app = build_app(db, tmp_path, summarizer=gateway(db, tmp_path, client), api_key="test-key")
    await store_week(app, {1: 30}, {1: "Ana"})
    await opt_in(app, 1)

    roast = await build_roast_service(app).roast_week(CHAT_ID, WEEK, random.Random(0))

    assert roast is not None and roast.source is RoastSource.LLM
    # Cleaned before it is stored: one line, no @mention.
    assert roast.text == "Párrafo Ana con guasa."
    assert SECRET not in str(client.calls[0]["user"])


async def test_without_a_key_the_roast_service_has_no_llm(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    await store_week(app, {1: 30}, {1: "Ana"})
    await opt_in(app, 1)
    roast = await build_roast_service(app).roast_week(CHAT_ID, WEEK, random.Random(0))
    assert roast is not None and roast.source is RoastSource.CANNED


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.texts.append(text)


def admin_update() -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=SimpleNamespace(id=1),
        effective_message=FakeMessage(),
    )


async def test_estado_shows_the_roast_spend_and_cap(db, tmp_path: Path) -> None:
    client = FakeClient()
    llm = gateway(db, tmp_path, client, roast_budget_usd=0.05)
    app = build_app(db, tmp_path, summarizer=llm, api_key="test-key", roast_budget_usd=0.05)
    await llm.roast("Persona: Ana", chat_id=CHAT_ID)

    status = await app.llm_status()
    assert status.roast_spent_usd == 0.0002
    assert status.roast_budget_usd == 0.05

    update = admin_update()
    await AdminHandlers(app).status(update, SimpleNamespace())  # type: ignore[arg-type]
    assert "Roast semanal:</b> $0.0002 de $0.05 este mes" in update.effective_message.texts[0]


async def test_estado_says_the_roast_is_canned_without_an_llm(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    update = admin_update()
    await AdminHandlers(app).status(update, SimpleNamespace())  # type: ignore[arg-type]
    assert "Roast semanal:</b> frases de reserva" in update.effective_message.texts[0]


# -- schema and copy --------------------------------------------------------------


async def test_v11_adds_roasts_and_llm_purpose(tmp_path: Path) -> None:
    async with aiosqlite.connect(tmp_path / "m.db") as connection:
        assert await migrate(connection, target=11) == 11
        assert {"chat_id", "week_start", "user_id", "text", "source", "created_at"} <= (
            await table_columns(connection, "weekly_roasts")
        )
        assert "purpose" in await table_columns(connection, "llm_usage")

        # Replaying v11 must be a no-op.
        await connection.execute("PRAGMA user_version = 10")
        await connection.commit()
        assert await migrate(connection, target=11) == 11


def test_privacy_help_and_bromas_explain_the_feature() -> None:
    privacy = privacy_text(30, "zdr_strict")
    assert "monólogo" in privacy
    assert "roast semanal" in privacy
    assert "nunca el texto" in privacy
    assert "monólogo" in help_text()
    assert "roast" in jokes_text(False)
    assert "monólogo" in jokes_off_text()
