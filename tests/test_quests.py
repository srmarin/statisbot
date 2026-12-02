"""Weekly quests: the draw, progress from the ledger, idempotent completion and opt-outs."""

from __future__ import annotations

import random
import sqlite3
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiosqlite
import pytest

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.migrations import migrate, table_columns
from statisbot.db.quests import QuestRepository
from statisbot.domain.models import MessageKind
from statisbot.domain.ownership import TABLES_BY_NAME, Retention
from statisbot.domain.quests import (
    MONOLOGUE_GAP,
    MONOLOGUE_RUN,
    QUEST_REWARD,
    QUEST_RULES_VERSION,
    QUESTS_PER_WEEK,
    QuestEvent,
    QuestKind,
    draw_quests,
    evaluate,
)
from statisbot.domain.time import ChatClock
from statisbot.handlers.jobs import JobRunner
from statisbot.handlers.quests import QuestHandlers, build_quest_service
from statisbot.rendering.reports import help_text, privacy_text
from statisbot.services.editions import EditionContext
from statisbot.services.quests import QuestSection
from statisbot.services.scheduler import rng_for

CHAT_ID = -100
OTHER_CHAT = -200
CLOCK = ChatClock("Europe/Madrid")

# 2026-06-01 is a Monday.
MONDAY = date(2026, 6, 1)
TUESDAY = MONDAY + timedelta(days=1)
NEXT_MONDAY = MONDAY + timedelta(days=7)


def settings(tmp_path: Path) -> Settings:
    return Settings(
        telegram={"bot_token": "123:abc", "allowed_chat_ids": {CHAT_ID, OTHER_CHAT}},
        app={"db_path": tmp_path / "live.db"},
    )


class FixedClock:
    """The real Madrid clock, frozen at noon of ``day``."""

    def __init__(self, day: date, hour: int = 12) -> None:
        self.day = day
        self.hour = hour

    def now(self) -> datetime:
        return datetime.combine(self.day, time(self.hour), tzinfo=CLOCK.tz).astimezone(UTC)

    def today(self) -> date:
        return self.day

    def __getattr__(self, name: str) -> Any:
        return getattr(CLOCK, name)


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
    return datetime.combine(day, time(hour, minute, second), tzinfo=CLOCK.tz).astimezone(UTC)


def event(
    user_id: int,
    when: datetime,
    *,
    kind: MessageKind = MessageKind.TEXT,
    reply_to_user_id: int | None = None,
) -> QuestEvent:
    local_date, local_hour = CLOCK.local_parts(when)
    return QuestEvent(
        user_id=user_id,
        ts_utc=when,
        local_date=local_date,
        local_hour=local_hour,
        kind=kind,
        reply_to_user_id=reply_to_user_id,
    )


async def build(db, tmp_path: Path, day: date) -> AppContext:
    app = AppContext.build(settings(tmp_path), db=db)
    app.clock = FixedClock(day)  # type: ignore[assignment]
    for user_id, name in ((1, "Ana"), (2, "Luis"), (3, "Marta"), (4, "Pepe")):
        await app.users.touch(CHAT_ID, user_id, name, None, at(MONDAY - timedelta(days=7), 9))
    return app


async def run_monday(app: AppContext, day: date) -> FakeBot:
    app.clock = FixedClock(day, hour=0)  # type: ignore[assignment]
    bot = FakeBot()
    await JobRunner(app).quests(SimpleNamespace(bot=bot))
    return bot


async def give(app: AppContext, user_id: int, quests: list[QuestKind], week: date = MONDAY) -> None:
    """Assign specific quests, bypassing the random draw."""
    assert await QuestRepository(app.db).assign(
        CHAT_ID,
        week,
        user_id,
        quests,
        rules_version=QUEST_RULES_VERSION,
        now=app.clock.now(),
    )


def say(make_message, user_ids: list[int], day: date, first_id: int) -> list:
    return [
        make_message(message_id=first_id + index, user_id=user_id, ts_utc=at(day, 12, index))
        for index, user_id in enumerate(user_ids)
    ]


def update(user_id: int, chat_id: int = CHAT_ID) -> SimpleNamespace:
    return SimpleNamespace(
        effective_chat=SimpleNamespace(id=chat_id),
        effective_user=SimpleNamespace(id=user_id),
        effective_message=FakeMessage(),
    )


async def misiones(app: AppContext, user_id: int) -> str:
    request = update(user_id)
    await QuestHandlers(app).quests(request, SimpleNamespace(args=[]))
    texts = request.effective_message.texts
    assert len(texts) == 1
    return str(texts[0])


# -- pure ---------------------------------------------------------------------


def test_the_draw_is_three_different_quests_and_depends_only_on_the_seed() -> None:
    first = draw_quests(rng_for("quests", "-100", "2026-06-01", "1"))
    again = draw_quests(rng_for("quests", "-100", "2026-06-01", "1"))

    assert first == again
    assert len(first) == len(set(first)) == QUESTS_PER_WEEK
    draws = {draw_quests(random.Random(seed)) for seed in range(50)}
    assert len(draws) > 1


def test_replies_count_distinct_people_never_volume_or_self() -> None:
    base = at(TUESDAY, 18)
    spam = [event(1, base + timedelta(seconds=index), reply_to_user_id=2) for index in range(40)]
    self_replies = [
        event(1, base + timedelta(minutes=5, seconds=i), reply_to_user_id=1) for i in range(5)
    ]
    events = [*spam, *self_replies]

    progress = evaluate(QuestKind.THREE_PEOPLE, 3, 1, events, week_closed=False)
    assert (progress.current, progress.done) == (1, False)

    events.append(event(1, base + timedelta(hours=1), reply_to_user_id=3))
    events.append(event(1, base + timedelta(hours=2), reply_to_user_id=4))
    progress = evaluate(QuestKind.THREE_PEOPLE, 3, 1, events, week_closed=False)
    assert (progress.current, progress.done) == (3, True)

    # Being replied to counts people, too, and replying to yourself is nobody.
    received = [
        event(2, base, reply_to_user_id=1),
        event(2, base + timedelta(seconds=1), reply_to_user_id=1),
        event(1, base + timedelta(seconds=2), reply_to_user_id=1),
    ]
    progress = evaluate(QuestKind.GET_REPLIES, 2, 1, received, week_closed=False)
    assert (progress.current, progress.done) == (1, False)


def test_spam_never_pushes_progress_past_the_target() -> None:
    stickers = [event(1, at(TUESDAY, 10, minute), kind=MessageKind.STICKER) for minute in range(30)]
    progress = evaluate(QuestKind.STICKER, 1, 1, stickers, week_closed=False)
    assert (progress.current, progress.target, progress.done) == (1, 1, True)

    one_day = [event(1, at(TUESDAY, 10, minute)) for minute in range(50)]
    progress = evaluate(QuestKind.FOUR_DAYS, 4, 1, one_day, week_closed=False)
    assert (progress.current, progress.done) == (1, False)

    photos = [event(1, at(TUESDAY, 9), kind=MessageKind.VIDEO)]
    assert evaluate(QuestKind.PHOTO, 1, 1, photos, week_closed=False).done


def test_early_bird_means_morning_not_late_night() -> None:
    night = [event(1, at(TUESDAY, 3)), event(1, at(TUESDAY, 9))]
    assert not evaluate(QuestKind.EARLY_BIRD, 1, 1, night, week_closed=False).done

    morning = [event(1, at(TUESDAY, 8, 59))]
    assert evaluate(QuestKind.EARLY_BIRD, 1, 1, morning, week_closed=False).done


def test_no_monologue_is_judged_at_week_end_and_fails_on_a_run() -> None:
    days = [event(1, at(MONDAY + timedelta(days=offset), 12)) for offset in range(3)]
    live = evaluate(QuestKind.NO_MONOLOGUE, 3, 1, days, week_closed=False)
    assert (live.current, live.done, live.failed) == (3, False, False)
    assert evaluate(QuestKind.NO_MONOLOGUE, 3, 1, days, week_closed=True).done

    start = at(TUESDAY, 20)
    run = [event(1, start + timedelta(minutes=index)) for index in range(MONOLOGUE_RUN)]
    failed = evaluate(QuestKind.NO_MONOLOGUE, 3, 1, [*days, *run], week_closed=True)
    assert failed.failed and not failed.done

    # Somebody else speaking, or a long pause, breaks the run.
    interrupted = [*run[:4], event(2, start + timedelta(minutes=3, seconds=30)), *run[4:]]
    assert evaluate(QuestKind.NO_MONOLOGUE, 3, 1, [*days, *interrupted], week_closed=True).done
    paused = [
        event(1, start + index * (MONOLOGUE_GAP + timedelta(minutes=1)))
        for index in range(MONOLOGUE_RUN)
    ]
    assert evaluate(QuestKind.NO_MONOLOGUE, 3, 1, [*days, *paused], week_closed=True).done

    # Too few active days fails once the week is over.
    short = evaluate(QuestKind.NO_MONOLOGUE, 3, 1, days[:2], week_closed=True)
    assert short.failed and not short.done


def test_quests_cannot_see_message_text() -> None:
    assert "text" not in QuestEvent.__dataclass_fields__


# -- schema -------------------------------------------------------------------


async def test_v10_adds_quest_assignments_and_replays(tmp_path: Path) -> None:
    async with aiosqlite.connect(tmp_path / "m.db") as connection:
        assert await migrate(connection, target=10) == 10
        assert await table_columns(connection, "quest_assignments") == {
            "chat_id",
            "week_start",
            "user_id",
            "slot",
            "quest",
            "rules_version",
            "target",
            "reward",
            "assigned_at",
            "completed_at",
            "credited_at",
        }
        await connection.execute("PRAGMA user_version = 9")
        await connection.commit()
        assert await migrate(connection, target=10) == 10

    policy = TABLES_BY_NAME["quest_assignments"]
    assert policy.retention is Retention.STATS
    assert policy.owner_columns == ("user_id",)


# -- scheduled task -----------------------------------------------------------


async def test_monday_stores_three_quests_per_active_member_and_restart_keeps_them(
    db, make_message, tmp_path: Path
) -> None:
    app = await build(db, tmp_path, MONDAY)
    await app.messages.insert_many(
        [
            *say(make_message, [1, 2, 3], MONDAY - timedelta(days=4), 1),
            # Pepe was last seen three weeks ago: outside the window.
            *say(make_message, [4], MONDAY - timedelta(days=20), 100),
        ]
    )

    bot = await run_monday(app, MONDAY)

    # Quests never ping on their own; the Monday edition mentions them.
    assert bot.sent == []
    service = build_quest_service(app)
    week = await service.week(CHAT_ID, MONDAY)
    assert sorted({item.user_id for item in week}) == [1, 2, 3]
    for user_id in (1, 2, 3):
        mine = [item for item in week if item.user_id == user_id]
        assert len({item.quest for item in mine}) == QUESTS_PER_WEEK
        assert all(item.reward == QUEST_REWARD for item in mine)

    # A replayed job and a direct redraw both leave the stored week alone.
    await db.execute("DELETE FROM job_runs")
    await run_monday(app, MONDAY)
    assert not await service.assign_member(CHAT_ID, MONDAY, 1, now=app.clock.now())
    assert await service.week(CHAT_ID, MONDAY) == week


async def test_a_restart_mid_week_still_hands_out_the_quests(
    db, make_message, tmp_path: Path
) -> None:
    app = await build(db, tmp_path, MONDAY)
    await app.messages.insert_many(say(make_message, [1, 2], MONDAY - timedelta(days=2), 1))

    # Down all Monday; back on Wednesday.
    app.clock = FixedClock(MONDAY + timedelta(days=2))  # type: ignore[assignment]
    bot = FakeBot()
    await JobRunner(app).catch_up(SimpleNamespace(bot=bot))

    week = await build_quest_service(app).week(CHAT_ID, MONDAY)
    assert {item.user_id for item in week} == {1, 2}
    assert not any("Misiones" in text for _, text in bot.sent)


# -- idempotent completion ----------------------------------------------------


async def test_the_same_quest_cannot_be_rewarded_twice_in_a_week(
    db, make_message, tmp_path: Path
) -> None:
    app = await build(db, tmp_path, TUESDAY)
    await give(app, 1, [QuestKind.STICKER, QuestKind.FOUR_DAYS, QuestKind.PHOTO])
    await app.messages.insert_many(
        [
            make_message(
                message_id=10 + index,
                user_id=1,
                ts_utc=at(TUESDAY, 10, index),
                kind=MessageKind.STICKER,
                text=None,
            )
            for index in range(5)
        ]
    )

    await misiones(app, 1)
    first = await db.fetchone(
        "SELECT completed_at FROM quest_assignments WHERE user_id = 1 AND quest = 'sticker'"
    )
    assert first is not None and first["completed_at"] is not None

    # Later views, a second sticker spree and the week closing (twice) change nothing.
    app.clock = FixedClock(TUESDAY, hour=20)  # type: ignore[assignment]
    await misiones(app, 1)
    await run_monday(app, NEXT_MONDAY)
    await db.execute("DELETE FROM job_runs")
    await run_monday(app, NEXT_MONDAY)
    service = build_quest_service(app)
    assert await service.close_week(CHAT_ID, MONDAY, now=app.clock.now()) == 0
    repo = QuestRepository(db)
    assert not await repo.complete(CHAT_ID, MONDAY, 1, QuestKind.STICKER, app.clock.now())

    again = await db.fetchone(
        "SELECT completed_at FROM quest_assignments WHERE user_id = 1 AND quest = 'sticker'"
    )
    assert again is not None and again["completed_at"] == first["completed_at"]
    assert (
        await db.scalar(
            "SELECT COUNT(*) FROM quest_assignments WHERE user_id = 1 AND week_start = ?",
            (MONDAY.isoformat(),),
        )
        == 3
    )

    # The schema refuses a second copy of the same quest in the same week.
    with pytest.raises(sqlite3.IntegrityError):
        await db.execute(
            """
            INSERT INTO quest_assignments (
                chat_id, week_start, user_id, slot, quest, rules_version,
                target, reward, assigned_at
            ) VALUES (?, ?, 1, 9, 'sticker', 1, 1, 5, '2026-06-02T10:00:00.000Z')
            """,
            (CHAT_ID, MONDAY.isoformat()),
        )

    # The reward hook for coins: one uncredited reward, credited exactly once.
    owed = await repo.uncredited_rewards(CHAT_ID)
    assert [(item.user_id, item.quest, item.reward) for item in owed] == [
        (1, QuestKind.STICKER, QUEST_REWARD)
    ]
    async with db.transaction() as connection:
        assert await repo.mark_credited(connection, owed[0], app.clock.now())
        assert not await repo.mark_credited(connection, owed[0], app.clock.now())
    assert await repo.uncredited_rewards(CHAT_ID) == ()


async def test_week_close_records_what_nobody_looked_at(db, make_message, tmp_path: Path) -> None:
    app = await build(db, tmp_path, MONDAY)
    await give(app, 2, [QuestKind.NO_MONOLOGUE, QuestKind.FOUR_DAYS, QuestKind.EARLY_BIRD])
    await app.messages.insert_many(
        [
            make_message(
                message_id=100 + offset,
                user_id=2,
                ts_utc=at(MONDAY + timedelta(days=offset), 7, 30),
            )
            for offset in range(4)
        ]
    )

    await run_monday(app, NEXT_MONDAY)

    done = {
        item.quest
        for item in await build_quest_service(app).week(CHAT_ID, MONDAY)
        if item.completed
    }
    assert done == {QuestKind.NO_MONOLOGUE, QuestKind.FOUR_DAYS, QuestKind.EARLY_BIRD}


# -- no text ------------------------------------------------------------------


async def test_progress_survives_the_text_being_gone(db, make_message, tmp_path: Path) -> None:
    app = await build(db, tmp_path, MONDAY)
    await give(app, 1, [QuestKind.THREE_PEOPLE, QuestKind.GET_REPLIES, QuestKind.STICKER])
    await app.messages.insert_many(
        [
            *say(make_message, [2, 3, 4], TUESDAY, 1),
            # Ana replies to each of them, and to herself once.
            *[
                make_message(
                    message_id=10 + index,
                    user_id=1,
                    ts_utc=at(TUESDAY, 13, index),
                    reply_to=1 + index,
                )
                for index in range(3)
            ],
            make_message(message_id=20, user_id=1, ts_utc=at(TUESDAY, 14), reply_to=10),
        ]
    )
    # Message retention ran: no text, no message rows. Only the ledger is left.
    await db.execute("DELETE FROM message_edits")
    await db.execute("DELETE FROM messages")

    await run_monday(app, NEXT_MONDAY)

    done = {
        item.quest
        for item in await build_quest_service(app).week(CHAT_ID, MONDAY)
        if item.completed
    }
    assert done == {QuestKind.THREE_PEOPLE}


async def test_self_replies_never_complete_a_reply_quest(db, make_message, tmp_path: Path) -> None:
    app = await build(db, tmp_path, TUESDAY)
    await give(app, 1, [QuestKind.THREE_PEOPLE, QuestKind.GET_REPLIES, QuestKind.PHOTO])
    await app.messages.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(TUESDAY, 9)),
            *[
                make_message(
                    message_id=2 + index,
                    user_id=1,
                    ts_utc=at(TUESDAY, 9, 1 + index),
                    reply_to=1 + index,
                )
                for index in range(6)
            ],
        ]
    )

    board = await build_quest_service(app).board(CHAT_ID, 1, TUESDAY)

    assert [line.progress.current for line in board.lines[:2]] == [0, 0]
    assert board.completed == 0


# -- /misiones ----------------------------------------------------------------


async def test_misiones_shows_everything_on_one_screen(db, make_message, tmp_path: Path) -> None:
    app = await build(db, tmp_path, TUESDAY)
    await give(app, 1, [QuestKind.STICKER, QuestKind.THREE_PEOPLE, QuestKind.NO_MONOLOGUE])
    await app.messages.insert_many(
        [
            *say(make_message, [2], TUESDAY, 1),
            make_message(message_id=5, user_id=1, ts_utc=at(TUESDAY, 13), reply_to=1),
            make_message(
                message_id=6,
                user_id=1,
                ts_utc=at(TUESDAY, 14),
                kind=MessageKind.STICKER,
                text=None,
            ),
        ]
    )

    text = await misiones(app, 1)

    assert "Tus misiones de la semana" in text
    assert "01/06/2026" in text and "07/06/2026" in text
    for title in ("Pegatina", "Tres personas", "Sin monólogos"):
        assert title in text
    assert "✅" in text and "¡Completada!" in text
    assert "1/3" in text  # one of three people
    assert "Llevas <b>1 de 3</b>" in text
    assert f"Recompensa apuntada: {QUEST_REWARD}" in text
    assert "Aún no hay monedas" in text
    assert "nunca el texto" in text
    assert "una sola vez" in text


async def test_a_quiet_member_gets_quests_when_they_ask(db, tmp_path: Path) -> None:
    app = await build(db, tmp_path, TUESDAY)

    text = await misiones(app, 4)

    assert text.count("⏳") == QUESTS_PER_WEEK
    assert "Recompensa apuntada" not in text
    assert len(await build_quest_service(app).week(CHAT_ID, MONDAY)) == QUESTS_PER_WEEK


# -- opt-outs -----------------------------------------------------------------


async def test_opting_out_of_progression_means_no_quests(db, make_message, tmp_path: Path) -> None:
    app = await build(db, tmp_path, MONDAY)
    await app.messages.insert_many(say(make_message, [1, 2], MONDAY - timedelta(days=3), 1))
    await run_monday(app, MONDAY)
    assert await db.scalar("SELECT COUNT(*) FROM quest_assignments WHERE user_id = 1") == 3

    await app.privacy.opt_out_progression(CHAT_ID, 1)

    assert await db.scalar("SELECT COUNT(*) FROM quest_assignments WHERE user_id = 1") == 0
    assert await db.scalar("SELECT COUNT(*) FROM quest_assignments WHERE user_id = 2") == 3

    # Ana keeps talking, but next Monday she gets nothing and cannot ask for any.
    await app.messages.insert_many(say(make_message, [1, 2], TUESDAY, 50))
    await run_monday(app, NEXT_MONDAY)
    upcoming = await build_quest_service(app).week(CHAT_ID, NEXT_MONDAY)
    assert {item.user_id for item in upcoming} == {2}

    app.clock = FixedClock(NEXT_MONDAY + timedelta(days=1))  # type: ignore[assignment]
    assert "progreso desactivado" in await misiones(app, 1)
    board = await build_quest_service(app).board(CHAT_ID, 1, app.clock.today())
    assert board.lines == ()
    assert await db.scalar("SELECT COUNT(*) FROM quest_assignments WHERE user_id = 1") == 0


async def test_forget_removes_quests_in_every_chat(db, make_message, tmp_path: Path) -> None:
    app = await build(db, tmp_path, MONDAY)
    await app.users.touch(OTHER_CHAT, 1, "Ana", None, at(MONDAY, 9))
    service = build_quest_service(app)
    for chat_id in (CHAT_ID, OTHER_CHAT):
        assert await service.assign_member(chat_id, MONDAY, 1, now=app.clock.now())
    assert await db.scalar("SELECT COUNT(*) FROM quest_assignments WHERE user_id = 1") == 6

    await app.privacy.forget_user([CHAT_ID, OTHER_CHAT], 1)

    assert await db.scalar("SELECT COUNT(*) FROM quest_assignments WHERE user_id = 1") == 0
    assert not await service.assign_member(CHAT_ID, MONDAY, 1, now=app.clock.now())
    assert "/forget" in await misiones(app, 1)


# -- edition and texts --------------------------------------------------------


async def test_monday_edition_announces_quests_and_last_week(
    db, make_message, tmp_path: Path
) -> None:
    app = await build(db, tmp_path, MONDAY)
    await give(app, 1, [QuestKind.STICKER, QuestKind.PHOTO, QuestKind.EARLY_BIRD])
    await give(app, 2, [QuestKind.STICKER, QuestKind.PHOTO, QuestKind.EARLY_BIRD])
    await app.messages.insert_many(
        [
            make_message(message_id=1, user_id=1, ts_utc=at(TUESDAY, 7), kind=MessageKind.STICKER),
            make_message(message_id=2, user_id=1, ts_utc=at(TUESDAY, 8), kind=MessageKind.PHOTO),
            make_message(message_id=3, user_id=2, ts_utc=at(TUESDAY, 12), kind=MessageKind.STICKER),
        ]
    )
    await run_monday(app, NEXT_MONDAY)

    section = QuestSection(build_quest_service(app))
    context = EditionContext(CHAT_ID, NEXT_MONDAY, app.clock.now(), "edition")
    block = await section.build(context)

    assert block is not None
    assert "se completaron 4 misiones" in block
    assert "Las hicieron todas: <b>Ana</b>" in block
    assert "Luis" not in block
    assert "2 personas tienen tres misiones nuevas" in block
    assert "/misiones" in block

    tuesday = EditionContext(CHAT_ID, NEXT_MONDAY + timedelta(days=1), app.clock.now(), "e")
    assert await section.build(tuesday) is None


def test_privacy_and_help_mention_quests() -> None:
    privacy = privacy_text(30, "zdr_only")
    assert "misiones" in privacy and "nunca" in privacy
    assert "/misiones" in help_text()
