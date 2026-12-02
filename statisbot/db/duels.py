"""Persistence for weekly duels.

A week is written in one transaction before it is announced, and settled in
one transaction the Monday after. Both writes are guarded, so replaying either
after a restart is a no-op rather than a reshuffle or a second crown.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime

import aiosqlite

from statisbot.db.connection import Database
from statisbot.domain.duels import DuelEntry, DuelOutcome, DuelScore, DuelWeek, Pairing
from statisbot.domain.time import iso_utc

_ENTRY_COLUMNS = """
    user_id, match_no, rival_user_id, is_bye, outcome, score, replies_given,
    replies_received, active_days, streak_days, given_points, received_points,
    speed_points, active_points, streak_points, capped_points
"""


class DuelRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def week(self, chat_id: int, week_start: date) -> DuelWeek | None:
        row = await self._db.fetchone(
            """
            SELECT rules_version, settled_at FROM duel_weeks
            WHERE chat_id = ? AND week_start = ?
            """,
            (chat_id, week_start.isoformat()),
        )
        if row is None:
            return None
        rows = await self._db.fetchall(
            f"SELECT {_ENTRY_COLUMNS} FROM duel_entries "
            "WHERE chat_id = ? AND week_start = ? ORDER BY match_no, user_id",
            (chat_id, week_start.isoformat()),
        )
        return DuelWeek(
            chat_id=chat_id,
            week_start=week_start,
            rules_version=int(row["rules_version"]),
            settled=row["settled_at"] is not None,
            entries=tuple(_row_to_entry(entry) for entry in rows),
        )

    async def create_week(
        self,
        chat_id: int,
        week_start: date,
        rules_version: int,
        pairings: Sequence[Pairing],
        now: datetime,
    ) -> bool:
        """Persist a week and its pairings. Returns False if it already exists."""
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                INSERT INTO duel_weeks (chat_id, week_start, rules_version, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (chat_id, week_start) DO NOTHING
                """,
                (chat_id, week_start.isoformat(), rules_version, iso_utc(now)),
            )
            if cursor.rowcount == 0:
                return False
            await connection.executemany(
                """
                INSERT INTO duel_entries (
                    chat_id, week_start, user_id, match_no, rival_user_id, is_bye
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        chat_id,
                        week_start.isoformat(),
                        pairing.user_id,
                        pairing.match_no,
                        pairing.rival_user_id,
                        int(pairing.rival_user_id is None),
                    )
                    for pairing in pairings
                ],
            )
            return True

    async def settle_week(
        self,
        chat_id: int,
        week_start: date,
        results: Mapping[int, tuple[DuelOutcome, DuelScore]],
        now: datetime,
    ) -> bool:
        """Store outcomes and score breakdowns once. Returns False if already settled."""
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                UPDATE duel_weeks SET settled_at = ?
                WHERE chat_id = ? AND week_start = ? AND settled_at IS NULL
                """,
                (iso_utc(now), chat_id, week_start.isoformat()),
            )
            if cursor.rowcount == 0:
                return False
            for user_id, (outcome, score) in results.items():
                await _store_result(connection, chat_id, week_start, user_id, outcome, score)
            return True

    async def active_members(self, chat_id: int, start: date, end: date) -> tuple[int, ...]:
        """Members who sent something in ``[start, end]`` and still take part.

        The progression opt-out already stops the rollup, but checking the
        preference and the /forget tombstone here keeps a stale rollup from
        pairing someone who left.
        """
        rows = await self._db.fetchall(
            """
            SELECT DISTINCT a.user_id
            FROM member_daily_activity a
            WHERE a.chat_id = ?
              AND a.local_date BETWEEN ? AND ?
              AND a.messages > 0
              AND NOT EXISTS (
                  SELECT 1 FROM user_prefs p
                  WHERE p.chat_id = a.chat_id AND p.user_id = a.user_id
                    AND p.key = 'progression' AND p.value = 'off'
              )
              AND NOT EXISTS (
                  SELECT 1 FROM users u
                  WHERE u.chat_id = a.chat_id AND u.user_id = a.user_id
                    AND u.opted_out = 1
              )
            ORDER BY a.user_id
            """,
            (chat_id, start.isoformat(), end.isoformat()),
        )
        return tuple(int(row["user_id"]) for row in rows)

    async def names(self, chat_id: int, user_ids: Sequence[int]) -> dict[int, str]:
        """Display names resolved at render time; forgotten users have none."""
        if not user_ids:
            return {}
        placeholders = ", ".join("?" for _ in user_ids)
        rows = await self._db.fetchall(
            f"SELECT user_id, username FROM users WHERE chat_id = ? AND user_id IN ({placeholders})",
            (chat_id, *user_ids),
        )
        return {int(row["user_id"]): str(row["username"]) for row in rows if row["username"]}


async def _store_result(
    connection: aiosqlite.Connection,
    chat_id: int,
    week_start: date,
    user_id: int,
    outcome: DuelOutcome,
    score: DuelScore,
) -> None:
    await connection.execute(
        """
        UPDATE duel_entries SET
            outcome = ?, score = ?, replies_given = ?, replies_received = ?,
            active_days = ?, streak_days = ?, given_points = ?,
            received_points = ?, speed_points = ?, active_points = ?,
            streak_points = ?, capped_points = ?
        WHERE chat_id = ? AND week_start = ? AND user_id = ?
        """,
        (
            outcome.value,
            score.total,
            score.replies_given,
            score.replies_received,
            score.active_days,
            score.streak_days,
            score.given_points,
            score.received_points,
            score.speed_points,
            score.active_points,
            score.streak_points,
            score.capped_points,
            chat_id,
            week_start.isoformat(),
            user_id,
        ),
    )


def _row_to_entry(row: aiosqlite.Row) -> DuelEntry:
    score: DuelScore | None = None
    if row["score"] is not None:
        score = DuelScore(
            replies_given=int(row["replies_given"] or 0),
            replies_received=int(row["replies_received"] or 0),
            active_days=int(row["active_days"] or 0),
            streak_days=int(row["streak_days"] or 0),
            given_points=int(row["given_points"] or 0),
            received_points=int(row["received_points"] or 0),
            speed_points=int(row["speed_points"] or 0),
            active_points=int(row["active_points"] or 0),
            streak_points=int(row["streak_points"] or 0),
            capped_points=int(row["capped_points"] or 0),
        )
    return DuelEntry(
        user_id=int(row["user_id"]),
        match_no=int(row["match_no"]),
        rival_user_id=None if row["rival_user_id"] is None else int(row["rival_user_id"]),
        is_bye=bool(row["is_bye"]),
        outcome=None if row["outcome"] is None else DuelOutcome(str(row["outcome"])),
        score=score,
    )
