"""Weekly 1v1 duels: pairing, scoring, settlement and the privacy exits."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.domain.activity import Activity
from statisbot.domain.duels import (
    DuelOutcome,
    duel_rules,
    pair_members,
    score_week,
)
from statisbot.domain.scoring import RULES_VERSION
from statisbot.handlers.duels import DuelHandlers
from statisbot.handlers.jobs import JobRunner
from statisbot.rendering.reports import privacy_text
from statisbot.services.scheduler import rng_for

CHAT_ID = -100
OTHER_CHAT = -200
MADRID = ZoneInfo("Europe/Madrid")

# 2026-06-01 is a Monday.
MONDAY = date(2026, 6, 1)
NEXT_MONDAY = MONDAY + timedelta(days=7)
RULES = duel_rules(RULES_VERSION)


def settings(tmp_path: Path) -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID, OTHER_CHAT}},
        app={"db_path": tmp_path / "live.db"},
    )


class FixedClock:
    def __init__(self, day: date) -> None:
        self.day = day

    def now(self) -> datetime:
        return datetime.combine(self.day, time(0, 0, 10), tzinfo=MADRID).astimezone(UTC)

    def today(self) -> date:
        return self.day

    def week_start(self, day: date) -> date:
        return day - timedelta(days=day.weekday())


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> None:
        self.sent.append((chat_id, text))


class FakeMessage:
    def __init__(self) -> None:
        self.texts: list[str] = []

    async def reply_text(self, text: str, **kwargs: object) -> None:
        self.texts.append(text)


def at(day: date, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute, second), tzinfo=MADRID).astimezone(UTC)


async def build(db, tmp_path: Path, day: date) -> tuple[AppContext, JobRunner, FakeBot]:
    app = AppContext.build(settings(tmp_path), db=db)
    app.clock = FixedClock(day)  # type: ignore[assignment]
    for user_id, name in ((1, "Ana"), (2, "Luis"), (3, "Marta"), (4, "Pepe"), (5, "Sara")):
        await app.users.touch(CHAT_ID, user_id, name, None, at(MONDAY, 9))
    return app, JobRunner(app), FakeBot()


async def run_monday(app: AppContext, day: date) -> FakeBot:
    app.clock = FixedClock(day)  # type: ignore[assignment]
    bot = FakeBot()
    await JobRunner(app).duels(SimpleNamespace(bot=bot))
    return bot


def monologue(make_message, user_id: int, day: date, first_id: int, count: int) -> list:
    start = at(day, 8)
    return [
        make_message(
            message_id=first_id + index,
            user_id=user_id,
            ts_utc=start + timedelta(minutes=index),
        )
        for index in range(count)
    ]


def conversation(
    make_message,
    first: int,
    second: int,
    day: date,
    first_id: int,
    turns: int,
) -> list:
    """Alternating replies 30 seconds apart, starting with ``first``."""
    start = at(day, 18)
    messages = []
    for index in range(turns):
        messages.append(
            make_message(
                message_id=first_id + index,
                user_id=first if index % 2 == 0 else second,
                ts_utc=start + timedelta(seconds=30 * index),
                reply_to=None if index == 0 else first_id + index - 1,
            )
        )
    return messages


def say(make_message, user_ids: list[int], day: date, first_id: int) -> list:
    return [
        make_message(message_id=first_id + index, user_id=user_id, ts_utc=at(day, 12, index))
        for index, user_id in enumerate(user_ids)
    ]


# -- pure ---------------------------------------------------------------------


def test_odd_count_produces_exactly_one_bye() -> None:
    pairings = pair_members([5, 3, 1, 4, 2], rng_for("duel", str(CHAT_ID), "2026-06-01"))

    assert sorted(pairing.user_id for pairing in pairings) == [1, 2, 3, 4, 5]
    byes = [pairing for pairing in pairings if pairing.rival_user_id is None]
    assert len(byes) == 1
    by_user = {pairing.user_id: pairing for pairing in pairings}
    for pairing in pairings:
        if pairing.rival_user_id is not None:
            rival = by_user[pairing.rival_user_id]
            assert rival.rival_user_id == pairing.user_id
            assert rival.match_no == pairing.match_no
    # The bye has a match of its own, not a slot in someone else's.
    assert sum(1 for pairing in pairings if pairing.match_no == byes[0].match_no) == 1


def test_pairing_depends_only_on_members_and_seed() -> None:
    first = pair_members([1, 2, 3, 4], rng_for("duel", "-100", "2026-06-01"))
    again = pair_members([4, 3, 2, 1, 1], rng_for("duel", "-100", "2026-06-01"))

    assert first == again
    assert pair_members([1], random.Random(1)) == ()
    assert pair_members([], random.Random(1)) == ()


def test_monologue_does_not_beat_a_balanced_conversation() -> None:
    tuesday = MONDAY + timedelta(days=1)
    monologue_day = score_week(RULES, [(tuesday, Activity(messages=100))])
    balanced = score_week(
        RULES,
        [
            (
                tuesday,
                Activity(
                    messages=10,
                    replies_given=5,
                    replies_received=5,
                    response_count=5,
                    rt_lt_1m=5,
                ),
            )
        ],
    )
    # Even a monologue spread over the whole week stays behind one good day.
    monologue_week = score_week(
        RULES,
        [(MONDAY + timedelta(days=offset), Activity(messages=100)) for offset in range(7)],
    )

    assert monologue_day.total == RULES.active_day_points
    assert balanced.total > monologue_week.total > monologue_day.total


def test_cap_applies_per_day_not_to_the_week() -> None:
    tuesday = MONDAY + timedelta(days=1)
    spree = score_week(RULES, [(tuesday, Activity(messages=30, replies_given=30))])
    spread = score_week(
        RULES,
        [
            (tuesday, Activity(messages=15, replies_given=15)),
            (tuesday + timedelta(days=1), Activity(messages=15, replies_given=15)),
        ],
    )

    assert spree.capped_points == 30 * RULES.reply_given_points + RULES.active_day_points - (
        RULES.daily_cap
    )
    assert spree.total == RULES.daily_cap
    assert spread.capped_points == 0
    assert spread.total > RULES.daily_cap
    assert spread.streak_days == 2


# -- scheduled task -----------------------------------------------------------


async def test_monday_persists_pairings_before_announcing_and_restart_keeps_them(
    db, make_message, tmp_path: Path
) -> None:
    app, _, _ = await build(db, tmp_path, MONDAY)
    prior = MONDAY - timedelta(days=5)
    await app.messages.insert_many(
        [
            *say(make_message, [1, 2, 3, 4, 5], prior, 1),
            # Active three weeks ago: outside the 14-day window.
            *say(make_message, [6], MONDAY - timedelta(days=20), 100),
        ]
    )

    bot = await run_monday(app, MONDAY)

    assert len(bot.sent) == 1
    text = bot.sent[0][1]
    assert "Duelos de esta semana" in text
    assert text.count("descansa") == 1
    week = await app.duels.week(CHAT_ID, MONDAY)
    assert week is not None
    assert sorted(entry.user_id for entry in week.entries) == [1, 2, 3, 4, 5]
    assert sum(entry.is_bye for entry in week.entries) == 1

    # A new process with a different random stream reads the stored week.
    restarted = AppContext.build(settings(tmp_path), db=db)
    restarted.clock = FixedClock(MONDAY)  # type: ignore[assignment]
    assert not await restarted.duels.open_week(
        CHAT_ID, MONDAY, random.Random(12345), now=restarted.clock.now()
    )
    # Even a released claim recomputes against the stored pairings.
    await db.execute("DELETE FROM job_runs")
    again = await run_monday(restarted, MONDAY)
    assert again.sent == bot.sent
    assert await restarted.duels.week(CHAT_ID, MONDAY) == week


async def test_settlement_crowns_conversation_and_is_explainable(
    db, make_message, tmp_path: Path
) -> None:
    app, _, _ = await build(db, tmp_path, MONDAY)
    await app.messages.insert_many(say(make_message, [1, 2], MONDAY - timedelta(days=3), 1))
    await run_monday(app, MONDAY)
    week = await app.duels.week(CHAT_ID, MONDAY)
    assert week is not None
    assert {entry.user_id for entry in week.entries} == {1, 2}

    tuesday = MONDAY + timedelta(days=1)
    await app.messages.insert_many(
        [
            # Ana: a hundred messages nobody answers.
            *monologue(make_message, 1, tuesday, 1_000, 100),
            # Luis: a real back-and-forth with Marta, who is not in a duel.
            *conversation(make_message, 2, 3, tuesday + timedelta(days=1), 2_000, 10),
        ]
    )

    bot = await run_monday(app, NEXT_MONDAY)

    settled = await app.duels.week(CHAT_ID, MONDAY)
    assert settled is not None and settled.settled
    ana, luis = settled.entry_for(1), settled.entry_for(2)
    assert ana is not None and luis is not None
    assert luis.outcome is DuelOutcome.WIN
    assert ana.outcome is DuelOutcome.LOSS
    assert settled.crowned == (2,)

    # Every stored total is the sum of its stored parts, and the parts can be
    # recomputed from the daily rollup with the week's pinned rules.
    rules = duel_rules(settled.rules_version)
    for entry in settled.entries:
        assert entry.score is not None
        stored = await db.fetchone(
            """
            SELECT score FROM duel_entries
            WHERE chat_id = ? AND week_start = ? AND user_id = ?
            """,
            (CHAT_ID, MONDAY.isoformat(), entry.user_id),
        )
        assert stored is not None and stored["score"] == entry.score.total
        rows = await app.activity.for_user(CHAT_ID, entry.user_id, MONDAY, settled.week_end)
        assert score_week(rules, [(row.local_date, row.activity) for row in rows]) == entry.score
    assert luis.score is not None and luis.score.replies_received == 5

    announcement = bot.sent[0][1]
    assert "Resultados de la semana pasada" in announcement
    assert "👑 <b>Luis</b>" in announcement

    # The crown shows in /duelo until the next Monday.
    board = await app.duels.board(CHAT_ID, NEXT_MONDAY + timedelta(days=3))
    assert board.crowned == (2,)


async def test_a_missed_monday_never_crowns_late(db, make_message, tmp_path: Path) -> None:
    app, _, _ = await build(db, tmp_path, MONDAY)
    await app.messages.insert_many(say(make_message, [1, 2], MONDAY - timedelta(days=3), 1))
    await run_monday(app, MONDAY)
    await app.messages.insert_many(
        conversation(make_message, 1, 2, MONDAY + timedelta(days=2), 500, 6)
    )

    # The bot was down on NEXT_MONDAY and comes back on Tuesday.
    tuesday = NEXT_MONDAY + timedelta(days=1)
    app.clock = FixedClock(tuesday)  # type: ignore[assignment]
    bot = FakeBot()
    runner = JobRunner(app)
    await runner.catch_up(SimpleNamespace(bot=bot))
    await runner.duels(SimpleNamespace(bot=bot))
    # Daily and weekly reports may catch up; the duel never does.
    assert not any("Duelos" in text for _, text in bot.sent)
    assert not await app.duels.settle_week(CHAT_ID, MONDAY, today=tuesday, now=app.clock.now())

    # The following Monday draws a new week but leaves the old one uncrowned.
    following = NEXT_MONDAY + timedelta(days=7)
    await run_monday(app, following)
    old = await app.duels.week(CHAT_ID, MONDAY)
    assert old is not None and not old.settled
    assert old.crowned == ()
    assert await db.scalar("SELECT COUNT(*) FROM duel_entries WHERE outcome IS NOT NULL") == 0
    board = await app.duels.board(CHAT_ID, following)
    assert board.crowned == ()


async def test_progreso_off_removes_history_and_future_pairings(
    db, make_message, tmp_path: Path
) -> None:
    app, _, _ = await build(db, tmp_path, MONDAY)
    await app.messages.insert_many(say(make_message, [1, 2], MONDAY - timedelta(days=3), 1))
    await run_monday(app, MONDAY)
    await app.messages.insert_many(
        conversation(make_message, 1, 2, MONDAY + timedelta(days=1), 100, 6)
    )
    await run_monday(app, NEXT_MONDAY)
    assert await db.scalar("SELECT COUNT(*) FROM duel_entries WHERE user_id = 1") == 2

    await app.privacy.opt_out_progression(CHAT_ID, 1)

    assert await db.scalar("SELECT COUNT(*) FROM duel_entries WHERE user_id = 1") == 0
    assert await db.scalar("SELECT COUNT(*) FROM duel_entries WHERE rival_user_id = 1") == 0
    # Luis keeps his own history; the link to Ana is gone.
    assert await db.scalar("SELECT COUNT(*) FROM duel_entries WHERE user_id = 2") == 2

    # Ana keeps talking, but is not paired again.
    await app.messages.insert_many(
        say(make_message, [1, 2, 3], NEXT_MONDAY + timedelta(days=2), 900)
    )
    await run_monday(app, NEXT_MONDAY + timedelta(days=7))

    current = await app.duels.week(CHAT_ID, NEXT_MONDAY)
    assert current is not None and current.settled
    luis = current.entry_for(2)
    assert luis is not None and luis.outcome is DuelOutcome.NO_RIVAL
    upcoming = await app.duels.week(CHAT_ID, NEXT_MONDAY + timedelta(days=7))
    assert upcoming is not None
    assert {entry.user_id for entry in upcoming.entries} == {2, 3}


async def test_forget_removes_duels_in_every_chat(db, make_message, tmp_path: Path) -> None:
    app, _, _ = await build(db, tmp_path, MONDAY)
    await app.messages.insert_many(
        [
            *say(make_message, [1, 2], MONDAY - timedelta(days=3), 1),
            *[
                make_message(
                    chat_id=OTHER_CHAT,
                    message_id=10 + user_id,
                    user_id=user_id,
                    ts_utc=at(MONDAY - timedelta(days=3), 12),
                )
                for user_id in (1, 2)
            ],
        ]
    )
    for chat_id in (CHAT_ID, OTHER_CHAT):
        await app.duels.open_week(chat_id, MONDAY, random.Random(1), now=app.clock.now())
    assert await db.scalar("SELECT COUNT(*) FROM duel_entries WHERE user_id = 1") == 2

    await app.privacy.forget_user([CHAT_ID, OTHER_CHAT], 1)

    assert await db.scalar("SELECT COUNT(*) FROM duel_entries WHERE user_id = 1") == 0
    assert await db.scalar("SELECT COUNT(*) FROM duel_entries WHERE rival_user_id = 1") == 0


# -- /duelo -------------------------------------------------------------------


def update(user_id: int) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=CHAT_ID),
        effective_user=SimpleNamespace(id=user_id),
        effective_message=FakeMessage(),
    )


async def test_duelo_shows_the_pairing_and_the_breakdown(db, make_message, tmp_path: Path) -> None:
    app, _, _ = await build(db, tmp_path, MONDAY)
    await app.messages.insert_many(say(make_message, [1, 2, 3], MONDAY - timedelta(days=3), 1))
    await run_monday(app, MONDAY)
    week = await app.duels.week(CHAT_ID, MONDAY)
    assert week is not None
    player = next(entry for entry in week.entries if not entry.is_bye)
    assert player.rival_user_id is not None
    bye = next(entry for entry in week.entries if entry.is_bye)
    await app.messages.insert_many(
        conversation(
            make_message,
            player.user_id,
            player.rival_user_id,
            MONDAY + timedelta(days=1),
            100,
            4,
        )
    )
    app.clock = FixedClock(MONDAY + timedelta(days=2))  # type: ignore[assignment]
    names = {1: "Ana", 2: "Luis", 3: "Marta"}

    mine = update(player.user_id)
    await DuelHandlers(app).duel(mine, SimpleNamespace(args=[]))
    text = mine.effective_message.texts[0]
    assert "Tu duelo" in text
    assert names[player.rival_user_id] in text
    assert "Respuestas dadas" in text and "Respuestas recibidas" in text
    assert "Mandar más mensajes no suma" in text

    resting = update(bye.user_id)
    await DuelHandlers(app).duel(resting, SimpleNamespace(args=[]))
    assert "descansas" in resting.effective_message.texts[0]

    outsider = update(4)
    await DuelHandlers(app).duel(outsider, SimpleNamespace(args=[]))
    assert "No estás en ningún duelo" in outsider.effective_message.texts[0]

    await app.privacy.opt_out_progression(CHAT_ID, 4)
    off = update(4)
    await DuelHandlers(app).duel(off, SimpleNamespace(args=[]))
    assert "progreso desactivado" in off.effective_message.texts[0]


async def test_duelo_without_a_week_explains_when_pairings_happen(db, tmp_path: Path) -> None:
    app, _, _ = await build(db, tmp_path, MONDAY + timedelta(days=2))

    request = update(1)
    await DuelHandlers(app).duel(request, SimpleNamespace(args=[]))

    assert "no hay duelos" in request.effective_message.texts[0]


async def test_a_quiet_chat_gets_no_announcement(db, tmp_path: Path) -> None:
    app, _, _ = await build(db, tmp_path, MONDAY)

    bot = await run_monday(app, MONDAY)

    assert bot.sent == []
    week = await app.duels.week(CHAT_ID, MONDAY)
    assert week is not None and week.entries == ()


def test_privacy_text_mentions_duels() -> None:
    text = privacy_text(30, "zdr_only")
    assert "duelos" in text
