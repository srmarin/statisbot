"""Persistence for weekly quests.

A member's three quests are written in one transaction, before they are shown
or announced, and only if that member has none for the week yet. Completion is
an ``UPDATE ... WHERE completed_at IS NULL``, so recording it again after a
restart, a second /misiones or a replayed Monday job is a no-op.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime

import aiosqlite

from statisbot.db.connection import Database
from statisbot.domain.models import MessageKind
from statisbot.domain.quests import QuestAssignment, QuestEvent, QuestKind, quest_rule
from statisbot.domain.time import ChatClock, iso_utc, parse_iso_utc

_COLUMNS = """
    chat_id, week_start, user_id, slot, quest, rules_version, target, reward,
    completed_at
"""


class QuestRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def assign(
        self,
        chat_id: int,
        week_start: date,
        user_id: int,
        quests: Sequence[QuestKind],
        *,
        rules_version: int,
        now: datetime,
    ) -> bool:
        """Store a member's quests for the week. Returns False if they already have some."""
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                """
                SELECT 1 FROM quest_assignments
                WHERE chat_id = ? AND week_start = ? AND user_id = ? LIMIT 1
                """,
                (chat_id, week_start.isoformat(), user_id),
            )
            if await cursor.fetchone() is not None:
                return False
            stamp = iso_utc(now)
            rows = []
            for slot, kind in enumerate(quests, start=1):
                rule = quest_rule(kind, rules_version)
                rows.append(
                    (
                        chat_id,
                        week_start.isoformat(),
                        user_id,
                        slot,
                        kind.value,
                        rules_version,
                        rule.target,
                        rule.reward,
                        stamp,
                    )
                )
            await connection.executemany(
                """
                INSERT INTO quest_assignments (
                    chat_id, week_start, user_id, slot, quest, rules_version,
                    target, reward, assigned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            return True

    async def for_week(self, chat_id: int, week_start: date) -> tuple[QuestAssignment, ...]:
        rows = await self._db.fetchall(
            f"SELECT {_COLUMNS} FROM quest_assignments "
            "WHERE chat_id = ? AND week_start = ? ORDER BY user_id, slot",
            (chat_id, week_start.isoformat()),
        )
        return tuple(_row_to_assignment(row) for row in rows)

    async def for_member(
        self, chat_id: int, week_start: date, user_id: int
    ) -> tuple[QuestAssignment, ...]:
        rows = await self._db.fetchall(
            f"SELECT {_COLUMNS} FROM quest_assignments "
            "WHERE chat_id = ? AND week_start = ? AND user_id = ? ORDER BY slot",
            (chat_id, week_start.isoformat(), user_id),
        )
        return tuple(_row_to_assignment(row) for row in rows)

    async def complete(
        self,
        chat_id: int,
        week_start: date,
        user_id: int,
        quest: QuestKind,
        now: datetime,
    ) -> bool:
        """Mark a quest done once. Returns True only the first time."""
        updated = await self._db.execute(
            """
            UPDATE quest_assignments SET completed_at = ?
            WHERE chat_id = ? AND week_start = ? AND user_id = ? AND quest = ?
              AND completed_at IS NULL
            """,
            (iso_utc(now), chat_id, week_start.isoformat(), user_id, quest.value),
        )
        return updated > 0

    async def uncredited_rewards(self, chat_id: int) -> tuple[QuestAssignment, ...]:
        """Completed quests whose reward nobody has credited yet.

        This is the hook for the coin system (#10): credit ``reward`` to the
        member, then call :meth:`mark_credited` in the same transaction.
        """
        rows = await self._db.fetchall(
            f"SELECT {_COLUMNS} FROM quest_assignments "
            "WHERE chat_id = ? AND completed_at IS NOT NULL AND credited_at IS NULL "
            "ORDER BY week_start, user_id, slot",
            (chat_id,),
        )
        return tuple(_row_to_assignment(row) for row in rows)

    async def mark_credited(
        self,
        connection: aiosqlite.Connection,
        assignment: QuestAssignment,
        now: datetime,
    ) -> bool:
        """Record that a reward was paid. Returns False if it already was."""
        cursor = await connection.execute(
            """
            UPDATE quest_assignments SET credited_at = ?
            WHERE chat_id = ? AND week_start = ? AND user_id = ? AND quest = ?
              AND completed_at IS NOT NULL AND credited_at IS NULL
            """,
            (
                iso_utc(now),
                assignment.chat_id,
                assignment.week_start.isoformat(),
                assignment.user_id,
                assignment.quest.value,
            ),
        )
        return cursor.rowcount > 0

    async def events(
        self,
        chat_id: int,
        start: date,
        end: date,
        clock: ChatClock,
    ) -> tuple[QuestEvent, ...]:
        """The chat's ledger events in local days ``[start, end]``, without text.

        Only the columns a quest may look at are selected: the ledger has no
        text column, and this query could not read one if it did.
        """
        lower, _ = clock.day_bounds_utc(start)
        _, upper = clock.day_bounds_utc(end)
        rows = await self._db.fetchall(
            """
            SELECT user_id, ts_utc, kind, reply_to_user_id FROM activity_events
            WHERE chat_id = ? AND ts_utc >= ? AND ts_utc < ?
            ORDER BY ts_utc, message_id
            """,
            (chat_id, iso_utc(lower), iso_utc(upper)),
        )
        events = []
        for row in rows:
            instant = parse_iso_utc(str(row["ts_utc"]))
            local_date, local_hour = clock.local_parts(instant)
            events.append(
                QuestEvent(
                    user_id=int(row["user_id"]),
                    ts_utc=instant,
                    local_date=local_date,
                    local_hour=local_hour,
                    kind=MessageKind(str(row["kind"])),
                    reply_to_user_id=(
                        None if row["reply_to_user_id"] is None else int(row["reply_to_user_id"])
                    ),
                )
            )
        return tuple(events)

    async def eligible(self, chat_id: int, user_id: int) -> bool:
        """False after /progreso off in this chat or /forget."""
        row = await self._db.fetchone(
            """
            SELECT
                EXISTS (
                    SELECT 1 FROM user_prefs
                    WHERE chat_id = ? AND user_id = ? AND key = 'progression' AND value = 'off'
                ) AS off,
                EXISTS (
                    SELECT 1 FROM users
                    WHERE chat_id = ? AND user_id = ? AND opted_out = 1
                ) AS forgotten
            """,
            (chat_id, user_id, chat_id, user_id),
        )
        return row is not None and not row["off"] and not row["forgotten"]

    async def active_members(self, chat_id: int, start: date, end: date) -> tuple[int, ...]:
        """Members who sent something in ``[start, end]`` and still take part."""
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


def _row_to_assignment(row: aiosqlite.Row) -> QuestAssignment:
    completed = row["completed_at"]
    return QuestAssignment(
        chat_id=int(row["chat_id"]),
        week_start=date.fromisoformat(str(row["week_start"])),
        user_id=int(row["user_id"]),
        slot=int(row["slot"]),
        quest=QuestKind(str(row["quest"])),
        rules_version=int(row["rules_version"]),
        target=int(row["target"]),
        reward=int(row["reward"]),
        completed_at=None if completed is None else parse_iso_utc(str(completed)),
    )
