"""Repositories: the only place that knows SQL.

They return domain objects, so handlers and statistics never see a Row.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

import aiosqlite

from statisbot.db.activity import ActivityRepository
from statisbot.db.connection import Database
from statisbot.domain.models import IngestResult, Message, MessageKind, UserCount
from statisbot.domain.time import iso_utc, parse_iso_utc

_INSERT_MESSAGE = """
INSERT INTO messages (
    chat_id, message_id, user_id, username, handle, ts_utc,
    local_date, local_hour, kind, text, reply_to, reply_to_chat_id, revision
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (chat_id, message_id) DO NOTHING
"""

_SELECT_COLUMNS = """
    chat_id, message_id, user_id, username, handle, ts_utc, local_date, local_hour,
    kind, text, reply_to, reply_to_chat_id, revision, deleted_at
"""


def _row_to_message(row: aiosqlite.Row) -> Message:
    return Message(
        chat_id=int(row["chat_id"]),
        message_id=int(row["message_id"]),
        user_id=int(row["user_id"]),
        username=str(row["username"]),
        handle=row["handle"],
        ts_utc=parse_iso_utc(str(row["ts_utc"])),
        local_date=date.fromisoformat(str(row["local_date"])),
        local_hour=int(row["local_hour"]),
        kind=MessageKind(row["kind"]),
        text=row["text"],
        reply_to=row["reply_to"],
        reply_to_chat_id=row["reply_to_chat_id"],
        revision=int(row["revision"]),
        deleted_at=(None if row["deleted_at"] is None else parse_iso_utc(str(row["deleted_at"]))),
    )


def _params(message: Message) -> tuple[Any, ...]:
    return (
        message.chat_id,
        message.message_id,
        message.user_id,
        message.username,
        message.handle,
        iso_utc(message.ts_utc),
        message.local_date.isoformat(),
        message.local_hour,
        message.kind.value,
        message.text,
        message.reply_to,
        message.reply_to_chat_id,
        message.revision,
    )


class MessageRepository:
    def __init__(
        self,
        db: Database,
        activity: ActivityRepository | None = None,
    ) -> None:
        self._db = db
        self._activity = activity or ActivityRepository(db)

    async def insert_many(self, messages: Sequence[Message]) -> IngestResult:
        """Insert messages and their activity facts in one transaction.

        The insert is done row by row so ``rowcount`` identifies exactly which
        messages were new. A duplicate delivery therefore cannot double-count
        the rollup, and a crash cannot leave a message without its event.
        """
        inserted = 0
        async with self._db.transaction() as connection:
            for message in messages:
                cursor = await connection.execute(_INSERT_MESSAGE, _params(message))
                if cursor.rowcount == 0:
                    continue
                inserted += 1
                await self._activity.record_message(connection, message)
        return IngestResult(attempted=len(messages), inserted=inserted)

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

    async def for_window(
        self,
        chat_id: int,
        start: datetime,
        end: datetime,
    ) -> list[Message]:
        """Messages inside a UTC instant window, for sub-day summaries."""
        rows = await self._db.fetchall(
            f"""
            SELECT {_SELECT_COLUMNS}
            FROM messages
            WHERE chat_id = ? AND ts_utc >= ? AND ts_utc < ? AND deleted_at IS NULL
            ORDER BY ts_utc
            """,
            (chat_id, iso_utc(start), iso_utc(end)),
        )
        return [_row_to_message(row) for row in rows]

    async def count(self, chat_id: int) -> int:
        value = await self._db.scalar(
            "SELECT COUNT(*) FROM messages WHERE chat_id = ? AND deleted_at IS NULL",
            (chat_id,),
        )
        return int(value or 0)

    async def apply_edit(
        self,
        chat_id: int,
        message_id: int,
        new_text: str,
        edited_at: datetime,
    ) -> bool:
        """Update a message and keep the previous text in the audit table.

        The audit row carries the owner and the local date, so both /forget and
        retention can find it later without joining to a row that may already
        be gone.
        """
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                "SELECT text, user_id, local_date FROM messages WHERE chat_id = ? AND message_id = ?",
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
                INSERT INTO message_edits (
                    chat_id, message_id, user_id, local_date, old_text, new_text, edited_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    chat_id,
                    message_id,
                    row["user_id"],
                    row["local_date"],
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

    async def counts_by_user(
        self,
        chat_id: int,
        start: date | None = None,
        end: date | None = None,
    ) -> tuple[UserCount, ...]:
        """Leaderboard aggregation, done in SQL so all-time stays cheap.

        ``kind`` is filtered here for the same reason :func:`~statisbot.domain.stats.visible`
        filters it in Python: a legacy service row must not appear on the
        leaderboard while ``/stats`` ignores it.
        """
        clauses = ["chat_id = ?", "deleted_at IS NULL", "kind <> ?"]
        params: list[Any] = [chat_id, MessageKind.OTHER.value]
        if start is not None:
            clauses.append("local_date >= ?")
            params.append(start.isoformat())
        if end is not None:
            clauses.append("local_date <= ?")
            params.append(end.isoformat())

        rows = await self._db.fetchall(
            f"""
            WITH ranked AS (
                SELECT
                    user_id,
                    username,
                    COUNT(*) OVER (PARTITION BY user_id) AS count,
                    MAX(ts_utc) OVER (PARTITION BY user_id) AS last_seen,
                    ROW_NUMBER() OVER (
                        PARTITION BY user_id ORDER BY ts_utc DESC
                    ) AS position
                FROM messages
                WHERE {" AND ".join(clauses)}
            )
            SELECT user_id, username, count, last_seen
            FROM ranked
            WHERE position = 1
            ORDER BY count DESC, username COLLATE NOCASE ASC
            """,
            params,
        )
        return tuple(
            UserCount(
                user_id=int(row["user_id"]),
                username=str(row["username"]),
                count=int(row["count"]),
                last_seen=parse_iso_utc(str(row["last_seen"])),
            )
            for row in rows
        )


class UserRepository:
    """Known participants and their opt-out state."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def touch(
        self,
        chat_id: int,
        user_id: int,
        username: str,
        handle: str | None,
        seen_at: datetime,
    ) -> None:
        stamp = iso_utc(seen_at)
        await self._db.execute(
            """
            INSERT INTO users (chat_id, user_id, username, handle, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (chat_id, user_id) DO UPDATE SET
                username = excluded.username,
                handle = excluded.handle,
                last_seen = excluded.last_seen
            """,
            (chat_id, user_id, username, handle, stamp, stamp),
        )

    async def is_opted_out(self, chat_id: int, user_id: int) -> bool:
        value = await self._db.scalar(
            "SELECT opted_out FROM users WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )
        return bool(value)

    async def set_opted_out(
        self,
        chat_id: int,
        user_id: int,
        username: str,
        handle: str | None,
        opted_out: bool,
    ) -> None:
        """Upsert the flag: /forget must work even for a user never seen before."""
        now = iso_utc(datetime.now(UTC))
        await self._db.execute(
            """
            INSERT INTO users (chat_id, user_id, username, handle, opted_out, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (chat_id, user_id) DO UPDATE SET
                username = excluded.username,
                handle = excluded.handle,
                opted_out = excluded.opted_out
            """,
            (chat_id, user_id, username, handle, int(opted_out), now, now),
        )

    async def resolve(self, chat_id: int, needle: str) -> tuple[int, str] | None:
        """Find a member by handle or display name, case-insensitively.

        Comparison happens in Python: SQLite's ``lower()`` only folds ASCII, so
        "JOSÉ" would never match "josé".
        """
        target = needle.strip().lstrip("@").casefold()
        if not target:
            return None

        rows = await self._db.fetchall(
            "SELECT user_id, username, handle FROM users WHERE chat_id = ? ORDER BY last_seen DESC",
            (chat_id,),
        )
        for row in rows:
            handle = (row["handle"] or "").casefold()
            name = str(row["username"]).casefold()
            if target in {handle, name}:
                return int(row["user_id"]), str(row["username"])
        return None

    async def names(self, chat_id: int, user_ids: Sequence[int]) -> dict[int, str]:
        """Display names for ``user_ids``; unknown ids are simply missing."""
        if not user_ids:
            return {}
        placeholders = ", ".join("?" for _ in user_ids)
        rows = await self._db.fetchall(
            f"SELECT user_id, username FROM users WHERE chat_id = ? AND user_id IN ({placeholders})",
            (chat_id, *user_ids),
        )
        return {int(row["user_id"]): str(row["username"]) for row in rows}

    async def handles(self, chat_id: int) -> tuple[str, ...]:
        rows = await self._db.fetchall(
            """
            SELECT handle FROM users
            WHERE chat_id = ? AND handle IS NOT NULL AND handle <> ''
            ORDER BY username COLLATE NOCASE
            """,
            (chat_id,),
        )
        return tuple(f"@{row['handle']}" for row in rows)


class PrefsRepository:
    """Per-user switches, kept out of feature tables on purpose."""

    def __init__(self, db: Database) -> None:
        self._db = db

    async def get(self, chat_id: int, user_id: int, key: str) -> str | None:
        value = await self._db.scalar(
            "SELECT value FROM user_prefs WHERE chat_id = ? AND user_id = ? AND key = ?",
            (chat_id, user_id, key),
        )
        return None if value is None else str(value)

    async def set(
        self,
        chat_id: int,
        user_id: int,
        key: str,
        value: str,
        now: datetime,
    ) -> None:
        await self._db.execute(
            """
            INSERT INTO user_prefs (chat_id, user_id, key, value, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (chat_id, user_id, key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (chat_id, user_id, key, value, iso_utc(now)),
        )

    async def all_for_user(self, chat_id: int, user_id: int) -> dict[str, str]:
        rows = await self._db.fetchall(
            "SELECT key, value FROM user_prefs WHERE chat_id = ? AND user_id = ? ORDER BY key",
            (chat_id, user_id),
        )
        return {str(row["key"]): str(row["value"]) for row in rows}

    async def users_with(self, chat_id: int, key: str, value: str) -> frozenset[int]:
        """Members of ``chat_id`` whose ``key`` preference is exactly ``value``."""
        rows = await self._db.fetchall(
            "SELECT user_id FROM user_prefs WHERE chat_id = ? AND key = ? AND value = ?",
            (chat_id, key, value),
        )
        return frozenset(int(row["user_id"]) for row in rows)

    async def delete_user(self, chat_id: int, user_id: int) -> int:
        return await self._db.execute(
            "DELETE FROM user_prefs WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        )


class JobRunRepository:
    """Tracks scheduled reports from claim to delivery.

    A run is claimed before it is built and sent, then marked done only after
    the message actually left Telegram. A claim that never turns into a delivery
    (crash, restart) is reset at startup; a failed send is released immediately
    so the next attempt can retry it.
    """

    def __init__(self, db: Database) -> None:
        self._db = db

    async def try_acquire(self, job_name: str, run_date: date, now: datetime) -> bool:
        """Claim a run. Returns False if it is already claimed or delivered."""
        rowcount = await self._db.execute(
            """
            INSERT INTO job_runs (job_name, run_date, ran_at, state)
            VALUES (?, ?, ?, 'claimed')
            ON CONFLICT (job_name, run_date) DO NOTHING
            """,
            (
                job_name,
                run_date.isoformat(),
                iso_utc(now),
            ),
        )
        return rowcount > 0

    async def mark_done(self, job_name: str, run_date: date, now: datetime) -> None:
        """Record that the report was actually sent."""
        await self._db.execute(
            """
            UPDATE job_runs SET state = 'done', delivered_at = ?
            WHERE job_name = ? AND run_date = ?
            """,
            (
                iso_utc(now),
                job_name,
                run_date.isoformat(),
            ),
        )

    async def release(self, job_name: str, run_date: date) -> None:
        """Undo a claim when the report could not be delivered.

        Better a retry than a period silently marked as reported.
        """
        await self._db.execute(
            "DELETE FROM job_runs WHERE job_name = ? AND run_date = ?",
            (job_name, run_date.isoformat()),
        )

    async def reset_claims(self) -> int:
        """Drop every stale claim. Returns how many were removed.

        The bot is a single instance, so any ``claimed`` row at startup belongs
        to a process that died before it could mark the run done. Leaving it
        would make the report look in progress forever.
        """
        return await self._db.execute("DELETE FROM job_runs WHERE state = 'claimed'")

    async def last_run(self, job_name: str) -> date | None:
        """Latest *delivered* run date, ignoring claims."""
        value = await self._db.scalar(
            "SELECT MAX(run_date) FROM job_runs WHERE job_name = ? AND state = 'done'",
            (job_name,),
        )
        return None if value is None else date.fromisoformat(str(value))
