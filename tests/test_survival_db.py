"""/sobrevive and /perfil storage: the pot is never lost, doubled or kept by accident."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path

import aiosqlite
import pytest

from statisbot.db.connection import Database
from statisbot.db.migrations import migrate
from statisbot.db.privacy import PrivacyRepository, schema_problems
from statisbot.db.profiles import ProfileRepository
from statisbot.db.repositories import UserRepository
from statisbot.db.survival import SurvivalRepository
from statisbot.domain.coins import WELCOME_GRANT
from statisbot.domain.survival import (
    ANTE,
    JUDGING_TIMEOUT,
    MAX_PLAYERS,
    OPEN_FOR,
    Fate,
    Game,
    Outcome,
    Scenario,
    SubmitResult,
    SurvivalRecord,
    SurvivalStatus,
)

CHAT_ID = -100
ANA, LUIS, EVA = 1, 2, 3
NOW = datetime(2026, 12, 16, 18, 0, tzinfo=UTC)
CLOSES = NOW + OPEN_FOR
MESS = Scenario("El CPD inundado", "Sube el agua y el SAI chispea.")


@pytest.fixture
def games(db: Database) -> SurvivalRepository:
    return SurvivalRepository(db)


async def start(games: SurvivalRepository, *players: int) -> Game:
    game = await games.create(CHAT_ID, ANA, MESS, CLOSES, NOW)
    assert game is not None
    for user_id in players:
        result = await games.submit(game.id, user_id, f"plan de {user_id}", NOW)
        assert result is SubmitResult.ACCEPTED
    return game


def outcome(*alive: int, dead: tuple[int, ...] = (), best: int | None = None) -> Outcome:
    fates = [Fate(uid, True, f"vive {uid}") for uid in alive]
    fates += [Fate(uid, False, f"muere {uid}") for uid in dead]
    return Outcome(tuple(fates), best, "Fin.")


async def balance(db: Database, user_id: int) -> int | None:
    return await db.scalar(
        "SELECT balance FROM wallets WHERE chat_id = ? AND user_id = ?", (CHAT_ID, user_id)
    )


async def assert_books_balance(db: Database) -> None:
    rows = await db.fetchall(
        """
        SELECT w.balance, SUM(c.amount) AS total FROM wallets w
        JOIN coin_ledger c ON c.chat_id = w.chat_id AND c.user_id = w.user_id
        GROUP BY w.user_id
        """
    )
    assert rows
    assert all(row["balance"] == row["total"] for row in rows)


# -- the game -----------------------------------------------------------------


async def test_a_game_from_start_to_finish(db: Database, games: SurvivalRepository) -> None:
    game = await start(games, LUIS, ANA, EVA)
    await games.set_message_id(game.id, 77)
    assert await games.submit(game.id, LUIS, "plan mejor", NOW) is SubmitResult.UPDATED
    assert await balance(db, LUIS) == WELCOME_GRANT - ANTE  # replacing is free

    judging = await games.start_judging(game.id, NOW)
    assert judging is not None and judging.status is SurvivalStatus.JUDGING
    assert [(e.user_id, e.plan) for e in judging.entries] == [
        (LUIS, "plan mejor"),
        (ANA, "plan de 1"),
        (EVA, "plan de 3"),
    ]

    done = await games.finish(game.id, outcome(LUIS, ANA, dead=(EVA,), best=EVA), NOW)

    assert done is not None and done.status is SurvivalStatus.FINISHED
    assert (done.scenario, done.epilogue, done.message_id) == (MESS, "Fin.", 77)
    assert done.pot == 3 * ANTE
    assert [(e.survived, e.fate, e.best, e.payout) for e in done.entries] == [
        (True, "vive 2", False, 15),
        (True, "vive 1", False, 15),
        (False, "muere 3", True, 0),
    ]
    assert await balance(db, LUIS) == WELCOME_GRANT + 5
    assert await balance(db, EVA) == WELCOME_GRANT - ANTE
    assert await db.scalar("SELECT COUNT(*) FROM survival_players WHERE plan <> ''") == 0
    stored = await games.get(game.id)
    assert stored is not None
    assert (stored.scenario.title, stored.scenario.text, stored.epilogue) == (MESS.title, "", "")
    assert [(e.payout, e.fate) for e in stored.entries] == [(15, ""), (15, ""), (0, "")]
    await assert_books_balance(db)


async def test_with_nobody_alive_the_house_keeps_the_pot(
    db: Database, games: SurvivalRepository
) -> None:
    game = await start(games, ANA, LUIS)
    await games.start_judging(game.id, NOW)
    done = await games.finish(game.id, outcome(dead=(ANA, LUIS)), NOW)
    assert done is not None and [e.payout for e in done.entries] == [0, 0]
    assert await balance(db, ANA) == await balance(db, LUIS) == WELCOME_GRANT - ANTE


async def test_the_ante_is_all_or_nothing(db: Database, games: SurvivalRepository) -> None:
    game = await start(games, ANA, EVA)
    await db.execute(
        "INSERT INTO wallets VALUES (?, ?, ?, ?)", (CHAT_ID, LUIS, ANTE - 1, "2026-01-01")
    )
    assert await games.submit(game.id, LUIS, "gratis", NOW) is SubmitResult.ACCEPTED
    assert await balance(db, LUIS) == ANTE - 1

    cancelled = await games.cancel(game.id, NOW)

    assert cancelled is not None and cancelled.status is SurvivalStatus.CANCELLED
    assert [e.ante for e in cancelled.entries] == [ANTE, ANTE, 0]
    assert all(e.plan == "" for e in cancelled.entries)
    assert await balance(db, LUIS) == ANTE - 1
    assert await balance(db, ANA) == await balance(db, EVA) == WELCOME_GRANT


async def test_no_plan_gets_in_after_closing(db: Database, games: SurvivalRepository) -> None:
    game = await start(games, ANA)
    assert await games.submit(game.id, LUIS, "tarde", CLOSES) is SubmitResult.CLOSED
    assert await games.submit(game.id, ANA, "tarde", CLOSES) is SubmitResult.CLOSED
    await games.start_judging(game.id, NOW)
    assert await games.submit(game.id, LUIS, "tarde", NOW) is SubmitResult.CLOSED
    assert await games.submit(game.id, ANA, "tarde", NOW) is SubmitResult.CLOSED
    assert await games.submit(999, ANA, "¿?", NOW) is SubmitResult.CLOSED
    assert await balance(db, LUIS) is None
    live = await games.active(CHAT_ID)
    assert live is not None and [e.plan for e in live.entries] == ["plan de 1"]


async def test_a_full_game_still_takes_changes(games: SurvivalRepository) -> None:
    game = await start(games, *range(1, MAX_PLAYERS + 1))
    assert await games.submit(game.id, 500, "quepo", NOW) is SubmitResult.FULL
    assert await games.submit(game.id, ANA, "otro", NOW) is SubmitResult.UPDATED


# -- races --------------------------------------------------------------------


async def test_one_live_game_per_chat(games: SurvivalRepository) -> None:
    created = await asyncio.gather(
        *(games.create(CHAT_ID, uid, MESS, CLOSES, NOW) for uid in (ANA, LUIS, EVA))
    )
    (game,) = [g for g in created if g is not None]
    assert await games.create(CHAT_ID - 1, ANA, MESS, CLOSES, NOW) is not None
    await games.start_judging(game.id, NOW)
    assert await games.create(CHAT_ID, ANA, MESS, CLOSES, NOW) is None
    await games.cancel(game.id, NOW)
    assert await games.active(CHAT_ID) is None
    assert await games.create(CHAT_ID, ANA, Scenario("Otro", "x"), CLOSES, NOW) is not None
    assert await games.recent_titles(CHAT_ID, 5) == ["Otro", MESS.title]


async def test_simultaneous_plans_pay_one_ante(db: Database, games: SurvivalRepository) -> None:
    game = await start(games)
    results = await asyncio.gather(*(games.submit(game.id, ANA, f"v{i}", NOW) for i in range(8)))
    assert results.count(SubmitResult.ACCEPTED) == 1
    assert results.count(SubmitResult.UPDATED) == 7
    assert await balance(db, ANA) == WELCOME_GRANT - ANTE


async def test_a_game_ends_only_once(db: Database, games: SurvivalRepository) -> None:
    game = await start(games, ANA, LUIS)
    everybody = outcome(ANA, LUIS)
    assert await games.finish(game.id, everybody, NOW) is None  # not being judged yet

    closes = await asyncio.gather(*(games.start_judging(game.id, NOW) for _ in range(3)))
    assert sum(g is not None for g in closes) == 1
    ends = await asyncio.gather(
        games.finish(game.id, everybody, NOW),
        games.cancel(game.id, NOW),
        games.finish(game.id, everybody, NOW),
        games.cancel(game.id, NOW),
    )

    assert sum(g is not None for g in ends) == 1
    assert await balance(db, ANA) == await balance(db, LUIS) == WELCOME_GRANT
    await assert_books_balance(db)


async def test_due_and_stuck(games: SurvivalRepository) -> None:
    game = await start(games, ANA)
    assert await games.due(CLOSES - timedelta(seconds=1)) == []
    assert [g.id for g in await games.due(CLOSES)] == [game.id]
    await games.start_judging(game.id, CLOSES)
    assert await games.due(CLOSES) == []
    assert await games.stuck(CLOSES + JUDGING_TIMEOUT - timedelta(seconds=1)) == []
    assert [g.id for g in await games.stuck(CLOSES + JUDGING_TIMEOUT)] == [game.id]


# -- records ------------------------------------------------------------------


async def test_records_count_judged_games_only(games: SurvivalRepository) -> None:
    for result in (outcome(ANA, dead=(LUIS,), best=ANA), outcome(ANA, LUIS, best=LUIS)):
        game = await start(games, ANA, LUIS)
        await games.start_judging(game.id, NOW)
        await games.finish(game.id, result, NOW)
    await games.cancel((await start(games, ANA, EVA)).id, NOW)

    assert await games.records(CHAT_ID) == [
        SurvivalRecord(ANA, survived=2, died=0, best=1),
        SurvivalRecord(LUIS, survived=1, died=1, best=1),
    ]


# -- leaving ------------------------------------------------------------------


async def test_a_player_may_leave_while_being_judged(
    db: Database, games: SurvivalRepository
) -> None:
    game = await start(games, ANA, LUIS, EVA)
    await games.start_judging(game.id, NOW)
    await PrivacyRepository(db).forget_user([CHAT_ID], ANA, now=NOW)

    done = await games.finish(game.id, outcome(ANA, LUIS, dead=(EVA,), best=ANA), NOW)

    assert done is not None and done.creator_user_id is None
    assert [(e.user_id, e.payout) for e in done.entries] == [(LUIS, 2 * ANTE), (EVA, 0)]
    assert await balance(db, ANA) is None
    assert [r.user_id for r in await games.records(CHAT_ID)] == [LUIS, EVA]


async def test_whoever_left_cannot_play(db: Database, games: SurvivalRepository) -> None:
    game = await start(games)
    privacy = PrivacyRepository(db)
    await privacy.forget_user([CHAT_ID], ANA, now=NOW)
    await privacy.opt_out_progression(CHAT_ID, LUIS, now=NOW)

    assert await games.submit(game.id, ANA, "vuelvo", NOW) is SubmitResult.CLOSED
    # Without progression there are no coins, but there is still a game.
    assert await games.submit(game.id, LUIS, "sin monedas", NOW) is SubmitResult.ACCEPTED

    live = await games.get(game.id)
    assert live is not None and [(e.user_id, e.ante) for e in live.entries] == [(LUIS, 0)]
    assert await balance(db, LUIS) is None


async def test_retention_takes_old_games_and_leaves_live_ones_and_profiles(
    db: Database, games: SurvivalRepository
) -> None:
    await ProfileRepository(db).set(CHAT_ID, ANA, "panadera", NOW - timedelta(days=900))
    game = await start(games, ANA)
    privacy = PrivacyRepository(db)

    today = NOW.date()
    await privacy.retention(message_cutoff=today, ledger_cutoff=today, stats_cutoff=today)
    live = await games.get(game.id)
    assert live is not None and live.pot == ANTE

    await games.cancel(game.id, NOW)
    later = today + timedelta(days=1)
    await privacy.retention(message_cutoff=later, ledger_cutoff=later, stats_cutoff=later)
    assert await games.get(game.id) is None
    assert await db.scalar("SELECT COUNT(*) FROM survival_players") == 0
    assert await ProfileRepository(db).get(CHAT_ID, ANA) == "panadera"


# -- profiles -----------------------------------------------------------------


async def test_profiles_round_trip(db: Database) -> None:
    profiles = ProfileRepository(db)
    assert await profiles.get(CHAT_ID, ANA) is None
    assert await profiles.set(CHAT_ID, ANA, "panadera", NOW)
    assert await profiles.set(CHAT_ID, ANA, "astronauta", NOW)
    assert await profiles.set(CHAT_ID - 1, LUIS, "otro grupo", NOW)
    assert await profiles.all(CHAT_ID) == {ANA: "astronauta"}
    assert await profiles.delete(CHAT_ID, ANA)
    assert not await profiles.delete(CHAT_ID, ANA)
    assert await profiles.all(CHAT_ID) == {}


async def test_forget_erases_a_profile_for_good(db: Database) -> None:
    users, profiles = UserRepository(db), ProfileRepository(db)
    await users.touch(CHAT_ID, ANA, "Ana", "ana", NOW)
    await users.touch(CHAT_ID, LUIS, "Luis", None, NOW)
    await profiles.set(CHAT_ID, ANA, "panadera", NOW)

    await PrivacyRepository(db).forget_user([CHAT_ID], ANA, now=NOW)

    assert not await profiles.set(CHAT_ID, ANA, "panadera", NOW)
    assert await profiles.all(CHAT_ID) == {}
    assert [(m.user_id, m.name, m.handle) for m in await profiles.members(CHAT_ID)] == [
        (LUIS, "Luis", None)
    ]


# -- schema -------------------------------------------------------------------


async def test_the_new_tables_are_registered_for_privacy(db: Database) -> None:
    assert await schema_problems(db) == []


async def test_v15_can_be_replayed(tmp_path: Path) -> None:
    async with aiosqlite.connect(tmp_path / "replay.db") as connection:
        assert await migrate(connection, target=15) == 15
        await connection.execute("INSERT INTO member_profiles VALUES (-100, 1, 'x', '2026')")
        await connection.execute("PRAGMA user_version = 14")
        await connection.commit()
        assert await migrate(connection, target=15) == 15
        async with connection.execute("SELECT COUNT(*) FROM member_profiles") as cursor:
            row = await cursor.fetchone()
        assert row is not None and row[0] == 1
