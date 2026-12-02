"""Persistence for one-off reminders.

The delivery contract lives in the SQL, not in memory:

* :meth:`ReminderRepository.claim_due` marks a row as being sent with a guarded
  ``UPDATE ... WHERE claimed_at IS NULL``. A row is claimed by exactly one
  tick, so two overlapping ticks cannot both send it.
* :meth:`ReminderRepository.delete` runs only after Telegram accepted the
  message. Nothing is ever "marked sent": a delivered reminder stops existing.
* :meth:`ReminderRepository.release` hands a failed send back to the next tick.
* :meth:`ReminderRepository.drop_stale_claims` deletes a claim whose process
  died. Whether that send happened is unknowable, and a reminder is one of the
  few things where twice is worse than never.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

import aiosqlite

from statisbot.db.connection import Database
from statisbot.domain.reminders import Reminder, ReminderError, ReminderProblem
from statisbot.domain.time import iso_utc, parse_iso_utc

_COLUMNS = "id, chat_id, user_id, text, due_at, attempts"


class ReminderRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def add(
        self,
        chat_id: int,
        user_id: int,
        text: str,
        due_at: datetime,
        *,
        now: datetime,
        per_member: int,
        per_chat: int,
    ) -> int:
        """Insert a reminder unless a cap is hit. Returns its id.

        The counts and the insert share the write transaction, so two quick
        commands cannot both slip under the cap.
        """
        async with self._db.transaction() as connection:
            mine = await _count(
                connection,
                "SELECT COUNT(*) FROM reminders WHERE chat_id = ? AND user_id = ?",
                (chat_id, user_id),
            )
            if mine >= per_member:
                raise ReminderError(ReminderProblem.MEMBER_CAP)
            total = await _count(
                connection,
                "SELECT COUNT(*) FROM reminders WHERE chat_id = ?",
                (chat_id,),
            )
            if total >= per_chat:
                raise ReminderError(ReminderProblem.CHAT_CAP)
            cursor = await connection.execute(
                """
                INSERT INTO reminders (chat_id, user_id, text, due_at, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (chat_id, user_id, text, iso_utc(due_at), iso_utc(now)),
            )
            reminder_id = cursor.lastrowid
        if reminder_id is None:
            raise RuntimeError("reminder insert returned no id")
        return reminder_id

    async def get(self, chat_id: int, reminder_id: int) -> Reminder | None:
        row = await self._db.fetchone(
            f"SELECT {_COLUMNS} FROM reminders WHERE chat_id = ? AND id = ?",
            (chat_id, reminder_id),
        )
        return None if row is None else _row_to_reminder(row)

    async def pending(self, chat_id: int) -> tuple[Reminder, ...]:
        """Reminders not yet being delivered, soonest first."""
        rows = await self._db.fetchall(
            f"SELECT {_COLUMNS} FROM reminders "
            "WHERE chat_id = ? AND claimed_at IS NULL ORDER BY due_at, id",
            (chat_id,),
        )
        return tuple(_row_to_reminder(row) for row in rows)

    async def claim_due(
        self,
        chat_ids: Sequence[int],
        now: datetime,
        *,
        limit: int,
    ) -> tuple[Reminder, ...]:
        """Claim up to ``limit`` due, unclaimed reminders in ``chat_ids``."""
        if not chat_ids:
            return ()
        placeholders = ", ".join("?" for _ in chat_ids)
        stamp = iso_utc(now)
        claimed: list[Reminder] = []
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                f"SELECT {_COLUMNS} FROM reminders "
                f"WHERE chat_id IN ({placeholders}) AND claimed_at IS NULL AND due_at <= ? "
                "ORDER BY due_at, id LIMIT ?",
                (*chat_ids, stamp, limit),
            )
            for row in await cursor.fetchall():
                update = await connection.execute(
                    """
                    UPDATE reminders SET claimed_at = ?, attempts = attempts + 1
                    WHERE id = ? AND claimed_at IS NULL
                    """,
                    (stamp, int(row["id"])),
                )
                if update.rowcount == 1:
                    reminder = _row_to_reminder(row)
                    claimed.append(
                        Reminder(
                            id=reminder.id,
                            chat_id=reminder.chat_id,
                            user_id=reminder.user_id,
                            text=reminder.text,
                            due_at=reminder.due_at,
                            attempts=reminder.attempts + 1,
                        )
                    )
        return tuple(claimed)

    async def release(self, reminder_id: int) -> bool:
        """Give a failed send back to the next tick."""
        updated = await self._db.execute(
            "UPDATE reminders SET claimed_at = NULL WHERE id = ? AND claimed_at IS NOT NULL",
            (reminder_id,),
        )
        return updated > 0

    async def delete(self, reminder_id: int) -> bool:
        return await self._db.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,)) > 0

    async def cancel(self, chat_id: int, reminder_id: int) -> bool:
        deleted = await self._db.execute(
            "DELETE FROM reminders WHERE chat_id = ? AND id = ?",
            (chat_id, reminder_id),
        )
        return deleted > 0

    async def drop_stale_claims(self, claimed_before: datetime) -> int:
        """Delete claims older than ``claimed_before``: their sender died."""
        return await self._db.execute(
            "DELETE FROM reminders WHERE claimed_at IS NOT NULL AND claimed_at < ?",
            (iso_utc(claimed_before),),
        )

    async def drop_overdue(self, due_before: datetime) -> int:
        """Delete unclaimed reminders too late to be worth sending."""
        return await self._db.execute(
            "DELETE FROM reminders WHERE claimed_at IS NULL AND due_at < ?",
            (iso_utc(due_before),),
        )


async def _count(
    connection: aiosqlite.Connection,
    sql: str,
    params: tuple[int, ...],
) -> int:
    cursor = await connection.execute(sql, params)
    row = await cursor.fetchone()
    return int(row[0]) if row else 0


def _row_to_reminder(row: aiosqlite.Row) -> Reminder:
    return Reminder(
        id=int(row["id"]),
        chat_id=int(row["chat_id"]),
        user_id=int(row["user_id"]),
        text=str(row["text"]),
        due_at=parse_iso_utc(str(row["due_at"])),
        attempts=int(row["attempts"]),
    )
