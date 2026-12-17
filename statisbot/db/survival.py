"""Persistence for /sobrevive.

A game moves ``open -> judging -> finished``, or is cancelled from either of
the first two. :func:`_move` is the only thing that changes a status, and it
does so before any coin moves in the same transaction: whoever loses a race
finds nothing to move and leaves the pot alone.

Somebody who leaves with /forget or /progreso off takes their row, and the ante
in it, out of a live game, as with a porra. The rest play on for what is left.

When a game ends its texts are erased: plans, and everything the model wrote
about people except the title. /forget could not find a name in that prose, and
nobody reads it again. Only the returned :class:`Game` still carries it.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

import aiosqlite

from statisbot.db.coins import credit, debit, open_wallet
from statisbot.db.connection import Database
from statisbot.domain.coins import Reason
from statisbot.domain.survival import (
    ANTE,
    JUDGING_TIMEOUT,
    MAX_PLAYERS,
    Entry,
    Game,
    Outcome,
    Scenario,
    SubmitResult,
    SurvivalRecord,
    SurvivalStatus,
    payouts,
)
from statisbot.domain.time import iso_utc, parse_iso_utc


def _row_to_entry(row: aiosqlite.Row) -> Entry:
    return Entry(
        user_id=int(row["user_id"]),
        plan=str(row["plan"]),
        ante=int(row["ante"]),
        survived=None if row["survived"] is None else bool(row["survived"]),
        best=bool(row["best"]),
        payout=int(row["payout"]),
    )


async def _get(connection: aiosqlite.Connection, game_id: int) -> Game | None:
    cursor = await connection.execute("SELECT * FROM survival_games WHERE id = ?", (game_id,))
    row = await cursor.fetchone()
    if row is None:
        return None
    cursor = await connection.execute(
        "SELECT * FROM survival_players WHERE game_id = ? ORDER BY id", (game_id,)
    )
    return Game(
        id=int(row["id"]),
        chat_id=int(row["chat_id"]),
        creator_user_id=None if row["creator_user_id"] is None else int(row["creator_user_id"]),
        scenario=Scenario(str(row["title"]), str(row["scenario"])),
        status=SurvivalStatus(str(row["status"])),
        message_id=None if row["message_id"] is None else int(row["message_id"]),
        closes_at=parse_iso_utc(str(row["closes_at"])),
        entries=tuple(_row_to_entry(entry) for entry in await cursor.fetchall()),
    )


async def _move(
    connection: aiosqlite.Connection,
    game_id: int,
    to: SurvivalStatus,
    now: datetime,
    *origins: SurvivalStatus,
) -> Game | None:
    """Change the status, once. None if the game was not in one of ``origins``."""
    stamp_column = "judging_at" if to is SurvivalStatus.JUDGING else "closed_at"
    placeholders = ", ".join("?" for _ in origins)
    cursor = await connection.execute(
        f"UPDATE survival_games SET status = ?, {stamp_column} = ? "
        f"WHERE id = ? AND status IN ({placeholders})",
        (to.value, iso_utc(now), game_id, *(origin.value for origin in origins)),
    )
    return await _get(connection, game_id) if cursor.rowcount > 0 else None


class SurvivalRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def create(
        self,
        chat_id: int,
        creator_user_id: int,
        scenario: Scenario,
        closes_at: datetime,
        now: datetime,
    ) -> Game | None:
        """None when the chat already has a game open or being judged."""
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO survival_games (
                    chat_id, creator_user_id, title, scenario, created_at, closes_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (chat_id) WHERE status IN ('open', 'judging') DO NOTHING
                """,
                (
                    chat_id,
                    creator_user_id,
                    scenario.title,
                    scenario.text,
                    iso_utc(now),
                    iso_utc(closes_at),
                ),
            )
            if cursor.rowcount <= 0:
                return None
            return await _get(connection, int(cursor.lastrowid or 0))

    async def get(self, game_id: int) -> Game | None:
        async with self._db.reader() as connection:
            return await _get(connection, game_id)

    async def active(self, chat_id: int) -> Game | None:
        game_id = await self._db.scalar(
            "SELECT id FROM survival_games WHERE chat_id = ? AND status IN ('open', 'judging')",
            (chat_id,),
        )
        return None if game_id is None else await self.get(int(game_id))

    async def set_message_id(self, game_id: int, message_id: int) -> None:
        await self._db.execute(
            "UPDATE survival_games SET message_id = ? WHERE id = ?", (message_id, game_id)
        )

    async def submit(self, game_id: int, user_id: int, plan: str, now: datetime) -> SubmitResult:
        """Store or replace a plan. The ante is taken once, with the first.

        CLOSED too for somebody who used /forget: nothing of theirs is stored.
        """
        async with self._db.transaction() as connection:
            game = await _get(connection, game_id)
            if game is None or game.status is not SurvivalStatus.OPEN or game.closes_at <= now:
                return SubmitResult.CLOSED
            if user_id in game.user_ids():
                await connection.execute(
                    "UPDATE survival_players SET plan = ?, updated_at = ? "
                    "WHERE game_id = ? AND user_id = ?",
                    (plan, iso_utc(now), game_id, user_id),
                )
                return SubmitResult.UPDATED
            cursor = await connection.execute(
                "SELECT 1 FROM users WHERE chat_id = ? AND user_id = ? AND opted_out = 1",
                (game.chat_id, user_id),
            )
            if await cursor.fetchone() is not None:
                return SubmitResult.CLOSED
            if len(game.entries) >= MAX_PLAYERS:
                return SubmitResult.FULL
            # debit() takes whatever there is; a partial ante would be unfair.
            balance = await open_wallet(connection, game.chat_id, user_id, now)
            ante = 0
            if balance is not None and balance >= ANTE:
                ante = await debit(connection, game.chat_id, user_id, ANTE, Reason.ANTE, now)
            await connection.execute(
                """
                INSERT INTO survival_players (game_id, chat_id, user_id, plan, ante, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (game_id, game.chat_id, user_id, plan, ante, iso_utc(now)),
            )
        return SubmitResult.ACCEPTED

    async def start_judging(self, game_id: int, now: datetime) -> Game | None:
        async with self._db.transaction() as connection:
            return await _move(
                connection, game_id, SurvivalStatus.JUDGING, now, SurvivalStatus.OPEN
            )

    async def finish(self, game_id: int, outcome: Outcome, now: datetime) -> Game | None:
        """Store who made it, pay the pot and erase the texts.

        A player may have left while the judge was thinking. Their fate matches
        no row and is dropped, and the pot is shared among those who remain.
        """
        async with self._db.transaction() as connection:
            game = await _move(
                connection, game_id, SurvivalStatus.FINISHED, now, SurvivalStatus.JUDGING
            )
            if game is None:
                return None
            for fate in outcome.fates:
                await connection.execute(
                    "UPDATE survival_players SET survived = ?, best = ? "
                    "WHERE game_id = ? AND user_id = ?",
                    (
                        int(fate.survived),
                        int(fate.user_id == outcome.best_user_id),
                        game_id,
                        fate.user_id,
                    ),
                )
            ended = await _pay(
                connection, game, payouts(game.entries, outcome), Reason.SURVIVAL, now
            )
        stories = {fate.user_id: fate.text for fate in outcome.fates}
        return replace(
            ended,
            epilogue=outcome.epilogue,
            entries=tuple(
                replace(entry, fate=stories.get(entry.user_id, "")) for entry in ended.entries
            ),
        )

    async def cancel(self, game_id: int, now: datetime) -> Game | None:
        """Give every ante back and erase the texts."""
        async with self._db.transaction() as connection:
            game = await _move(
                connection,
                game_id,
                SurvivalStatus.CANCELLED,
                now,
                SurvivalStatus.OPEN,
                SurvivalStatus.JUDGING,
            )
            if game is None:
                return None
            refunds = {entry.user_id: entry.ante for entry in game.entries}
            return await _pay(connection, game, refunds, Reason.REFUND, now)

    async def due(self, now: datetime) -> list[Game]:
        """Open games whose time is up."""
        return await self._find("status = 'open' AND closes_at <= ?", now)

    async def stuck(self, now: datetime) -> list[Game]:
        """Games a dead process left being judged (JUDGING_TIMEOUT)."""
        return await self._find("status = 'judging' AND judging_at <= ?", now - JUDGING_TIMEOUT)

    async def recent_titles(self, chat_id: int, limit: int) -> list[str]:
        """Newest first. Cancelled games count: the group read those too."""
        rows = await self._db.fetchall(
            "SELECT title FROM survival_games WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
            (chat_id, limit),
        )
        return [str(row["title"]) for row in rows]

    async def records(self, chat_id: int) -> list[SurvivalRecord]:
        """Judged games per member, best first."""
        rows = await self._db.fetchall(
            """
            SELECT user_id, SUM(survived) AS lived, SUM(1 - survived) AS died, SUM(best) AS best
            FROM survival_players WHERE chat_id = ? AND survived IS NOT NULL
            GROUP BY user_id ORDER BY lived DESC, died, SUM(best) DESC, user_id
            """,
            (chat_id,),
        )
        return [
            SurvivalRecord(int(r["user_id"]), int(r["lived"]), int(r["died"]), int(r["best"]))
            for r in rows
        ]

    async def _find(self, condition: str, instant: datetime) -> list[Game]:
        rows = await self._db.fetchall(
            f"SELECT id FROM survival_games WHERE {condition} ORDER BY id", (iso_utc(instant),)
        )
        found = [await self.get(int(row["id"])) for row in rows]
        return [game for game in found if game is not None]


async def _pay(
    connection: aiosqlite.Connection,
    game: Game,
    amounts: dict[int, int],
    reason: Reason,
    now: datetime,
) -> Game:
    """Hand out the pot and erase the texts: the end of every game."""
    for user_id, amount in amounts.items():
        await credit(connection, game.chat_id, user_id, amount, reason, now)
        await connection.execute(
            "UPDATE survival_players SET payout = ? WHERE game_id = ? AND user_id = ?",
            (amount, game.id, user_id),
        )
    await connection.execute("UPDATE survival_players SET plan = '' WHERE game_id = ?", (game.id,))
    await connection.execute("UPDATE survival_games SET scenario = '' WHERE id = ?", (game.id,))
    ended = await _get(connection, game.id)
    assert ended is not None
    return replace(ended, scenario=game.scenario)
