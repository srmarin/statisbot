"""Repositories: the only place that knows SQL.

They return domain objects, so handlers and statistics never see a Row.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import aiosqlite

from statisbot.db.connection import Database
from statisbot.domain.models import Message, MessageKind
from statisbot.domain.time import iso_utc, parse_iso_utc

_INSERT_MESSAGE = """
INSERT INTO messages (
    chat_id, message_id, user_id, username, ts_utc,
    local_date, local_hour, kind, text, reply_to, revision
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (chat_id, message_id) DO NOTHING
"""

_SELECT_COLUMNS = """
    chat_id, message_id, user_id, username, ts_utc, local_date, local_hour,
    kind, text, reply_to, revision, deleted_at
"""


def _row_to_message(row: aiosqlite.Row) -> Message:
    return Message(
        chat_id=int(row["chat_id"]),
        message_id=int(row["message_id"]),
        user_id=int(row["user_id"]),
        username=str(row["username"]),
        ts_utc=parse_iso_utc(str(row["ts_utc"])),
        local_date=date.fromisoformat(str(row["local_date"])),
        local_hour=int(row["local_hour"]),
        kind=MessageKind(row["kind"]),
        text=row["text"],
        reply_to=row["reply_to"],
        revision=int(row["revision"]),
        deleted_at=(None if row["deleted_at"] is None else parse_iso_utc(str(row["deleted_at"]))),
    )


def _params(message: Message) -> tuple[Any, ...]:
    return (
        message.chat_id,
        message.message_id,
        message.user_id,
        message.username,
        iso_utc(message.ts_utc),
        message.local_date.isoformat(),
        message.local_hour,
        message.kind.value,
        message.text,
        message.reply_to,
        message.revision,
    )


@dataclass(frozen=True, slots=True)
class IngestResult:
    attempted: int
    inserted: int

    @property
    def duplicates(self) -> int:
        return self.attempted - self.inserted


class MessageRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def insert_many(self, messages: Sequence[Message]) -> IngestResult:
        """Insert messages, ignoring ones already stored.

        ``rowcount`` on ``ON CONFLICT DO NOTHING`` counts only real insertions,
        which gives duplicate delivery detection for free.
        """
        inserted = await self._db.executemany(_INSERT_MESSAGE, [_params(m) for m in messages])
        return IngestResult(attempted=len(messages), inserted=max(0, inserted))

    async def for_range(self, chat_id: int, start: date, end: date) -> list[Message]:
        rows = await self._db.fetchall(
            f"""
            SELECT {_SELECT_COLUMNS}
            FROM messages
            WHERE chat_id = ? AND local_date BETWEEN ? AND ? AND deleted_at IS NULL
            ORDER BY ts_utc
            """,
            (chat_id, start.isoformat(), end.isoformat()),
        )
        return [_row_to_message(row) for row in rows]

    async def for_day(self, chat_id: int, day: date) -> list[Message]:
        return await self.for_range(chat_id, day, day)

    async def count(self, chat_id: int) -> int:
        value = await self._db.scalar(
            "SELECT COUNT(*) FROM messages WHERE chat_id = ? AND deleted_at IS NULL",
            (chat_id,),
        )
        return int(value or 0)

    async def latest_message_id(self, chat_id: int) -> int | None:
        value = await self._db.scalar(
            "SELECT MAX(message_id) FROM messages WHERE chat_id = ?",
            (chat_id,),
        )
        return None if value is None else int(value)

    async def apply_edit(
        self,
        chat_id: int,
        message_id: int,
        new_text: str,
        edited_at: datetime,
    ) -> bool:
        """Update a message and keep the previous text in the audit table."""
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                "SELECT text FROM messages WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            )
            row = await cursor.fetchone()
            if row is None:
                return False
            old_text = row["text"]
            if old_text == new_text:
                return False

            await connection.execute(
                """
                INSERT INTO message_edits (chat_id, message_id, old_text, new_text, edited_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    message_id,
                    old_text,
                    new_text,
                    iso_utc(edited_at),
                ),
            )
            await connection.execute(
                """
                UPDATE messages
                SET text = ?, revision = revision + 1
                WHERE chat_id = ? AND message_id = ?
                """,
                (new_text, chat_id, message_id),
            )
            return True

    async def mark_deleted(self, chat_id: int, message_id: int, deleted_at: datetime) -> bool:
        rowcount = await self._db.execute(
            """
            UPDATE messages SET deleted_at = ?
            WHERE chat_id = ? AND message_id = ? AND deleted_at IS NULL
            """,
            (
                iso_utc(deleted_at),
                chat_id,
                message_id,
            ),
        )
        return rowcount > 0

    async def delete_user(self, chat_id: int, user_id: int) -> int:
        """Hard delete, for /forget. Returns the number of removed messages."""
        return await self._db.execute(
            "DELETE FROM messages WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )


class JobRunRepository:
    """Guarantees a scheduled job runs at most once per local day."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def try_acquire(self, job_name: str, run_date: date, now: datetime) -> bool:
        rowcount = await self._db.execute(
            """
            INSERT INTO job_runs (job_name, run_date, ran_at) VALUES (?, ?, ?)
            ON CONFLICT (job_name, run_date) DO NOTHING
            """,
            (
                job_name,
                run_date.isoformat(),
                iso_utc(now),
            ),
        )
        return rowcount > 0

    async def last_run(self, job_name: str) -> date | None:
        value = await self._db.scalar(
            "SELECT MAX(run_date) FROM job_runs WHERE job_name = ?",
            (job_name,),
        )
        return None if value is None else date.fromisoformat(str(value))
