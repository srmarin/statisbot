"""/recordatorio: parsing, caps, exactly-once delivery, restarts and privacy."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiosqlite
import pytest

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.connection import Database
from statisbot.db.migrations import migrate
from statisbot.db.privacy import PrivacyRepository
from statisbot.db.reminders import ReminderRepository
from statisbot.domain.ownership import TABLES_BY_NAME, DateKind, Retention
from statisbot.domain.reminders import (
    CLAIM_TIMEOUT,
    LATE_LIMIT,
    MAX_ATTEMPTS,
    MAX_PER_CHAT,
    MAX_PER_MEMBER,
    MAX_TEXT_LENGTH,
    ReminderError,
    ReminderProblem,
    parse_reminder,
)
from statisbot.domain.time import ChatClock
from statisbot.handlers.reminders import ReminderHandlers, parse_cancel_callback
from statisbot.rendering.reminders import reminder_problem_text
from statisbot.rendering.reports import help_text, privacy_text
from statisbot.services.reminders import ReminderService

CHAT_ID = -100
OTHER_CHAT = -200
CLOCK = ChatClock("Europe/Madrid")
TZ = CLOCK.tz

# Wednesday 2 December 2026, 12:00 in Madrid.
NOW = datetime(2026, 12, 2, 12, 0, tzinfo=TZ).astimezone(UTC)


def local(*args: int) -> datetime:
    return datetime(*args, tzinfo=TZ).astimezone(UTC)  # type: ignore[misc]


class MovableClock:
    """The Madrid clock with a hand you can move."""

    def __init__(self, now: datetime = NOW) -> None:
        self.current = now

    def now(self) -> datetime:
        return self.current

    def today(self) -> date:
        return self.current.astimezone(TZ).date()

    def __getattr__(self, name: str) -> Any:
        return getattr(CLOCK, name)


class FakeBot:
    def __init__(self, failures: int = 0) -> None:
        self.sent: list[tuple[int, str]] = []
        self.failures = failures

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> None:
        if self.failures:
            self.failures -= 1
            raise RuntimeError("telegram is down")
        self.sent.append((chat_id, text))


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.markups: list[Any] = []

    async def reply_text(self, text: str, reply_markup: Any = None, **kwargs: object) -> None:
        self.texts.append(text)
        self.markups.append(reply_markup)


class FakeQuery:
    def __init__(self, data: str) -> None:
        self.data = data
        self.answers: list[tuple[str | None, bool]] = []
        self.edits: list[str] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text: str, **kwargs: object) -> None:
        self.edits.append(text)


def settings(tmp_path: Path, admins: set[int] | None = None) -> Settings:
    return Settings(
        telegram={
            "bot_token": "123:abc",
            "allowed_chat_ids": {CHAT_ID, OTHER_CHAT},
            "admin_user_ids": admins or set(),
        },
        app={"db_path": tmp_path / "live.db"},
    )


def build(db: Database, tmp_path: Path, clock: MovableClock, **kwargs: Any) -> AppContext:
    app = AppContext.build(settings(tmp_path, **kwargs), db=db)
    app.clock = clock  # type: ignore[assignment]
    return app


def user(user_id: int, name: str = "Ana") -> SimpleNamespace:
    return SimpleNamespace(
        id=user_id, full_name=name, first_name=name, last_name=None, username=None
    )


def update(user_id: int = 1, *, query: FakeQuery | None = None, name: str = "Ana") -> Any:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=user(user_id, name),
        effective_message=FakeMessage(),
        callback_query=query,
    )


def args(text: str) -> Any:
    return SimpleNamespace(args=text.split())


def service(db: Database, clock: MovableClock, app: AppContext) -> ReminderService:
    return ReminderService(ReminderRepository(db), app.users, clock)  # type: ignore[arg-type]


async def rows(db: Database) -> int:
    return int(await db.scalar("SELECT COUNT(*) FROM reminders"))


# -- parsing -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "due", "text"),
    [
        ("2h comprar hielo", NOW + timedelta(hours=2), "comprar hielo"),
        ("30m sacar la pizza", NOW + timedelta(minutes=30), "sacar la pizza"),
        ("1d regar", NOW + timedelta(days=1), "regar"),
        ("1h30m algo", NOW + timedelta(hours=1, minutes=30), "algo"),
        ("45min algo", NOW + timedelta(minutes=45), "algo"),
        ("mañana 10:00 llamar", local(2026, 12, 3, 10, 0), "llamar"),
        ("Manana 9:05 llamar", local(2026, 12, 3, 9, 5), "llamar"),
        ("hoy 18:30 cena", local(2026, 12, 2, 18, 30), "cena"),
        ("18:30 cena", local(2026, 12, 2, 18, 30), "cena"),
        ("24/12 18:00 Nochebuena", local(2026, 12, 24, 18, 0), "Nochebuena"),
        ("05/01/2027 10:00 reyes", local(2027, 1, 5, 10, 0), "reyes"),
    ],
)
def test_parse_accepts_relative_and_absolute_times(raw: str, due: datetime, text: str) -> None:
    request = parse_reminder(raw, NOW, TZ)
    assert request.due_at == due
    assert request.due_at.tzinfo is UTC
    assert request.text == text


@pytest.mark.parametrize(
    ("raw", "problem"),
    [
        ("hoy 11:00 tarde", ReminderProblem.PAST),
        ("11:59 casi", ReminderProblem.PAST),
        ("01/12 10:00 ayer", ReminderProblem.PAST),
        ("01/12/2025 10:00 hace un año", ReminderProblem.PAST),
        ("366d muy lejos", ReminderProblem.TOO_FAR),
        ("01/01/2028 10:00 muy lejos", ReminderProblem.TOO_FAR),
        ("999999d absurdo", ReminderProblem.TOO_FAR),
        ("0m ahora", ReminderProblem.USAGE),
        ("2h", ReminderProblem.NO_TEXT),
        ("mañana comprar", ReminderProblem.USAGE),
        ("31/02 10:00 imposible", ReminderProblem.USAGE),
        ("luego comprar", ReminderProblem.USAGE),
        ("25:00 nunca", ReminderProblem.USAGE),
        ("2h " + "x" * (MAX_TEXT_LENGTH + 1), ReminderProblem.TOO_LONG),
    ],
)
def test_parse_rejects_past_absurd_and_malformed(raw: str, problem: ReminderProblem) -> None:
    with pytest.raises(ReminderError) as caught:
        parse_reminder(raw, NOW, TZ)
    assert caught.value.problem is problem


def test_parse_accepts_exactly_one_year() -> None:
    assert parse_reminder("365d aniversario", NOW, TZ).due_at == NOW + timedelta(days=365)


def test_every_problem_has_a_message() -> None:
    for problem in ReminderProblem:
        assert reminder_problem_text(problem)


# -- schema and registry -----------------------------------------------------


async def test_v13_creates_reminders_and_replays(tmp_path: Path) -> None:
    async with aiosqlite.connect(tmp_path / "m.db") as connection:
        await migrate(connection, target=12)
        await migrate(connection, target=13)
        # Replaying the step (a crash before user_version was bumped) is a no-op.
        await connection.execute("PRAGMA user_version = 12")
        assert await migrate(connection, target=13) == 13
        cursor = await connection.execute("PRAGMA table_info(reminders)")
        columns = {row[1] for row in await cursor.fetchall()}
    assert {"chat_id", "user_id", "text", "due_at", "claimed_at", "attempts"} <= columns


def test_reminders_are_registered_as_content_owned_by_their_creator() -> None:
    policy = TABLES_BY_NAME["reminders"]
    assert policy.owner_columns == ("user_id",)
    assert policy.date_column == "due_at"
    assert policy.date_kind is DateKind.TIMESTAMP
    assert policy.retention is Retention.CONTENT


# -- commands ----------------------------------------------------------------


async def test_command_stores_and_confirms(db: Database, tmp_path: Path) -> None:
    app = build(db, tmp_path, MovableClock())
    handlers = ReminderHandlers(app)
    upd = update()
    await handlers.remind(upd, args("2h comprar <hielo>"))

    assert "hoy a las 14:00" in upd.effective_message.texts[0]
    assert "comprar &lt;hielo&gt;" in upd.effective_message.texts[0]
    assert await rows(db) == 1
    # The creator's name is known for the mention even if they never chatted.
    assert await app.users.names(CHAT_ID, [1]) == {1: "Ana"}


async def test_command_rejects_the_past_and_stores_nothing(db: Database, tmp_path: Path) -> None:
    handlers = ReminderHandlers(build(db, tmp_path, MovableClock()))
    upd = update()
    await handlers.remind(upd, args("hoy 09:00 desayunar"))
    assert upd.effective_message.texts == [reminder_problem_text(ReminderProblem.PAST)]

    upd = update()
    await handlers.remind(upd, args("500d jubilarme"))
    assert upd.effective_message.texts == [reminder_problem_text(ReminderProblem.TOO_FAR)]

    upd = update()
    await handlers.remind(upd, args(""))
    assert upd.effective_message.texts == [reminder_problem_text(ReminderProblem.USAGE)]
    assert await rows(db) == 0


async def test_forgotten_member_cannot_store_reminders(db: Database, tmp_path: Path) -> None:
    app = build(db, tmp_path, MovableClock())
    await app.users.set_opted_out(CHAT_ID, 1, "", None, True)
    upd = update()
    await ReminderHandlers(app).remind(upd, args("2h algo"))
    assert upd.effective_message.texts == [reminder_problem_text(ReminderProblem.OPTED_OUT)]
    assert await rows(db) == 0


async def test_caps_per_member_and_per_chat(db: Database, tmp_path: Path) -> None:
    app = build(db, tmp_path, MovableClock())
    reminders = service(db, app.clock, app)  # type: ignore[arg-type]
    for _ in range(MAX_PER_MEMBER):
        await reminders.create(CHAT_ID, 1, "2h algo")
    with pytest.raises(ReminderError) as caught:
        await reminders.create(CHAT_ID, 1, "2h otra")
    assert caught.value.problem is ReminderProblem.MEMBER_CAP
    # Another chat has its own budget.
    await reminders.create(OTHER_CHAT, 1, "2h algo")

    # Fill the chat with other members, each under their own cap.
    for index in range(MAX_PER_CHAT - MAX_PER_MEMBER):
        await reminders.create(CHAT_ID, 2 + index // MAX_PER_MEMBER, "2h algo")
    with pytest.raises(ReminderError) as caught:
        await reminders.create(CHAT_ID, 99, "2h una más")
    assert caught.value.problem is ReminderProblem.CHAT_CAP


async def test_list_shows_everyone_but_offers_only_your_own_buttons(
    db: Database, tmp_path: Path
) -> None:
    app = build(db, tmp_path, MovableClock())
    handlers = ReminderHandlers(app)
    await handlers.remind(update(1, name="Ana"), args("2h hielo"))
    await handlers.remind(update(2, name="Luis"), args("mañana 10:00 pan"))

    upd = update(1)
    await handlers.pending(upd, SimpleNamespace(args=[]))
    text = upd.effective_message.texts[0]
    assert "Ana" in text and "hielo" in text
    assert "Luis" in text and "mañana a las 10:00" in text
    markup = upd.effective_message.markups[0]
    buttons = [button for row in markup.inline_keyboard for button in row]
    assert [button.text for button in buttons] == ["❌ Cancelar 1"]


async def test_admin_sees_every_cancel_button(db: Database, tmp_path: Path) -> None:
    app = build(db, tmp_path, MovableClock(), admins={9})
    handlers = ReminderHandlers(app)
    await handlers.remind(update(1), args("2h hielo"))
    await handlers.remind(update(2), args("3h pan"))
    upd = update(9)
    await handlers.pending(upd, SimpleNamespace(args=[]))
    buttons = [b for row in upd.effective_message.markups[0].inline_keyboard for b in row]
    assert len(buttons) == 2


async def test_empty_list_has_no_keyboard(db: Database, tmp_path: Path) -> None:
    handlers = ReminderHandlers(build(db, tmp_path, MovableClock()))
    upd = update()
    await handlers.pending(upd, SimpleNamespace(args=[]))
    assert "No hay recordatorios" in upd.effective_message.texts[0]
    assert upd.effective_message.markups == [None]


async def test_only_the_creator_can_cancel(db: Database, tmp_path: Path) -> None:
    app = build(db, tmp_path, MovableClock())
    handlers = ReminderHandlers(app)
    await handlers.remind(update(1), args("2h hielo"))
    reminder_id = (await ReminderRepository(db).pending(CHAT_ID))[0].id

    query = FakeQuery(f"rem:del:{reminder_id}")
    await handlers.callback(update(2, query=query), SimpleNamespace())
    assert query.answers == [("Este recordatorio no es tuyo.", True)]
    assert await rows(db) == 1

    query = FakeQuery(f"rem:del:{reminder_id}")
    await handlers.callback(update(1, query=query), SimpleNamespace())
    assert query.answers == [("Cancelado.", False)]
    assert "No hay recordatorios" in query.edits[0]
    assert await rows(db) == 0

    # A stale button for a reminder that no longer exists.
    query = FakeQuery(f"rem:del:{reminder_id}")
    await handlers.callback(update(1, query=query), SimpleNamespace())
    assert query.answers == [("Ese recordatorio ya no existe.", False)]


def test_cancel_callback_is_parsed_strictly() -> None:
    assert parse_cancel_callback("rem:del:7") == 7
    for data in ("rem:del", "rem:del:x", "rem:del:-1", "rem:ok:7", "sum:del:7", "rem:del:7:1"):
        assert parse_cancel_callback(data) is None


# -- delivery ----------------------------------------------------------------


async def deliver(app: AppContext, bot: FakeBot) -> None:
    await ReminderHandlers(app).deliver(SimpleNamespace(bot=bot))


async def test_due_reminder_is_sent_once_mentions_the_creator_and_disappears(
    db: Database, tmp_path: Path
) -> None:
    clock = MovableClock()
    app = build(db, tmp_path, clock)
    await ReminderHandlers(app).remind(update(42, name="Ana <3"), args("30m comprar hielo"))

    bot = FakeBot()
    await deliver(app, bot)
    assert bot.sent == []  # not due yet

    clock.current = NOW + timedelta(minutes=30)
    await deliver(app, bot)
    await deliver(app, bot)
    clock.current += timedelta(minutes=1)
    await deliver(app, bot)

    assert len(bot.sent) == 1
    chat_id, text = bot.sent[0]
    assert chat_id == CHAT_ID
    assert '<a href="tg://user?id=42">Ana &lt;3</a>' in text
    assert "comprar hielo" in text
    assert "retraso" not in text
    assert await rows(db) == 0


async def test_overlapping_ticks_send_once(db: Database, tmp_path: Path) -> None:
    clock = MovableClock()
    app = build(db, tmp_path, clock)
    reminders = service(db, clock, app)
    for _ in range(3):
        await reminders.create(CHAT_ID, 1, "1m algo")
    clock.current = NOW + timedelta(minutes=2)

    bot = FakeBot()
    await asyncio.gather(*(deliver(app, bot) for _ in range(4)))
    assert len(bot.sent) == 3
    assert await rows(db) == 0


async def test_a_restart_keeps_a_pending_reminder(tmp_path: Path) -> None:
    path = tmp_path / "live.db"
    clock = MovableClock()

    first = Database(path, readers=1)
    await first.connect()
    app = build(first, tmp_path, clock)
    await ReminderHandlers(app).remind(update(1), args("2h hielo"))
    await first.close()

    clock.current = NOW + timedelta(hours=2, seconds=30)
    second = Database(path, readers=1)
    await second.connect()
    try:
        app = build(second, tmp_path, clock)
        bot = FakeBot()
        await deliver(app, bot)
        assert len(bot.sent) == 1
        assert await rows(second) == 0
    finally:
        await second.close()


async def test_a_crash_after_claiming_never_sends_twice(db: Database, tmp_path: Path) -> None:
    clock = MovableClock()
    app = build(db, tmp_path, clock)
    reminders = service(db, clock, app)
    await reminders.create(CHAT_ID, 1, "1m algo")
    clock.current = NOW + timedelta(minutes=1)

    # The process claims, maybe sends, and dies before deleting.
    claimed = await ReminderRepository(db).claim_due([CHAT_ID], clock.current, limit=5)
    assert len(claimed) == 1

    bot = FakeBot()
    await deliver(app, bot)  # the claim is fresh: hands off
    clock.current += CLAIM_TIMEOUT + timedelta(seconds=1)
    await deliver(app, bot)  # the claim is stale: dropped, not re-sent
    assert bot.sent == []
    assert await rows(db) == 0


async def test_failed_send_retries_then_drops(db: Database, tmp_path: Path) -> None:
    clock = MovableClock()
    app = build(db, tmp_path, clock)
    reminders = service(db, clock, app)
    await reminders.create(CHAT_ID, 1, "1m uno")
    clock.current = NOW + timedelta(minutes=1)

    # One failure, then success on the next tick.
    bot = FakeBot(failures=1)
    await deliver(app, bot)
    assert bot.sent == [] and await rows(db) == 1
    clock.current += timedelta(minutes=1)
    await deliver(app, bot)
    assert len(bot.sent) == 1 and await rows(db) == 0

    # Always failing: dropped after MAX_ATTEMPTS.
    clock.current = NOW
    await reminders.create(CHAT_ID, 1, "1m dos")
    bot = FakeBot(failures=100)
    for tick in range(MAX_ATTEMPTS):
        clock.current = NOW + timedelta(minutes=1 + tick)
        await deliver(app, bot)
    assert bot.failures == 100 - MAX_ATTEMPTS
    assert await rows(db) == 0


async def test_late_delivery_is_flagged_and_very_late_is_dropped(
    db: Database, tmp_path: Path
) -> None:
    clock = MovableClock()
    app = build(db, tmp_path, clock)
    reminders = service(db, clock, app)
    await reminders.create(CHAT_ID, 1, "1m pronto")
    await reminders.create(CHAT_ID, 1, "1d tarde")

    clock.current = NOW + timedelta(minutes=20)
    bot = FakeBot()
    await deliver(app, bot)
    assert len(bot.sent) == 1 and "con retraso" in bot.sent[0][1]

    # The bot was down far longer than LATE_LIMIT: nothing is sent, nothing remains.
    clock.current = NOW + timedelta(days=1) + LATE_LIMIT + timedelta(minutes=1)
    await deliver(app, bot)
    assert len(bot.sent) == 1
    assert await rows(db) == 0


async def test_chats_off_the_allowlist_are_not_delivered(db: Database, tmp_path: Path) -> None:
    clock = MovableClock()
    app = build(db, tmp_path, clock)
    await ReminderRepository(db).add(
        -999, 1, "x", NOW + timedelta(minutes=1), now=NOW, per_member=5, per_chat=20
    )
    clock.current = NOW + timedelta(minutes=2)
    bot = FakeBot()
    await deliver(app, bot)
    assert bot.sent == []


# -- privacy -----------------------------------------------------------------


async def test_forget_deletes_the_members_reminders_only(db: Database, tmp_path: Path) -> None:
    clock = MovableClock()
    app = build(db, tmp_path, clock)
    reminders = service(db, clock, app)
    await reminders.create(CHAT_ID, 1, "2h mío")
    await reminders.create(OTHER_CHAT, 1, "2h mío también")
    await reminders.create(CHAT_ID, 2, "2h suyo")

    counts = await PrivacyRepository(db).forget_user([CHAT_ID, OTHER_CHAT], 1, now=NOW)
    assert counts["reminders"] == 2
    remaining = await ReminderRepository(db).pending(CHAT_ID)
    assert [r.user_id for r in remaining] == [2]


async def test_retention_prunes_only_long_past_reminders(db: Database, tmp_path: Path) -> None:
    repo = ReminderRepository(db)
    old = datetime.combine(date(2026, 1, 1), time(10), tzinfo=UTC)
    await repo.add(CHAT_ID, 1, "viejo", old, now=old, per_member=5, per_chat=20)
    await repo.add(
        CHAT_ID, 1, "futuro", NOW + timedelta(days=30), now=NOW, per_member=5, per_chat=20
    )
    counts = await PrivacyRepository(db).retention(
        message_cutoff=date(2026, 11, 2),
        ledger_cutoff=date(2026, 9, 1),
        stats_cutoff=None,
    )
    assert counts["reminders"] == 1
    assert [r.text for r in await repo.pending(CHAT_ID)] == ["futuro"]


def test_help_and_privacy_mention_reminders() -> None:
    assert "/recordatorio" in help_text()
    assert "/recordatorios" in help_text()
    assert "recordatorios" in privacy_text(30, "strict").lower()
