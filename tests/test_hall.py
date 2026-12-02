"""Hall of fame: pure records, the service over real storage, privacy and /hall."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from telegram.ext import CommandHandler

from statisbot.bot import build_application
from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.domain.activity import Activity, MemberDayActivity
from statisbot.domain.hall import (
    HALL_ORDER,
    HallMetric,
    HallOfFame,
    HallRecord,
    HallRules,
    LocalEvent,
    latest_hour,
    longest_monologue,
    most_replies,
    most_stickers,
    night_rank,
)
from statisbot.domain.models import MessageKind
from statisbot.domain.monologues import DEFAULT_RULES, monologue_runs
from statisbot.domain.prefs import JOKES_PREF, PREF_ON
from statisbot.domain.time import ChatClock
from statisbot.handlers.hall import HallHandlers, build_hall_service
from statisbot.rendering.hall import hall_text
from statisbot.rendering.reports import help_text, privacy_text

CHAT_ID = -100
MADRID = ZoneInfo("Europe/Madrid")
DAY = date(2026, 6, 10)
NOW = datetime(2026, 6, 20, 18, tzinfo=UTC)


def everyone(_user_id: int) -> bool:
    return True


def local(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID).astimezone(UTC)


def event(
    user_id: int,
    at: datetime,
    *,
    message_id: int = 1,
    kind: MessageKind = MessageKind.TEXT,
) -> LocalEvent:
    stamp = at.astimezone(MADRID)
    return LocalEvent(
        user_id=user_id,
        message_id=message_id,
        ts_utc=at,
        local_date=stamp.date(),
        minute_of_day=stamp.hour * 60 + stamp.minute,
        kind=kind,
    )


def day_row(user_id: int, day: date, received: int) -> MemberDayActivity:
    return MemberDayActivity(
        chat_id=CHAT_ID,
        user_id=user_id,
        local_date=day,
        activity=Activity(messages=1, replies_received=received),
    )


# -- pure records ----------------------------------------------------------------


def test_most_replies_is_received_capped_and_first_to_set_it_keeps_it() -> None:
    rules = HallRules(daily_cap=10)
    days = [
        day_row(1, DAY, 500),  # a flood, capped to 10
        day_row(2, DAY - timedelta(days=3), 10),  # set 10 first
        day_row(3, DAY, 7),
    ]

    record = most_replies(days, everyone, rules)

    assert record == HallRecord(HallMetric.MOST_REPLIES, 2, 10, DAY - timedelta(days=3))
    assert most_replies(days, lambda user_id: user_id == 3, rules) == HallRecord(
        HallMetric.MOST_REPLIES, 3, 7, DAY
    )
    assert most_replies([day_row(1, DAY, 0)], everyone) is None


def test_latest_hour_runs_the_night_until_dawn() -> None:
    assert night_rank(5 * 60 + 59) > night_rank(0) > night_rank(23 * 60 + 59)
    assert night_rank(6 * 60) == 0

    events = [
        event(1, local(DAY, 23, 50), message_id=1),
        event(2, local(DAY + timedelta(days=1), 4, 37), message_id=2),
        event(3, local(DAY + timedelta(days=1), 7, 0), message_id=3),
        # Same clock time later on: the first one to get there keeps it.
        event(3, local(DAY + timedelta(days=5), 4, 37), message_id=4),
    ]

    record = latest_hour(events, everyone)

    assert record == HallRecord(
        HallMetric.LATEST_HOUR, 2, 4 * 60 + 37, DAY + timedelta(days=1), message_id=2
    )
    assert latest_hour(events, lambda user_id: user_id != 2) == HallRecord(
        HallMetric.LATEST_HOUR, 3, 4 * 60 + 37, DAY + timedelta(days=5), message_id=4
    )
    assert latest_hour(events, lambda user_id: user_id == 1) == HallRecord(
        HallMetric.LATEST_HOUR, 1, 23 * 60 + 50, DAY, message_id=1
    )


def test_most_stickers_counts_one_day_and_caps_it() -> None:
    rules = HallRules(daily_cap=5)
    events = [
        *(event(1, local(DAY, 12, n), kind=MessageKind.STICKER) for n in range(40)),
        *(
            event(2, local(DAY - timedelta(days=1), 12, n), kind=MessageKind.STICKER)
            for n in range(5)
        ),
        # Stickers on two days never add up.
        *(event(3, local(DAY + timedelta(days=n), 12), kind=MessageKind.STICKER) for n in range(9)),
        *(event(3, local(DAY, 13, n)) for n in range(50)),
    ]

    record = most_stickers(events, everyone, rules)

    assert record == HallRecord(HallMetric.MOST_STICKERS, 2, 5, DAY - timedelta(days=1))


def test_monologue_runs_use_the_detector_definition() -> None:
    start = local(DAY, 12)
    history = [
        (1, start),
        (1, start + timedelta(minutes=10)),
        (1, start + timedelta(minutes=40)),  # within 30 min of the previous one
        (1, start + timedelta(minutes=80)),  # too long a pause: a new run
        (2, start + timedelta(minutes=81)),
        (1, start + timedelta(minutes=82)),
    ]

    runs = list(monologue_runs(history, DEFAULT_RULES))

    assert [(run.user_id, run.count, run.first) for run in runs] == [
        (1, 3, 0),
        (1, 1, 3),
        (2, 1, 4),
        (1, 1, 5),
    ]


def test_longest_monologue_needs_the_threshold_and_an_eligible_holder() -> None:
    start = local(DAY, 12)
    events = [
        *(event(1, start + timedelta(minutes=n), message_id=n) for n in range(8)),
        event(2, start + timedelta(minutes=9), message_id=100),
        *(event(3, start + timedelta(minutes=10 + n), message_id=200 + n) for n in range(6)),
        # Four in a row is chatty, not a monologue.
        *(event(4, start + timedelta(hours=3, minutes=n), message_id=300 + n) for n in range(4)),
    ]

    assert longest_monologue(events, everyone) == HallRecord(
        HallMetric.LONGEST_MONOLOGUE, 1, 8, DAY, message_id=0
    )
    # Member 1 did not opt in: their run still blocks nobody else's, and the
    # record goes to the longest run of someone who did.
    assert longest_monologue(events, lambda user_id: user_id != 1) == HallRecord(
        HallMetric.LONGEST_MONOLOGUE, 3, 6, DAY, message_id=200
    )
    assert longest_monologue(events, lambda user_id: user_id == 4) is None


def test_no_record_is_a_raw_message_count() -> None:
    assert "messages" not in {metric.value for metric in HallMetric}
    # Fifty spread-out messages with a reply in between each: no monologue,
    # no stickers, nothing replied to. Volume alone wins nothing.
    events = []
    for n in range(50):
        events.append(event(1, local(DAY, 9) + timedelta(minutes=10 * n), message_id=2 * n))
        events.append(event(2, local(DAY, 9, 5) + timedelta(minutes=10 * n), message_id=2 * n + 1))

    assert longest_monologue(events, everyone) is None
    assert most_stickers(events, everyone) is None
    assert most_replies([day_row(1, DAY, 0)], everyone) is None


# -- rendering -------------------------------------------------------------------


def test_every_record_is_explained_and_dated() -> None:
    hall = HallOfFame(
        records=(
            HallRecord(HallMetric.LONGEST_MESSAGE, 1, 812, date(2026, 3, 2), message_id=7),
            HallRecord(HallMetric.MOST_REPLIES, 2, 18, date(2026, 3, 3)),
            HallRecord(HallMetric.LATEST_HOUR, 3, 4 * 60 + 37, date(2026, 3, 4), 9),
            HallRecord(HallMetric.MOST_STICKERS, 4, 100, date(2026, 3, 5)),
            HallRecord(HallMetric.LONGEST_MONOLOGUE, 1, 23, date(2026, 3, 6), 11),
        ),
        names={1: "Ana <3", 2: "Bea", 3: "Carlos", 4: "Dani"},
    )

    text = hall_text(hall)

    assert "Ana &lt;3 — 812 caracteres de una sentada, el 02/03/2026" in text
    assert "Bea — 18 respuestas recibidas el 03/03/2026" in text
    assert "Carlos — escribiendo a las 04:37 de madrugada, el 04/03/2026" in text
    assert "Dani — 100 o más stickers en un solo día, el 05/03/2026" in text
    assert "23 mensajes seguidos sin que nadie dijera ni mu, el 06/03/2026" in text
    assert "/bromas on" in text


def test_empty_and_vacant_halls() -> None:
    assert "Todavía no hay récords" in hall_text(HallOfFame(records=(), names={}))

    partial = hall_text(
        HallOfFame(
            records=(HallRecord(HallMetric.MOST_REPLIES, 9, 3, DAY),),
            names={},  # a forgotten member's name is gone
        )
    )
    assert partial.count("vacante") == len(HALL_ORDER) - 1
    assert "alguien — 3 respuestas" in partial


def test_help_and_privacy_mention_the_hall() -> None:
    assert "/hall" in help_text()
    privacy = privacy_text(365, "zdr_strict")
    assert "/hall" in privacy
    assert "nunca el texto" in privacy


# -- service over real storage ---------------------------------------------------


def settings(tmp_path: Path, **app: object) -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": tmp_path / "live.db", **app},
    )


@dataclass(frozen=True)
class FrozenClock(ChatClock):
    at: datetime = NOW

    def now(self) -> datetime:
        return self.at


def build_app(db, tmp_path: Path, **app: object) -> AppContext:
    context = AppContext.build(settings(tmp_path, **app), db=db)
    context.clock = FrozenClock("Europe/Madrid", NOW)
    return context


async def seed(app: AppContext, make_message, rows: list[dict[str, object]]) -> None:
    messages = [
        make_message(message_id=index, username=f"user{row['user_id']}", **row)
        for index, row in enumerate(rows, start=1)
    ]
    await app.messages.insert_many(messages)
    for user_id in sorted({int(str(row["user_id"])) for row in rows}):
        await app.users.touch(CHAT_ID, user_id, f"user{user_id}", None, NOW)


def group_day(day: date) -> list[dict[str, object]]:
    """A day with one holder per record:

    1 writes the longest message, 2 gets replied to, 3 stays up until 04:10,
    4 floods stickers and 5 (with /bromas on) monologues.
    """
    rows: list[dict[str, object]] = [
        {"user_id": 1, "ts_utc": local(day, 10), "text": "x" * 300},
        {"user_id": 2, "ts_utc": local(day, 11), "text": "pregunta"},
    ]
    # Messages 3..5 reply to message 2.
    rows += [
        {
            "user_id": 6,
            "ts_utc": local(day, 11, n + 1),
            "text": "ok",
            "reply_to": 2,
            "reply_to_chat_id": CHAT_ID,
        }
        for n in range(3)
    ]
    rows += [
        {"user_id": 4, "ts_utc": local(day, 12, n), "kind": MessageKind.STICKER, "text": None}
        for n in range(3)
    ]
    rows += [{"user_id": 6, "ts_utc": local(day, 12, 30), "text": "jaja"}]
    rows += [{"user_id": 5, "ts_utc": local(day, 13, n), "text": "y otra cosa"} for n in range(6)]
    rows += [{"user_id": 6, "ts_utc": local(day, 14), "text": "vale"}]
    rows += [{"user_id": 3, "ts_utc": local(day + timedelta(days=1), 4, 10), "text": "zzz"}]
    return rows


def holders(records: tuple[HallRecord, ...]) -> dict[HallMetric, int]:
    return {record.metric: record.user_id for record in records}


async def test_service_finds_every_record_from_storage(db, make_message, tmp_path) -> None:
    app = build_app(db, tmp_path)
    await seed(app, make_message, group_day(DAY))
    await app.prefs.set(CHAT_ID, 5, JOKES_PREF, PREF_ON, NOW)

    records = await build_hall_service(app).records(CHAT_ID)

    assert holders(records) == {
        HallMetric.LONGEST_MESSAGE: 1,
        HallMetric.MOST_REPLIES: 2,
        HallMetric.LATEST_HOUR: 3,
        HallMetric.MOST_STICKERS: 4,
        HallMetric.LONGEST_MONOLOGUE: 5,
    }
    by_metric = {record.metric: record for record in records}
    assert by_metric[HallMetric.LONGEST_MESSAGE].value == 300
    assert by_metric[HallMetric.LONGEST_MESSAGE].local_date == DAY
    assert by_metric[HallMetric.MOST_REPLIES].value == 3
    assert by_metric[HallMetric.LATEST_HOUR].value == 4 * 60 + 10
    assert by_metric[HallMetric.LATEST_HOUR].local_date == DAY + timedelta(days=1)
    assert by_metric[HallMetric.MOST_STICKERS].value == 3
    assert by_metric[HallMetric.LONGEST_MONOLOGUE].value == 6


async def test_the_monologue_record_is_opt_in(db, make_message, tmp_path) -> None:
    app = build_app(db, tmp_path)
    await seed(app, make_message, group_day(DAY))

    records = await build_hall_service(app).records(CHAT_ID)

    assert HallMetric.LONGEST_MONOLOGUE not in holders(records)


async def test_a_forgotten_message_cannot_reappear(db, make_message, tmp_path) -> None:
    app = build_app(db, tmp_path)
    rows = group_day(DAY)
    rows += [
        # Longer, but deleted.
        {"user_id": 7, "ts_utc": local(DAY, 15), "text": "d" * 900, "deleted_at": local(DAY, 16)},
        # Longer, but padded after the fact.
        {"user_id": 7, "ts_utc": local(DAY, 15, 30), "text": "corto"},
        # Longer, and its author will use /forget.
        {"user_id": 8, "ts_utc": local(DAY, 16), "text": "f" * 800},
        # Longer, and its author will leave progression and come back.
        {"user_id": 9, "ts_utc": local(DAY, 17), "text": "p" * 700},
    ]
    await seed(app, make_message, rows)
    padded = len(rows) - 2
    await app.messages.apply_edit(CHAT_ID, padded, "e" * 1000, local(DAY, 15, 40))
    service = build_hall_service(app)

    first = await service.records(CHAT_ID)
    assert holders(first)[HallMetric.LONGEST_MESSAGE] == 8

    await app.privacy.forget_user([CHAT_ID], 8)
    assert holders(await service.records(CHAT_ID))[HallMetric.LONGEST_MESSAGE] == 9

    await app.privacy.opt_out_progression(CHAT_ID, 9)
    assert holders(await service.records(CHAT_ID))[HallMetric.LONGEST_MESSAGE] == 1
    # Back in progression: the old message is still stored, but it has no
    # ledger event any more, so it does not bring the record back.
    await app.privacy.enable_progression(CHAT_ID, 9)
    records = await service.records(CHAT_ID)
    assert holders(records)[HallMetric.LONGEST_MESSAGE] == 1
    assert {record.user_id for record in records}.isdisjoint({7, 8, 9})


async def test_forget_and_progression_off_remove_activity_records(
    db, make_message, tmp_path
) -> None:
    app = build_app(db, tmp_path)
    await seed(app, make_message, group_day(DAY))
    await app.prefs.set(CHAT_ID, 5, JOKES_PREF, PREF_ON, NOW)
    service = build_hall_service(app)

    await app.privacy.forget_user([CHAT_ID], 3)
    await app.privacy.opt_out_progression(CHAT_ID, 4)
    await app.privacy.opt_out_progression(CHAT_ID, 5)

    found = holders(await service.records(CHAT_ID))
    assert 3 not in found.values()
    assert 4 not in found.values()
    assert 5 not in found.values()
    assert HallMetric.MOST_STICKERS not in found
    assert HallMetric.LONGEST_MONOLOGUE not in found
    # The rest of the hall stands.
    assert found[HallMetric.MOST_REPLIES] == 2


async def test_activity_records_survive_text_retention(db, make_message, tmp_path) -> None:
    app = build_app(db, tmp_path, retention_days=0)
    await seed(app, make_message, group_day(DAY))
    await app.prefs.set(CHAT_ID, 5, JOKES_PREF, PREF_ON, NOW)
    service = build_hall_service(app)
    before = await service.records(CHAT_ID)

    await app.privacy.retention()
    assert await app.messages.count(CHAT_ID) == 0

    after = await service.records(CHAT_ID)
    # The text-length record goes with the text; every activity record stays.
    assert after == tuple(record for record in before if record.durable)
    assert {record.metric for record in after} == set(HALL_ORDER) - {HallMetric.LONGEST_MESSAGE}


# -- /hall -----------------------------------------------------------------------


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.texts.append(text)


async def test_hall_command_replies_with_names(db, make_message, tmp_path) -> None:
    app = build_app(db, tmp_path)
    await seed(app, make_message, group_day(DAY))
    update = SimpleNamespace(
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=SimpleNamespace(id=1),
        effective_message=FakeMessage(),
    )

    await HallHandlers(app).hall(update, SimpleNamespace(args=[]))  # type: ignore[arg-type]

    (text,) = update.effective_message.texts
    assert "Salón de la fama" in text
    assert "user1 — 300 caracteres" in text
    assert "user4 — 3 stickers" in text
    assert "xxx" not in text  # the text itself never shows


def test_hall_and_records_commands_are_registered() -> None:
    application = build_application(
        Settings(telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}})
    )
    commands = {
        command
        for group in application.handlers.values()
        for handler in group
        if isinstance(handler, CommandHandler)
        for command in handler.commands
    }
    assert {"hall", "records"} <= commands
