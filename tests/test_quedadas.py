"""/quedada: parsing, RSVPs, the once-only reminder, closing and privacy."""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import aiosqlite
import pytest

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.connection import Database
from statisbot.db.migrations import migrate, table_columns
from statisbot.db.privacy import PrivacyRepository, schema_problems
from statisbot.db.quedadas import QuedadaRepository
from statisbot.domain.ownership import TABLES_BY_NAME, Retention
from statisbot.domain.quedadas import (
    MAX_HORIZON,
    REMINDER_LEAD,
    Answer,
    ParseError,
    QuedadaParseError,
    Status,
    countdown,
    parse_callback,
    parse_quedada,
)
from statisbot.domain.time import ChatClock
from statisbot.handlers.quedadas import QuedadaHandlers
from statisbot.rendering.reports import help_text, privacy_text

CHAT_ID = -100
OTHER_CHAT = -200
ADMIN = 99
MADRID = ZoneInfo("Europe/Madrid")


def local(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=MADRID).astimezone(UTC)


# 2026-12-02 is a Wednesday.
WEDNESDAY = date(2026, 12, 2)
SATURDAY = date(2026, 12, 5)
NOW = local(WEDNESDAY, 12)


@dataclasses.dataclass(frozen=True)
class FrozenClock(ChatClock):
    at: datetime = NOW

    def now(self) -> datetime:
        return self.at


def settings(tmp_path: Path, retention_days: int = 30) -> Settings:
    return Settings(
        telegram={
            "bot_token": "123:abc",
            "allowed_chat_ids": {CHAT_ID, OTHER_CHAT},
            "admin_user_ids": {ADMIN},
        },
        app={"db_path": tmp_path / "live.db", "retention_days": retention_days},
    )


def build_app(db: Database, tmp_path: Path, at: datetime = NOW) -> AppContext:
    app = AppContext.build(settings(tmp_path), db=db)
    app.clock = FrozenClock("Europe/Madrid", at)
    return app


def at(app: AppContext, instant: datetime) -> None:
    app.clock = FrozenClock("Europe/Madrid", instant)


# -- Telegram fakes -----------------------------------------------------------


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.markups: list[Any] = []
        self._next_id = 500

    async def reply_text(self, text: str, reply_markup: Any = None, **kwargs: Any) -> Any:
        self.texts.append(text)
        self.markups.append(reply_markup)
        self._next_id += 1
        return SimpleNamespace(message_id=self._next_id)


class FakeQuery:
    def __init__(self, data: str) -> None:
        self.data = data
        self.answers: list[tuple[str | None, bool]] = []
        self.edits: list[tuple[str, Any]] = []

    async def answer(self, text: str | None = None, show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text: str, reply_markup: Any = None, **kwargs: Any) -> None:
        self.edits.append((text, reply_markup))


class FakeBot:
    def __init__(self, *, fail: int = 0) -> None:
        self.sent: list[tuple[int, str]] = []
        self.edited: list[tuple[int, int, str]] = []
        self.fail = fail

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> None:
        if self.fail:
            self.fail -= 1
            raise RuntimeError("telegram is down")
        self.sent.append((chat_id, text))

    async def edit_message_text(
        self, text: str, *, chat_id: int, message_id: int, **kwargs: Any
    ) -> None:
        self.edited.append((chat_id, message_id, text))


def user(user_id: int, name: str = "") -> SimpleNamespace:
    return SimpleNamespace(id=user_id, full_name=name or f"User{user_id}", username=None)


def command(user_id: int, chat_id: int = CHAT_ID) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=user(user_id),
        effective_message=FakeMessage(),
        callback_query=None,
    )


def click(user_id: int, data: str, name: str = "", chat_id: int = CHAT_ID) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=user(user_id, name),
        effective_message=None,
        callback_query=FakeQuery(data),
    )


def ctx(*args: str, bot: FakeBot | None = None) -> SimpleNamespace:
    return SimpleNamespace(args=list(args), bot=bot or FakeBot())


async def create(
    handlers: QuedadaHandlers, *args: str, user_id: int = 1, chat_id: int = CHAT_ID
) -> FakeMessage:
    update = command(user_id, chat_id)
    await handlers.quedada(update, ctx(*args))  # type: ignore[arg-type]
    message: FakeMessage = update.effective_message
    return message


async def vote(
    handlers: QuedadaHandlers, quedada_id: int, user_id: int, answer: Answer, name: str = ""
) -> FakeQuery:
    update = click(user_id, f"qd:{quedada_id}:{answer}", name)
    await handlers.callback(update, ctx())  # type: ignore[arg-type]
    query: FakeQuery = update.callback_query
    return query


async def rsvp_rows(db: Database) -> list[tuple[int, int, str]]:
    rows = await db.fetchall("SELECT quedada_id, user_id, answer FROM quedada_rsvps ORDER BY 2")
    return [(int(row[0]), int(row[1]), str(row[2])) for row in rows]


# -- parsing ------------------------------------------------------------------


def parse(text: str, now: datetime = NOW):  # type: ignore[no-untyped-def]
    return parse_quedada(text.split(), now, MADRID)


def test_parses_weekday_time_and_place() -> None:
    parsed = parse("sábado 21:00 en el bar de Pepe")
    assert parsed.starts_at == local(SATURDAY, 21)
    assert parsed.place == "el bar de Pepe"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("mañana 20:30 cena", local(WEDNESDAY + timedelta(days=1), 20, 30)),
        ("manana a las 20 cena", local(WEDNESDAY + timedelta(days=1), 20)),
        ("pasado mañana 9h", local(WEDNESDAY + timedelta(days=2), 9)),
        ("hoy 21.15", local(WEDNESDAY, 21, 15)),
        ("21:00 el bar", local(WEDNESDAY, 21)),
        ("el Sabado a las 22", local(SATURDAY, 22)),
        ("22:00 sábado", local(SATURDAY, 22)),
        ("05/12 21:00", local(SATURDAY, 21)),
        ("05/12/2026 21:00", local(SATURDAY, 21)),
        # Today's weekday with a time still ahead is today; once passed, next week.
        ("miércoles 20:00", local(WEDNESDAY, 20)),
        ("miercoles 10:00", local(WEDNESDAY + timedelta(days=7), 10)),
    ],
)
def test_parses_spanish_dates(text: str, expected: datetime) -> None:
    assert parse(text).starts_at == expected


def test_a_day_month_already_past_this_year_means_next_year() -> None:
    late_december = local(date(2026, 12, 28), 12)
    parsed = parse("05/01 21:00", late_december)
    assert parsed.starts_at == local(date(2027, 1, 5), 21)


def test_fillers_stay_in_the_place() -> None:
    assert parse("sábado 21:00 el bar de Pepe").place == "el bar de Pepe"
    assert parse("sábado a las 21:00").place == ""


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", ParseError.EMPTY),
        ("sábado en el bar", ParseError.NO_TIME),
        ("sábado 21 en el bar", ParseError.NO_TIME),
        ("hoy 25:00", ParseError.NO_TIME),
        ("hoy 10:00", ParseError.PAST),
        ("01/12/2026 21:00", ParseError.PAST),
        ("31/02 21:00", ParseError.BAD_DATE),
        ("01/06/2027 21:00", ParseError.TOO_FAR),
    ],
)
def test_rejects_bad_and_past_dates(text: str, reason: ParseError) -> None:
    with pytest.raises(QuedadaParseError) as error:
        parse(text)
    assert error.value.reason is reason


def test_local_time_survives_a_dst_change() -> None:
    # 2027-03-28 is the spring-forward Sunday in Madrid: 21:00 is UTC+2.
    before = local(date(2027, 3, 26), 12)
    parsed = parse("domingo 21:00", before)
    assert parsed.starts_at == datetime(2027, 3, 28, 19, tzinfo=UTC)


def test_reminder_is_skipped_inside_the_lead() -> None:
    far = parse("sábado 21:00")
    assert far.remind_at(NOW) == far.starts_at - REMINDER_LEAD
    soon = parse("hoy 13:30")
    assert soon.remind_at(NOW) is None


def test_callback_data_and_countdown() -> None:
    assert parse_callback("qd:12:yes") == (12, Answer.YES)
    assert parse_callback("qd:12:maybe") == (12, Answer.MAYBE)
    assert parse_callback("qd:x:yes") is None
    assert parse_callback("qd:12:nope") is None
    assert parse_callback("sum:today") is None

    start = NOW + timedelta(days=3, hours=1)
    assert countdown(start, NOW) == "faltan 3 días"
    assert countdown(NOW + timedelta(hours=2, minutes=5), NOW) == "faltan 2 h 5 min"
    assert countdown(NOW + timedelta(minutes=10), NOW) == "faltan 10 min"
    assert countdown(NOW - timedelta(minutes=1), NOW) == "ya ha empezado"


# -- schema and registry ------------------------------------------------------


async def test_v12_creates_the_tables_and_replays(tmp_path: Path) -> None:
    async with aiosqlite.connect(tmp_path / "m.db") as connection:
        assert await migrate(connection, target=12) == 12
        assert {"id", "chat_id", "creator_user_id", "starts_at", "remind_at", "reminded_at"} <= (
            await table_columns(connection, "quedadas")
        )
        assert {"quedada_id", "user_id", "answer"} <= await table_columns(
            connection, "quedada_rsvps"
        )
        await connection.execute("PRAGMA user_version = 11")
        await connection.commit()
        assert await migrate(connection, target=12) == 12


async def test_tables_are_registered_for_forget_and_retention(db: Database) -> None:
    assert await schema_problems(db) == []
    rsvps = TABLES_BY_NAME["quedada_rsvps"]
    assert rsvps.owner_columns == ("user_id",)
    assert rsvps.retention is Retention.LEDGER
    plans = TABLES_BY_NAME["quedadas"]
    assert plans.reference_columns == ("creator_user_id",)
    assert plans.retention is Retention.CONTENT
    # The horizon is under the 90-day ledger floor, so retention never prunes
    # the RSVP of an open plan.
    assert timedelta(days=90) > MAX_HORIZON


# -- command and buttons ------------------------------------------------------


async def test_create_posts_a_poll_with_buttons(db: Database, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)

    message = await create(handlers, "sábado", "21:00", "en", "el", "bar", "de", "Pepe")

    assert "sábado 5/12 a las 21:00" in message.texts[0]
    assert "el bar de Pepe" in message.texts[0]
    assert "faltan 3 días" in message.texts[0]
    buttons = message.markups[0].inline_keyboard[0]
    quedada = await QuedadaRepository(db).active(CHAT_ID)
    assert quedada is not None
    assert [button.text for button in buttons] == ["✅ Voy", "🤔 Quizá", "❌ No voy"]
    assert [button.callback_data for button in buttons] == [
        f"qd:{quedada.id}:yes",
        f"qd:{quedada.id}:maybe",
        f"qd:{quedada.id}:no",
    ]
    assert quedada.message_id == 501
    assert quedada.remind_at == local(SATURDAY, 19)


async def test_parse_errors_are_explained(db: Database, tmp_path: Path) -> None:
    handlers = QuedadaHandlers(build_app(db, tmp_path))
    message = await create(handlers, "hoy", "09:00")
    assert "ya ha pasado" in message.texts[0]
    assert await QuedadaRepository(db).active(CHAT_ID) is None

    message = await create(handlers)
    assert "/quedada sábado 21:00" in message.texts[0]


async def test_one_active_plan_per_chat(db: Database, tmp_path: Path) -> None:
    handlers = QuedadaHandlers(build_app(db, tmp_path))
    await create(handlers, "sábado", "21:00")
    second = await create(handlers, "domingo", "21:00", user_id=2)
    assert "Ya hay una quedada" in second.texts[0]
    # Another chat is independent.
    other = await create(handlers, "domingo", "21:00", chat_id=OTHER_CHAT)
    assert "Quedada" in other.texts[0]

    # /quedada with no arguments shows the open plan again.
    shown = await create(handlers)
    assert "sábado 5/12" in shown.texts[0]


async def test_buttons_update_live_counts(db: Database, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "sábado", "21:00")
    quedada = await QuedadaRepository(db).active(CHAT_ID)
    assert quedada is not None

    await vote(handlers, quedada.id, 1, Answer.YES, "Ana")
    await vote(handlers, quedada.id, 2, Answer.MAYBE, "Bea")
    query = await vote(handlers, quedada.id, 3, Answer.YES, "Carlos")

    assert query.answers == [("Apuntado: ✅ Voy", False)]
    text, markup = query.edits[-1]
    assert "✅ Voy (2): Ana, Carlos" in text
    assert "🤔 Quizá (1): Bea" in text
    assert "❌ No voy (0)" in text
    assert markup is not None

    # Changing your mind moves you, it does not add a second vote.
    query = await vote(handlers, quedada.id, 2, Answer.NO, "Bea")
    text, _ = query.edits[-1]
    assert "🤔 Quizá (0)" in text
    assert "❌ No voy (1): Bea" in text
    assert len(await rsvp_rows(db)) == 3


async def test_opted_out_members_cannot_vote(db: Database, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "sábado", "21:00")
    quedada = await QuedadaRepository(db).active(CHAT_ID)
    assert quedada is not None
    await app.users.set_opted_out(CHAT_ID, 7, "", None, True)

    query = await vote(handlers, quedada.id, 7, Answer.YES)

    assert query.answers[0][1] is True
    assert await rsvp_rows(db) == []


async def test_rsvps_survive_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "live.db"
    first = Database(path)
    await first.connect()
    handlers = QuedadaHandlers(build_app(first, tmp_path))
    await create(handlers, "sábado", "21:00")
    quedada = await QuedadaRepository(first).active(CHAT_ID)
    assert quedada is not None
    await vote(handlers, quedada.id, 1, Answer.YES, "Ana")
    await vote(handlers, quedada.id, 2, Answer.MAYBE, "Bea")
    await first.close()

    second = Database(path)
    await second.connect()
    try:
        app = build_app(second, tmp_path)
        handlers = QuedadaHandlers(app)
        assert await QuedadaRepository(second).active(CHAT_ID) == quedada
        query = await vote(handlers, quedada.id, 3, Answer.YES, "Carlos")
        text, _ = query.edits[-1]
        assert "✅ Voy (2): Ana, Carlos" in text
        assert "🤔 Quizá (1): Bea" in text

        # The reminder of the restarted process still includes everyone.
        at(app, local(SATURDAY, 19))
        bot = FakeBot()
        await handlers.run_due(SimpleNamespace(bot=bot))
        assert len(bot.sent) == 1
        assert "Ana, Carlos" in bot.sent[0][1]
    finally:
        await second.close()


# -- reminder -----------------------------------------------------------------


async def test_reminder_fires_once_and_only_for_the_right_plan(
    db: Database, tmp_path: Path
) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "sábado", "21:00", "bar")
    await create(handlers, "domingo", "21:00", "cine", chat_id=OTHER_CHAT)
    bot = FakeBot()

    at(app, local(SATURDAY, 18, 59))
    await handlers.run_due(SimpleNamespace(bot=bot))
    assert bot.sent == []

    at(app, local(SATURDAY, 19))
    await handlers.run_due(SimpleNamespace(bot=bot))
    at(app, local(SATURDAY, 19, 1))
    await handlers.run_due(SimpleNamespace(bot=bot))
    # A second process (a restart) sees the claim and stays quiet.
    restarted = QuedadaHandlers(app)
    await restarted.run_due(SimpleNamespace(bot=bot))

    assert len(bot.sent) == 1
    chat_id, text = bot.sent[0]
    assert chat_id == CHAT_ID
    assert "Recordatorio" in text and "bar" in text and "faltan 2 h" in text

    at(app, local(SATURDAY + timedelta(days=1), 19))
    await handlers.run_due(SimpleNamespace(bot=bot))
    reminders = [sent for sent in bot.sent if "Recordatorio" in sent[1]]
    assert [chat for chat, _ in reminders] == [CHAT_ID, OTHER_CHAT]
    assert "cine" in reminders[1][1]


async def test_a_failed_reminder_is_released_and_retried_once(db: Database, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "sábado", "21:00")
    bot = FakeBot(fail=1)

    at(app, local(SATURDAY, 19))
    await handlers.run_due(SimpleNamespace(bot=bot))
    assert bot.sent == []
    at(app, local(SATURDAY, 19, 1))
    await handlers.run_due(SimpleNamespace(bot=bot))
    await handlers.run_due(SimpleNamespace(bot=bot))

    assert len(bot.sent) == 1


async def test_a_plan_inside_the_lead_gets_no_reminder(db: Database, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "hoy", "13:00")
    bot = FakeBot()

    at(app, local(WEDNESDAY, 12, 30))
    await handlers.run_due(SimpleNamespace(bot=bot))

    assert bot.sent == []


async def test_a_reminder_missed_while_down_is_not_sent_after_the_start(
    db: Database, tmp_path: Path
) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "sábado", "21:00")
    bot = FakeBot()

    at(app, local(SATURDAY, 22))
    await handlers.run_due(SimpleNamespace(bot=bot))

    assert len(bot.sent) == 1
    assert "Recordatorio" not in bot.sent[0][1]
    assert "Quedada cerrada" in bot.sent[0][1]


# -- closing ------------------------------------------------------------------


async def test_start_closes_with_a_final_headcount_and_purges_rsvps(
    db: Database, tmp_path: Path
) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "sábado", "21:00", "bar")
    quedada = await QuedadaRepository(db).active(CHAT_ID)
    assert quedada is not None
    await vote(handlers, quedada.id, 1, Answer.YES, "Ana")
    await vote(handlers, quedada.id, 2, Answer.YES, "Bea")
    await vote(handlers, quedada.id, 3, Answer.NO, "Carlos")
    bot = FakeBot()

    at(app, local(SATURDAY, 21))
    await handlers.run_due(SimpleNamespace(bot=bot))
    await handlers.run_due(SimpleNamespace(bot=bot))

    finals = [text for _, text in bot.sent if "Quedada cerrada" in text]
    assert len(finals) == 1
    assert "Al final vais 2" in finals[0]
    assert "Ana, Bea" in finals[0]
    # The poll message loses its buttons.
    assert bot.edited == [(CHAT_ID, 501, finals[0])]

    assert await rsvp_rows(db) == []
    closed = await QuedadaRepository(db).get(quedada.id)
    assert closed is not None and closed.status is Status.CLOSED
    assert closed.counts == {Answer.YES: 2, Answer.MAYBE: 0, Answer.NO: 1}


async def test_a_closed_plan_stops_accepting_votes(db: Database, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "sábado", "21:00")
    quedada = await QuedadaRepository(db).active(CHAT_ID)
    assert quedada is not None
    await vote(handlers, quedada.id, 1, Answer.YES, "Ana")

    update = command(1)
    await handlers.quedada(update, ctx("cerrar"))  # type: ignore[arg-type]
    assert "Quedada cerrada" in update.effective_message.texts[0]

    query = await vote(handlers, quedada.id, 2, Answer.YES, "Bea")
    assert query.answers == [("Esta quedada ya está cerrada.", True)]
    text, markup = query.edits[-1]
    assert "Quedada cerrada" in text and markup is None
    assert await rsvp_rows(db) == []

    # A plan that has started but not been closed by the job yet refuses too.
    await create(handlers, "sábado", "21:00")
    reopened = await QuedadaRepository(db).active(CHAT_ID)
    assert reopened is not None
    at(app, local(SATURDAY, 21, 0))
    await vote(handlers, reopened.id, 2, Answer.YES)
    assert await rsvp_rows(db) == []


async def test_only_the_creator_or_an_admin_can_close(db: Database, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "sábado", "21:00", user_id=1)

    stranger = command(2)
    await handlers.quedada(stranger, ctx("cancelar"))  # type: ignore[arg-type]
    assert "Solo quien montó" in stranger.effective_message.texts[0]
    assert await QuedadaRepository(db).active(CHAT_ID) is not None

    admin = command(ADMIN)
    bot = FakeBot()
    await handlers.quedada(admin, ctx("cancelar", bot=bot))  # type: ignore[arg-type]
    assert "Quedada cancelada" in admin.effective_message.texts[0]
    assert bot.edited and bot.edited[0][1] == 501
    assert await QuedadaRepository(db).active(CHAT_ID) is None

    nothing = command(1)
    await handlers.quedada(nothing, ctx("cerrar"))  # type: ignore[arg-type]
    assert "No hay ninguna quedada" in nothing.effective_message.texts[0]


async def test_cancel_purges_rsvps_and_sends_no_reminder(db: Database, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "sábado", "21:00")
    quedada = await QuedadaRepository(db).active(CHAT_ID)
    assert quedada is not None
    await vote(handlers, quedada.id, 2, Answer.MAYBE)
    await handlers.quedada(command(1), ctx("cancelar"))  # type: ignore[arg-type]
    assert await rsvp_rows(db) == []

    bot = FakeBot()
    at(app, local(SATURDAY, 19))
    await handlers.run_due(SimpleNamespace(bot=bot))
    at(app, local(SATURDAY, 21))
    await handlers.run_due(SimpleNamespace(bot=bot))
    assert bot.sent == []


# -- privacy ------------------------------------------------------------------


async def test_forget_removes_the_members_rsvp(db: Database, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "sábado", "21:00", user_id=1)
    quedada = await QuedadaRepository(db).active(CHAT_ID)
    assert quedada is not None
    await vote(handlers, quedada.id, 1, Answer.YES, "Ana")
    await vote(handlers, quedada.id, 2, Answer.YES, "Bea")

    await app.privacy.forget_user([CHAT_ID], 1)

    assert await rsvp_rows(db) == [(quedada.id, 2, "yes")]
    survived = await QuedadaRepository(db).active(CHAT_ID)
    assert survived is not None and survived.creator_user_id is None
    query = await vote(handlers, quedada.id, 2, Answer.YES, "Bea")
    text, _ = query.edits[-1]
    assert "✅ Voy (1): Bea" in text


async def test_retention_keeps_open_plans_and_prunes_old_closed_ones(
    db: Database, tmp_path: Path
) -> None:
    app = build_app(db, tmp_path)
    handlers = QuedadaHandlers(app)
    await create(handlers, "hoy", "21:00")
    first = await QuedadaRepository(db).active(CHAT_ID)
    assert first is not None
    at(app, local(WEDNESDAY, 22))
    await handlers.run_due(SimpleNamespace(bot=FakeBot()))
    await create(handlers, "sábado", "21:00")
    open_plan = await QuedadaRepository(db).active(CHAT_ID)
    assert open_plan is not None
    await vote(handlers, open_plan.id, 1, Answer.YES)

    await PrivacyRepository(db).retention(
        message_cutoff=WEDNESDAY + timedelta(days=1),
        ledger_cutoff=WEDNESDAY - timedelta(days=90),
        stats_cutoff=None,
    )

    assert await QuedadaRepository(db).get(first.id) is None
    assert await QuedadaRepository(db).active(CHAT_ID) == open_plan
    assert await rsvp_rows(db) == [(open_plan.id, 1, "yes")]


def test_privacy_and_help_mention_quedadas() -> None:
    privacy = privacy_text(30, "zdr_strict")
    assert "/quedada" in privacy
    assert "se borran todas las respuestas" in privacy
    assert "/quedada" in help_text()
