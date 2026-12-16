"""Persistence for /juicio.

A trial moves ``final -> appealed -> upheld | overturned`` and never back.
Each step is a guarded UPDATE in the transaction that moves the coins, so a
double click or a click racing the periodic job changes hands only once.
"""

from __future__ import annotations

from datetime import datetime

import aiosqlite

from statisbot.db.coins import debit, transfer
from statisbot.db.connection import Database
from statisbot.domain.coins import Reason
from statisbot.domain.time import iso_utc, parse_iso_utc
from statisbot.domain.trials import (
    APPEAL_COST,
    APPEAL_VOTE,
    APPEAL_WINDOW,
    CONTEMPT_FINE,
    TRIAL_FINE,
    AppealResult,
    AppealVote,
    ClosedAppeal,
    CourtRecord,
    JudgedTrial,
    Tally,
    Trial,
    TrialStatus,
    Verdict,
    VoteResult,
)


def _row_to_trial(row: aiosqlite.Row) -> Trial:
    ends = row["appeal_ends_at"]
    return Trial(
        id=int(row["id"]),
        chat_id=int(row["chat_id"]),
        winner_user_id=int(row["winner_user_id"]),
        loser_user_id=int(row["loser_user_id"]),
        topic=str(row["topic"]),
        ruling=str(row["ruling"]),
        fallacy=str(row["fallacy"]),
        sentence=str(row["sentence"]),
        stake=int(row["stake"]),
        status=TrialStatus(str(row["status"])),
        message_id=None if row["message_id"] is None else int(row["message_id"]),
        created_at=parse_iso_utc(str(row["created_at"])),
        appeal_ends_at=None if ends is None else parse_iso_utc(str(ends)),
    )


async def _get(connection: aiosqlite.Connection, chat_id: int, trial_id: int) -> Trial | None:
    cursor = await connection.execute(
        "SELECT * FROM trials WHERE id = ? AND chat_id = ?", (trial_id, chat_id)
    )
    row = await cursor.fetchone()
    return None if row is None else _row_to_trial(row)


async def _tally(connection: aiosqlite.Connection, trial_id: int) -> Tally:
    cursor = await connection.execute(
        "SELECT vote, COUNT(*) AS n FROM trial_votes WHERE trial_id = ? GROUP BY vote",
        (trial_id,),
    )
    counts = {str(row["vote"]): int(row["n"]) for row in await cursor.fetchall()}
    return Tally(
        uphold=counts.get(AppealVote.UPHOLD.value, 0),
        overturn=counts.get(AppealVote.OVERTURN.value, 0),
    )


class TrialRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def create(
        self, chat_id: int, requester_user_id: int, verdict: Verdict, now: datetime
    ) -> JudgedTrial:
        """Store the ruling and collect the fines."""
        async with self._db.transaction() as connection:
            stake = await transfer(
                connection,
                chat_id,
                verdict.loser_user_id,
                verdict.winner_user_id,
                TRIAL_FINE,
                Reason.TRIAL,
                now,
            )
            contempt = 0
            if verdict.contempt_user_id is not None:
                contempt = await debit(
                    connection,
                    chat_id,
                    verdict.contempt_user_id,
                    CONTEMPT_FINE,
                    Reason.CONTEMPT,
                    now,
                )
            cursor = await connection.execute(
                """
                INSERT INTO trials (
                    chat_id, requester_user_id, winner_user_id, loser_user_id,
                    topic, ruling, fallacy, sentence, stake, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    requester_user_id,
                    verdict.winner_user_id,
                    verdict.loser_user_id,
                    verdict.topic,
                    verdict.ruling,
                    verdict.fallacy,
                    verdict.sentence,
                    stake,
                    iso_utc(now),
                ),
            )
            trial = await _get(connection, chat_id, int(cursor.lastrowid or 0))
        assert trial is not None
        return JudgedTrial(trial, verdict.contempt_user_id, contempt)

    async def get(self, chat_id: int, trial_id: int) -> Trial | None:
        async with self._db.reader() as connection:
            return await _get(connection, chat_id, trial_id)

    async def tally(self, trial_id: int) -> Tally:
        async with self._db.reader() as connection:
            return await _tally(connection, trial_id)

    async def set_message_id(self, trial_id: int, message_id: int) -> None:
        await self._db.execute(
            "UPDATE trials SET message_id = ? WHERE id = ?", (message_id, trial_id)
        )

    async def appeal(
        self, chat_id: int, trial_id: int, user_id: int, now: datetime
    ) -> AppealResult:
        """Open the one appeal a ruling admits. Only its loser may."""
        async with self._db.transaction() as connection:
            trial = await _get(connection, chat_id, trial_id)
            if trial is None:
                return AppealResult.UNAVAILABLE
            if trial.loser_user_id != user_id:
                return AppealResult.NOT_LOSER
            if trial.status is not TrialStatus.FINAL or now - trial.created_at > APPEAL_WINDOW:
                return AppealResult.UNAVAILABLE
            await connection.execute(
                "UPDATE trials SET status = ?, appeal_ends_at = ? WHERE id = ?",
                (TrialStatus.APPEALED.value, iso_utc(now + APPEAL_VOTE), trial_id),
            )
        return AppealResult.OPENED

    async def vote(
        self, chat_id: int, trial_id: int, user_id: int, vote: AppealVote, now: datetime
    ) -> VoteResult:
        async with self._db.transaction() as connection:
            trial = await _get(connection, chat_id, trial_id)
            if (
                trial is None
                or trial.status is not TrialStatus.APPEALED
                or trial.appeal_ends_at is None
                or trial.appeal_ends_at <= now
            ):
                return VoteResult.CLOSED
            if user_id in (trial.winner_user_id, trial.loser_user_id):
                return VoteResult.IS_PARTY
            await connection.execute(
                """
                INSERT INTO trial_votes (trial_id, chat_id, user_id, vote, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (trial_id, user_id) DO UPDATE SET
                    vote = excluded.vote, updated_at = excluded.updated_at
                """,
                (trial_id, chat_id, user_id, vote.value, iso_utc(now)),
            )
        return VoteResult.COUNTED

    async def close_appeal(self, chat_id: int, trial_id: int, now: datetime) -> ClosedAppeal | None:
        """Count the votes and settle, once. None if it was not under appeal.

        Overturned: the parties swap, the original fine goes back and the new
        loser pays it. Upheld: the appellant pays for wasting everybody's time.
        """
        async with self._db.transaction() as connection:
            trial = await _get(connection, chat_id, trial_id)
            if trial is None or trial.status is not TrialStatus.APPEALED:
                return None
            tally = await _tally(connection, trial_id)
            winner, loser = trial.winner_user_id, trial.loser_user_id
            if tally.overturned:
                winner, loser = loser, winner
                amount = trial.stake + TRIAL_FINE
                status = TrialStatus.OVERTURNED
            else:
                amount = APPEAL_COST
                status = TrialStatus.UPHELD
            moved = await transfer(connection, chat_id, loser, winner, amount, Reason.APPEAL, now)
            await connection.execute(
                """
                UPDATE trials SET status = ?, winner_user_id = ?, loser_user_id = ?, closed_at = ?
                WHERE id = ?
                """,
                (status.value, winner, loser, iso_utc(now), trial_id),
            )
            await connection.execute("DELETE FROM trial_votes WHERE trial_id = ?", (trial_id,))
            closed = await _get(connection, chat_id, trial_id)
        assert closed is not None
        return ClosedAppeal(closed, tally, moved)

    async def due_appeals(self, now: datetime) -> list[Trial]:
        rows = await self._db.fetchall(
            "SELECT * FROM trials WHERE status = ? AND appeal_ends_at <= ? ORDER BY id",
            (TrialStatus.APPEALED.value, iso_utc(now)),
        )
        return [_row_to_trial(row) for row in rows]

    async def records(self, chat_id: int) -> list[CourtRecord]:
        """Wins and losses per member, best first."""
        rows = await self._db.fetchall(
            """
            SELECT user_id, SUM(won) AS wins, SUM(1 - won) AS losses FROM (
                SELECT winner_user_id AS user_id, 1 AS won FROM trials WHERE chat_id = ?
                UNION ALL
                SELECT loser_user_id, 0 FROM trials WHERE chat_id = ?
            ) GROUP BY user_id ORDER BY wins DESC, losses, user_id
            """,
            (chat_id, chat_id),
        )
        return [CourtRecord(int(r["user_id"]), int(r["wins"]), int(r["losses"])) for r in rows]
