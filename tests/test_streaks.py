"""Rachas: streak math, the 21:00 section, /rachas and the edition wiring."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.domain.streaks import (
    Nudge,
    Streak,
    compute_streak,
    evening_nudges,
    rank_streaks,
)
from statisbot.domain.time import ChatClock
from statisbot.handlers.jobs import JobRunner
from statisbot.handlers.streaks import StreakHandlers
from statisbot.services.editions import EditionContext
from statisbot.services.streaks import StreakSection, StreakService

CHAT_ID = -100
MADRID = ZoneInfo("Europe/Madrid")
TODAY = date(2026, 6, 10)


def run(start: date, length: int) -> list[date]:
    return [start + timedelta(days=offset) for offset in range(length)]


def local(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=MADRID).astimezone(UTC)


# -- pure streak math ---------------------------------------------------------


def test_a_gap_ends_the_run_and_best_remembers_the_longest() -> None:
    days = run(date(2026, 6, 1), 5) + run(date(2026, 6, 8), 3)

    streak = compute_streak(1, days, TODAY)

    assert streak.current == 3
    assert streak.best == 5
    assert streak.last_active == TODAY
    assert streak.active_today


def test_a_streak_is_alive_but_at_risk_until_midnight() -> None:
    # Last message yesterday; at 21:00 today the streak is not broken.
    streak = compute_streak(1, run(TODAY - timedelta(days=4), 4), TODAY)

    assert streak.current == 4
    assert not streak.active_today
    assert streak.at_risk
    assert streak.broken == 0


def test_a_streak_breaks_after_a_full_silent_day_and_is_reported_once() -> None:
    days = run(TODAY - timedelta(days=6), 5)  # last active day: TODAY - 2

    broken_today = compute_streak(1, days, TODAY)
    assert broken_today.current == 0
    assert broken_today.broken == 5
    assert evening_nudges([broken_today]) == (Nudge(1, 5, broken=True),)

    later = compute_streak(1, days, TODAY + timedelta(days=1))
    assert later.broken == 0
    assert evening_nudges([later]) == ()


def test_short_streaks_never_get_a_nudge() -> None:
    one_day = compute_streak(1, [TODAY - timedelta(days=1)], TODAY)
    two_days = compute_streak(2, run(TODAY - timedelta(days=2), 2), TODAY)
    broken_short = compute_streak(3, run(TODAY - timedelta(days=3), 2), TODAY)

    assert not one_day.at_risk
    assert not two_days.at_risk
    assert broken_short.broken == 2
    assert evening_nudges([one_day, two_days, broken_short]) == ()


def test_no_broken_note_when_the_member_already_started_again() -> None:
    days = [*run(TODAY - timedelta(days=6), 5), TODAY]

    streak = compute_streak(1, days, TODAY)

    assert streak.broken == 5
    assert streak.current == 1
    assert evening_nudges([streak]) == ()


def test_future_dates_and_duplicates_are_ignored() -> None:
    days = [TODAY, TODAY, TODAY - timedelta(days=1), TODAY + timedelta(days=1)]

    streak = compute_streak(1, days, TODAY)

    assert streak.current == 2
    assert streak.best == 2


def test_no_activity_is_an_empty_streak() -> None:
    streak = compute_streak(1, [], TODAY)

    assert streak == Streak(1, current=0, best=0, last_active=None, active_today=False)


def test_nudges_are_capped_to_the_longest_streaks_with_stable_ties() -> None:
    yesterday = TODAY - timedelta(days=1)
    streaks = [
        compute_streak(user_id, run(yesterday - timedelta(days=length - 1), length), TODAY)
        for user_id, length in ((5, 3), (4, 9), (3, 6), (2, 6), (1, 4))
    ]

    nudges = evening_nudges(streaks, cap=3)

    assert [(nudge.user_id, nudge.length) for nudge in nudges] == [(4, 9), (2, 6), (3, 6)]
    assert evening_nudges(list(reversed(streaks)), cap=3) == nudges


def test_ranking_is_deterministic_on_ties() -> None:
    a = compute_streak(2, run(TODAY - timedelta(days=2), 3), TODAY)
    b = compute_streak(1, run(TODAY - timedelta(days=2), 3), TODAY)

    assert [s.user_id for s in rank_streaks([a, b])] == [1, 2]


# -- durable data: DST and timezone changes ----------------------------------


def settings(tmp_path: Path, tz: str = "Europe/Madrid") -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID}},
        app={"db_path": tmp_path / "live.db", "tz": tz},
    )


async def seed(app: AppContext, make_message, spoken: list[tuple[int, datetime]]) -> None:
    """Insert messages and register the speakers' names, like ingest does."""
    messages = [
        make_message(message_id=index, user_id=user_id, username=f"user{user_id}", ts_utc=ts)
        for index, (user_id, ts) in enumerate(spoken, start=1)
    ]
    await app.messages.insert_many(messages)
    for user_id in sorted({user_id for user_id, _ in spoken}):
        await app.users.touch(CHAT_ID, user_id, f"user{user_id}", None, spoken[0][1])


def service(app: AppContext) -> StreakService:
    return StreakService(app.activity, app.users, app.prefs)


async def test_the_long_autumn_dst_day_is_one_day(db, make_message, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    # 2026-10-25 is 25 hours long in Madrid. Its first and last minutes are
    # 25 hours apart but the same local date.
    await seed(
        app,
        make_message,
        [
            (1, datetime(2026, 10, 24, 21, 30, tzinfo=UTC)),  # 24th 23:30 CEST
            (1, datetime(2026, 10, 24, 22, 30, tzinfo=UTC)),  # 25th 00:30 CEST
            (1, datetime(2026, 10, 25, 22, 30, tzinfo=UTC)),  # 25th 23:30 CET
            (1, datetime(2026, 10, 25, 23, 30, tzinfo=UTC)),  # 26th 00:30 CET
        ],
    )

    (streak,) = await service(app).for_chat(CHAT_ID, date(2026, 10, 26))

    assert streak.current == 3
    assert streak.best == 3


async def test_the_short_spring_dst_day_does_not_break_a_streak(db, make_message, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    # 2026-03-29 is 23 hours long in Madrid.
    await seed(
        app,
        make_message,
        [
            (1, datetime(2026, 3, 28, 22, 30, tzinfo=UTC)),  # 28th 23:30 CET
            (1, datetime(2026, 3, 29, 21, 30, tzinfo=UTC)),  # 29th 23:30 CEST
            (1, datetime(2026, 3, 29, 22, 30, tzinfo=UTC)),  # 30th 00:30 CEST
        ],
    )

    (streak,) = await service(app).for_chat(CHAT_ID, date(2026, 3, 30))

    assert streak.current == 3
    assert streak.active_today


async def test_a_timezone_change_recomputes_days_without_duplicates(
    db, make_message, tmp_path
) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    # 21:30Z and 22:30Z straddle midnight in Madrid but not in UTC.
    spoken = [
        (1, datetime(2026, 6, day, hour, 30, tzinfo=UTC)) for day in (1, 2, 3) for hour in (21, 22)
    ]
    await seed(app, make_message, spoken)

    madrid = await service(app).for_chat(CHAT_ID, date(2026, 6, 4))
    assert [(s.current, s.best, s.last_active) for s in madrid] == [(4, 4, date(2026, 6, 4))]

    await app.activity.rebuild(ChatClock("UTC"))
    utc = await service(app).for_chat(CHAT_ID, date(2026, 6, 4))
    assert [(s.current, s.best, s.last_active) for s in utc] == [(3, 3, date(2026, 6, 3))]

    await app.activity.rebuild(ChatClock("Europe/Madrid"))
    assert await service(app).for_chat(CHAT_ID, date(2026, 6, 4)) == madrid


async def test_being_replied_to_is_not_speaking(db, make_message, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    yesterday = TODAY - timedelta(days=1)
    await app.messages.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=local(yesterday, 12)),
            make_message(message_id=2, user_id=2, ts_utc=local(TODAY, 12), reply_to=1),
        ]
    )

    by_user = {s.user_id: s for s in await service(app).for_chat(CHAT_ID, TODAY)}

    assert not by_user[1].active_today
    assert by_user[1].last_active == yesterday


# -- the edition section ------------------------------------------------------


def edition_context(day: date = TODAY) -> EditionContext:
    return EditionContext(chat_id=CHAT_ID, day=day, now=local(day, 21), seed="edition")


async def test_section_is_silent_for_an_empty_chat(db, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)

    assert await StreakSection(service(app)).build(edition_context()) is None


async def test_section_handles_a_one_member_chat(db, make_message, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    await seed(app, make_message, [(1, local(day, 12)) for day in run(TODAY - timedelta(5), 5)])

    text = await StreakSection(service(app)).build(edition_context())

    assert text is not None
    assert "user1 5" in text
    assert "⏳ user1, llevas 5 días de racha" in text
    assert "medianoche" in text


async def test_section_caps_nudges_and_reports_a_broken_streak(db, make_message, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    yesterday = TODAY - timedelta(days=1)
    spoken: list[tuple[int, datetime]] = []
    # Four at-risk streaks (3, 4, 5, 6 days) and one that broke last night.
    for user_id, length in ((1, 3), (2, 4), (3, 5), (4, 6)):
        spoken += [
            (user_id, local(day, 12)) for day in run(yesterday - timedelta(length - 1), length)
        ]
    spoken += [(5, local(day, 12)) for day in run(TODAY - timedelta(days=11), 10)]
    # Someone on a one-day streak gets no nudge.
    spoken.append((6, local(yesterday, 18)))
    await seed(app, make_message, spoken)

    section = StreakSection(service(app))
    text = await section.build(edition_context())

    assert text is not None
    lines = text.splitlines()
    # The three longest live streaks lead the block.
    assert lines[0] == "🔥 <b>Rachas:</b> user4 6, user3 5, user2 4"
    # One nudge block, capped to the three longest: 10 (broken), 6 and 5.
    assert lines[1].startswith("⏳ user4 y user3: hoy aún no habéis dicho nada")
    assert lines[2] == (
        "💔 Se acabó la racha de 10 días de user5. Hoy mismo se puede empezar otra."
    )
    assert len(lines) == 3
    assert "user1" not in text and "user6" not in text

    # The next evening the broken streak is not mentioned again.
    later = await section.build(edition_context(TODAY + timedelta(days=1)))
    assert later is not None
    assert "user5" not in later


async def test_section_skips_members_who_turned_progression_off(db, make_message, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    yesterday = TODAY - timedelta(days=1)
    spoken = [
        (user_id, local(day, 12))
        for user_id in (1, 2)
        for day in run(yesterday - timedelta(days=4), 5)
    ]
    await seed(app, make_message, spoken)

    await app.privacy.opt_out_progression(CHAT_ID, 1)
    text = await StreakSection(service(app)).build(edition_context())
    assert text is not None
    assert "user1" not in text
    assert "user2" in text

    # Even before the rollup catches up, the preference alone hides a member.
    await app.prefs.set(CHAT_ID, 2, "progression", "off", app.clock.now())
    assert await StreakSection(service(app)).build(edition_context()) is None


async def test_forgotten_members_disappear(db, make_message, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    await seed(app, make_message, [(1, local(day, 12)) for day in run(TODAY - timedelta(4), 5)])

    await app.users.set_opted_out(CHAT_ID, 1, "user1", None, True)

    assert await service(app).for_chat(CHAT_ID, TODAY) == ()


# -- /rachas ------------------------------------------------------------------


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.texts.append(text)


@dataclass(frozen=True)
class FrozenClock(ChatClock):
    at: datetime = datetime(2026, 1, 1, tzinfo=UTC)

    def now(self) -> datetime:
        return self.at


def fake_update(user_id: int = 1) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=SimpleNamespace(id=user_id),
        effective_message=FakeMessage(),
    )


async def test_rachas_shows_current_best_and_last_day(db, make_message, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    app.clock = FrozenClock("Europe/Madrid", local(TODAY, 21))
    spoken = [(1, local(day, 12)) for day in run(TODAY - timedelta(days=9), 4)]
    spoken += [(1, local(day, 12)) for day in run(TODAY - timedelta(days=2), 3)]
    spoken += [(2, local(day, 12)) for day in run(TODAY - timedelta(days=8), 2)]
    await seed(app, make_message, spoken)

    update = fake_update()
    await StreakHandlers(app).streaks(update, SimpleNamespace(args=[]))

    (text,) = update.effective_message.texts
    assert "🔥 <b>3</b> user1 · récord 4 · último día: hoy" in text
    assert "💤 0 user2 · récord 2 · último día: 03/06/2026" in text
    assert text.index("user1") < text.index("user2")
    assert "progreso desactivado" not in text


async def test_rachas_marks_at_risk_and_tells_an_opted_out_caller(
    db, make_message, tmp_path
) -> None:
    app = AppContext.build(settings(tmp_path), db=db)
    app.clock = FrozenClock("Europe/Madrid", local(TODAY, 21))
    await seed(app, make_message, [(2, local(day, 12)) for day in run(TODAY - timedelta(3), 3)])
    await app.privacy.opt_out_progression(CHAT_ID, 1)

    update = fake_update(user_id=1)
    await StreakHandlers(app).streaks(update, SimpleNamespace(args=[]))

    (text,) = update.effective_message.texts
    assert "🔥 <b>3</b> ⏳ user2" in text
    assert "último día: ayer" in text
    assert "/progreso on" in text


async def test_rachas_in_an_empty_chat(db, tmp_path) -> None:
    app = AppContext.build(settings(tmp_path), db=db)

    update = fake_update()
    await StreakHandlers(app).streaks(update, SimpleNamespace(args=[]))

    assert "Todavía no hay rachas" in update.effective_message.texts[0]


# -- the 21:00 edition task ---------------------------------------------------


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> None:
        self.sent.append((chat_id, text))


async def at_risk_app(db, make_message, tmp_path, now: datetime) -> AppContext:
    app = AppContext.build(settings(tmp_path), db=db)
    app.clock = FrozenClock("Europe/Madrid", now)
    await seed(app, make_message, [(1, local(day, 12)) for day in run(TODAY - timedelta(4), 4)])
    return app


async def test_edition_runs_once_per_chat_per_day(db, make_message, tmp_path) -> None:
    app = await at_risk_app(db, make_message, tmp_path, local(TODAY, 21))
    runner = JobRunner(app)
    bot = FakeBot()
    context = SimpleNamespace(bot=bot)

    await runner.edition(context)  # type: ignore[arg-type]
    await runner.edition(context)  # type: ignore[arg-type]
    await runner.catch_up(context)

    editions = [text for _, text in bot.sent if "Rachas" in text]
    assert len(editions) == 1
    assert "⏳ user1" in editions[0]
    assert await app.jobs.last_run(f"edition:{CHAT_ID}") == TODAY


async def test_edition_catches_up_the_same_evening(db, make_message, tmp_path) -> None:
    app = await at_risk_app(db, make_message, tmp_path, local(TODAY, 23))
    bot = FakeBot()

    await JobRunner(app).catch_up(SimpleNamespace(bot=bot))

    assert any("⏳ user1" in text for _, text in bot.sent)


async def test_edition_is_never_caught_up_in_the_morning(db, make_message, tmp_path) -> None:
    app = await at_risk_app(db, make_message, tmp_path, local(TODAY, 9))
    bot = FakeBot()

    await JobRunner(app).catch_up(SimpleNamespace(bot=bot))

    assert not any("Rachas" in text for _, text in bot.sent)
    assert await app.jobs.last_run(f"edition:{CHAT_ID}") is None
