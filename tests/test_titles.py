"""Weekly titles: award rules, persistence, the jokes gate and rendering."""

from __future__ import annotations

import random
import sqlite3
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.titles import TitleRepository
from statisbot.domain.models import Message, MessageKind
from statisbot.domain.prefs import JOKES_PREF
from statisbot.domain.time import ChatClock
from statisbot.domain.titles import (
    TITLE_RULES,
    TITLE_RULES_VERSION,
    GhostCandidate,
    MemberWeek,
    StoredTitle,
    Title,
    TitleAward,
    award_titles,
    title_rules_for,
)
from statisbot.handlers.titles import TitleHandlers, build_title_service
from statisbot.rendering.format import split_message
from statisbot.rendering.reports import help_text, privacy_text
from statisbot.rendering.titles import title_line, titles_report, titles_section
from statisbot.services.reports import WeeklyReportTask

CHAT_ID = -100
MADRID = ZoneInfo("Europe/Madrid")
RULES = TITLE_RULES[TITLE_RULES_VERSION]

# 2026-06-01 is a Monday; the week runs to Sunday 2026-06-07.
WEEK = date(2026, 6, 1)
NEXT_MONDAY = date(2026, 6, 8)


@dataclass(frozen=True)
class FrozenClock(ChatClock):
    """A ChatClock pinned to one instant, so 'last week' is deterministic."""

    fixed: datetime = datetime(2026, 6, 8, 10, tzinfo=UTC)

    def now(self) -> datetime:
        return self.fixed


def settings(tmp_path: Path, **app: object) -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": tmp_path / "live.db", **app},
    )


def build_app(db, tmp_path: Path, tz: str = "Europe/Madrid", **app: object) -> AppContext:
    context = AppContext.build(settings(tmp_path, tz=tz, **app), db=db)
    context.clock = FrozenClock(tz)
    return context


def local(day: date, hour: int, minute: int = 0, tz: ZoneInfo = MADRID) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=tz).astimezone(UTC)


def message(
    *,
    message_id: int,
    user_id: int,
    username: str,
    ts_utc: datetime,
    reply_to: int | None,
) -> Message:
    local_date, local_hour = ChatClock("Europe/Madrid").local_parts(ts_utc)
    return Message(
        chat_id=CHAT_ID,
        message_id=message_id,
        user_id=user_id,
        username=username,
        handle=None,
        ts_utc=ts_utc,
        local_date=local_date,
        local_hour=local_hour,
        kind=MessageKind.TEXT,
        text="hola",
        reply_to=reply_to,
    )


class Chat:
    """Builds messages with unique ids and remembers names for the users table."""

    def __init__(self) -> None:
        self.messages: list[Message] = []
        self.names: dict[int, str] = {}
        self._next_id = 1

    def say(
        self,
        user_id: int,
        when: datetime,
        *,
        count: int = 1,
        name: str | None = None,
        reply_to: int | None = None,
    ) -> int:
        self.names.setdefault(user_id, name or f"user{user_id}")
        first = self._next_id
        for offset in range(count):
            self.messages.append(
                message(
                    message_id=self._next_id,
                    user_id=user_id,
                    username=self.names[user_id],
                    ts_utc=when + timedelta(seconds=offset),
                    reply_to=reply_to,
                )
            )
            self._next_id += 1
        return first

    async def store(self, app: AppContext) -> None:
        await app.messages.insert_many(self.messages)
        for user_id, name in self.names.items():
            await app.users.touch(CHAT_ID, user_id, name, None, local(WEEK, 12))


# -- pure rules ---------------------------------------------------------------


def test_rules_are_versioned_and_unknown_versions_fail() -> None:
    assert title_rules_for(TITLE_RULES_VERSION) is RULES
    with pytest.raises(ValueError, match="unknown title rules version"):
        title_rules_for(999)


def test_one_title_per_member_even_when_they_lead_everything() -> None:
    dominant = MemberWeek(user_id=1, messages=300, late_night=40, last_hour=40, replies_received=40)
    others = [
        MemberWeek(user_id=2, messages=50, late_night=5),
        MemberWeek(user_id=3, messages=30, last_hour=4),
        MemberWeek(user_id=4, messages=25, replies_received=6),
    ]

    awards = award_titles(RULES, [dominant, *others])

    assert [(award.title, award.user_id) for award in awards] == [
        (Title.BUHO, 1),
        (Title.NOTARIO, 2),
        (Title.RELOJERO, 3),
        (Title.PEGAMENTO, 4),
    ]
    winners = [award.user_id for award in awards]
    assert len(winners) == len(set(winners))


def test_a_member_alone_collects_a_single_title() -> None:
    awards = award_titles(
        RULES,
        [MemberWeek(user_id=1, messages=300, late_night=40, last_hour=40, replies_received=40)],
    )
    assert awards == (TitleAward(Title.BUHO, 1, 40),)


def test_minimum_activity_threshold() -> None:
    below = MemberWeek(
        user_id=1,
        messages=RULES.min_messages - 1,
        late_night=RULES.min_late_night - 1,
        last_hour=RULES.min_last_hour - 1,
        replies_received=RULES.min_replies_received - 1,
    )
    assert award_titles(RULES, [below]) == ()


def test_ties_break_on_messages_then_user_id_regardless_of_order() -> None:
    members = [
        MemberWeek(user_id=9, messages=40, late_night=5),
        MemberWeek(user_id=3, messages=40, late_night=5),
        MemberWeek(user_id=5, messages=41, late_night=5),
    ]
    expected = award_titles(RULES, members)
    assert expected[0] == TitleAward(Title.BUHO, 5, 5)
    assert expected[1] == TitleAward(Title.NOTARIO, 3, 40)

    shuffled = list(members)
    for seed in range(5):
        random.Random(seed).shuffle(shuffled)
        assert award_titles(RULES, shuffled) == expected


def test_ghost_requires_jokes_candidates_recent_activity_and_a_real_drop() -> None:
    members = [MemberWeek(user_id=1, messages=2), MemberWeek(user_id=2, messages=15)]

    # Nobody opted in: there is no ghost, however quiet they were.
    assert award_titles(RULES, members) == ()

    ghosts = [
        GhostCandidate(user_id=1, recent_messages=RULES.ghost_min_recent - 1),  # not recent
        GhostCandidate(user_id=2, recent_messages=80),  # 15/week is not a drop from 20/week
        GhostCandidate(user_id=3, recent_messages=60),  # silent this week
    ]
    assert award_titles(RULES, members, ghosts) == (TitleAward(Title.FANTASMA, 3, 0),)


def test_ghost_is_never_someone_already_titled() -> None:
    members = [MemberWeek(user_id=1, messages=5, late_night=5)]
    ghosts = [GhostCandidate(user_id=1, recent_messages=200)]
    assert award_titles(RULES, members, ghosts) == (TitleAward(Title.BUHO, 1, 5),)


# -- service over the ledger --------------------------------------------------


async def test_titles_from_the_ledger_with_daily_caps(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    chat = Chat()
    # Notario: steady 10 a day beats one 500-message burst capped at 50.
    for offset in range(7):
        chat.say(1, local(WEEK + timedelta(days=offset), 12), count=10)
    chat.say(2, local(WEEK, 13), count=500)
    # Búho: three nights at 02:00.
    for offset in range(3):
        chat.say(3, local(WEEK + timedelta(days=offset), 2), count=2)
    # Relojero: 23:00-23:59 local, counted from the ledger.
    for offset in range(4):
        chat.say(4, local(WEEK + timedelta(days=offset), 23, 30))
    # 22:59 does not count.
    chat.say(5, local(WEEK, 22, 59), count=20)
    # Pegamento: replies received.
    target = chat.say(6, local(WEEK, 9))
    for user_id in (7, 8, 9, 10):
        chat.say(user_id, local(WEEK, 10), reply_to=target)
    await chat.store(app)

    awards = await build_title_service(app).compute(CHAT_ID, WEEK)

    assert {award.title: (award.user_id, award.value) for award in awards} == {
        Title.BUHO: (3, 6),
        Title.NOTARIO: (1, 70),
        Title.RELOJERO: (4, 4),
        Title.PEGAMENTO: (6, 4),
    }


async def test_opted_out_member_never_appears_as_el_fantasma(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    chat = Chat()
    for user_id in (1, 2, 3):
        # Busy in May, silent the week being awarded.
        for offset in range(1, 11):
            chat.say(user_id, local(WEEK - timedelta(days=offset), 12), count=5)
    await chat.store(app)
    now = app.clock.now()
    await app.prefs.set(CHAT_ID, 2, JOKES_PREF, "off", now)
    service = build_title_service(app)

    # Default is opted out; an explicit "off" is opted out too.
    assert await service.compute(CHAT_ID, WEEK) == ()

    await app.prefs.set(CHAT_ID, 3, JOKES_PREF, "on", now)
    assert await service.compute(CHAT_ID, WEEK) == (TitleAward(Title.FANTASMA, 3, 0),)

    await app.prefs.set(CHAT_ID, 3, JOKES_PREF, "off", now)
    assert await service.compute(CHAT_ID, WEEK) == ()


async def test_awards_are_persisted_once_and_stable_across_restarts(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    chat = Chat()
    # A perfect tie on every counter: the lower user id must win, every time.
    for user_id in (8, 4):
        chat.say(user_id, local(WEEK, 12), count=25)
    await chat.store(app)

    first = await build_title_service(app).award_week(CHAT_ID, WEEK)
    assert [(item.title, item.user_id) for item in first] == [(Title.NOTARIO, 4)]
    assert first[0].rules_version == TITLE_RULES_VERSION

    # More activity for the loser after the fact, then a "restart": a fresh
    # service and repository read the stored award instead of recomputing.
    extra = Chat()
    extra._next_id = 1_000
    extra.say(8, local(WEEK, 18), count=30)
    await extra.store(app)
    again = await build_title_service(build_app(db, tmp_path)).award_week(CHAT_ID, WEEK)

    assert again == first


async def test_storage_refuses_a_second_title_for_the_same_member(db) -> None:
    repo = TitleRepository(db)
    with pytest.raises(sqlite3.IntegrityError):
        await repo.save_week(
            CHAT_ID,
            WEEK,
            [TitleAward(Title.BUHO, 1, 5), TitleAward(Title.NOTARIO, 1, 50)],
            rules_version=1,
            now=datetime(2026, 6, 8, tzinfo=UTC),
        )
    assert await repo.for_week(CHAT_ID, WEEK) == ()


async def test_awards_survive_timezone_change_and_text_retention(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path, retention_days=0)
    chat = Chat()
    chat.say(1, local(WEEK, 12), count=25, name="Ana")
    for offset in range(3):
        chat.say(2, local(WEEK + timedelta(days=offset), 23, 10), name="Luis")
    await chat.store(app)

    before = await build_title_service(app).award_week(CHAT_ID, WEEK)
    assert {item.title for item in before} == {Title.NOTARIO, Title.RELOJERO}

    # Message text goes; titles are stats and stay.
    await app.privacy.retention()
    assert await app.messages.count(CHAT_ID) == 0

    # A new timezone moves Luis's 23:10 messages out of the last hour, and the
    # rollup is rebuilt from the ledger. The announced week does not change.
    moved = build_app(db, tmp_path, tz="Atlantic/Canary", retention_days=0)
    await moved._ensure_timezone()
    await moved.activity.ensure_ready(moved.clock)
    recomputed = await build_title_service(moved).compute(CHAT_ID, WEEK)
    assert Title.RELOJERO not in {award.title for award in recomputed}

    after = await build_title_service(moved).award_week(CHAT_ID, WEEK)
    assert after == before


async def test_forget_and_progression_opt_out_remove_awards(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    repo = TitleRepository(db)
    now = datetime(2026, 6, 8, tzinfo=UTC)
    await repo.save_week(
        CHAT_ID,
        WEEK,
        [TitleAward(Title.BUHO, 1, 5), TitleAward(Title.NOTARIO, 2, 50)],
        rules_version=1,
        now=now,
    )

    await app.privacy.opt_out_progression(CHAT_ID, 1)
    assert [item.user_id for item in await repo.for_week(CHAT_ID, WEEK)] == [2]

    await app.privacy.forget_user([CHAT_ID], 2)
    assert await repo.for_week(CHAT_ID, WEEK) == ()


async def test_hour_counts_follow_the_clock(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    chat = Chat()
    chat.say(1, local(WEEK, 23, 30))
    await chat.store(app)

    madrid = await app.activity.hour_counts(
        CHAT_ID, WEEK, WEEK, ChatClock("Europe/Madrid"), frozenset({23})
    )
    canary = await app.activity.hour_counts(
        CHAT_ID, WEEK, WEEK, ChatClock("Atlantic/Canary"), frozenset({22})
    )
    assert madrid == {(1, WEEK): 1}
    assert canary == {(1, WEEK): 1}


# -- rendering ----------------------------------------------------------------


def stored(title: Title, name: str, value: int = 3, user_id: int = 1) -> StoredTitle:
    return StoredTitle(
        week_start=WEEK,
        title=title,
        user_id=user_id,
        value=value,
        rules_version=1,
        name=name,
    )


def test_weird_names_are_escaped_and_kept_on_one_line() -> None:
    line = title_line(stored(Title.BUHO, "<b>Pepe</b> & co\n</code><i>"))

    assert "<b>Pepe</b>" not in line
    assert "&lt;b&gt;Pepe&lt;/b&gt; &amp; co &lt;/code&gt;&lt;i&gt;" in line
    assert "\n" not in line
    # Forgotten members render as a neutral placeholder, not an empty slot.
    assert "alguien" in title_line(stored(Title.NOTARIO, "   "))


def test_privacy_and_help_mention_titles() -> None:
    assert "apodos semanales" in privacy_text(30, "zdr_strict")
    assert "/apodos" in help_text()
    assert "/bromas" in help_text()


def test_titles_report_and_section() -> None:
    titles = [
        stored(Title.BUHO, "Ana", 1),
        stored(Title.FANTASMA, "Luis", 0, user_id=2),
    ]
    report = titles_report(titles)
    assert "01/06/2026 – 07/06/2026" in report  # noqa: RUF001 - en dash is intentional
    assert "El Búho</b>: Ana — 1 mensaje de madrugada" in report
    assert "El Fantasma</b>: Luis — ni un mensaje" in report
    assert titles_section([]) is None
    assert "Todavía no hay apodos" in titles_report([])


async def test_weekly_report_announces_titles_with_escaped_names(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    chat = Chat()
    weird = "<script>alert(1)</script> & 😈" * 3
    chat.say(1, local(WEEK, 12), count=25, name=weird)
    await chat.store(app)

    task = WeeklyReportTask(app.messages, build_title_service(app))
    await task.compute(CHAT_ID, WEEK, random.Random(0))
    report = await task.render(CHAT_ID, WEEK)

    assert "Apodos de la semana" in report
    assert "<script>" not in report
    assert "&lt;script&gt;" in report
    assert report.rstrip().endswith("¡Que el ritmo no pare!")
    assert len(split_message(report)) == 1


async def test_weekly_report_survives_a_broken_title_service(db, tmp_path: Path) -> None:
    class Broken:
        async def award_week(self, chat_id: int, week_start: date) -> None:
            raise RuntimeError("boom")

        async def for_week(self, chat_id: int, week_start: date) -> None:
            raise RuntimeError("boom")

    app = build_app(db, tmp_path)
    task = WeeklyReportTask(app.messages, Broken())
    await task.compute(CHAT_ID, WEEK, random.Random(0))
    assert "Resumen del chat semanal" in await task.render(CHAT_ID, WEEK)


# -- handlers -----------------------------------------------------------------


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.texts.append(text)


def update(user_id: int = 1) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=SimpleNamespace(id=user_id),
        effective_message=FakeMessage(),
    )


async def test_apodos_awards_last_week_on_demand(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = TitleHandlers(app)

    empty = update()
    await handlers.titles(empty, SimpleNamespace(args=[]))
    assert "Todavía no hay apodos" in empty.effective_message.texts[0]

    chat = Chat()
    chat.say(1, local(WEEK, 12), count=25, name="Ana & Co")
    await chat.store(app)

    shown = update()
    await handlers.titles(shown, SimpleNamespace(args=[]))
    text = shown.effective_message.texts[0]
    assert "El Notario</b>: Ana &amp; Co — 25 mensajes" in text
    assert await TitleRepository(db).latest_week(CHAT_ID) == WEEK


async def test_bromas_toggles_the_shared_opt_in(db, tmp_path: Path) -> None:
    app = build_app(db, tmp_path)
    handlers = TitleHandlers(app)

    state = update()
    await handlers.jokes(state, SimpleNamespace(args=[]))
    assert "desactivadas" in state.effective_message.texts[0]

    await handlers.jokes(update(), SimpleNamespace(args=["on"]))
    assert await app.prefs.get(CHAT_ID, 1, JOKES_PREF) == "on"
    enabled = update()
    await handlers.jokes(enabled, SimpleNamespace(args=[]))
    assert "activadas" in enabled.effective_message.texts[0]

    await handlers.jokes(update(), SimpleNamespace(args=["off"]))
    assert await app.prefs.get(CHAT_ID, 1, JOKES_PREF) == "off"

    await app.users.set_opted_out(CHAT_ID, 1, "pablo", None, True)
    forgotten = update()
    await handlers.jokes(forgotten, SimpleNamespace(args=["on"]))
    assert "/forget" in forgotten.effective_message.texts[0]
    assert await app.prefs.get(CHAT_ID, 1, JOKES_PREF) == "off"


def test_next_monday_is_the_reference_week() -> None:
    clock = FrozenClock("Europe/Madrid")
    assert clock.today() == NEXT_MONDAY
    assert clock.week_start(clock.today()) - timedelta(days=7) == WEEK
