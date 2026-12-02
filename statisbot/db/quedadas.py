"""Persistence for /quedada.

Every state change is a guarded write, so the periodic job and the handlers
can race or replay after a restart without a second reminder, a vote on a
closed plan or a second final headcount:

* one open plan per chat is a partial unique index;
* an RSVP is inserted only while its plan is open and has not started;
* the reminder is claimed with ``reminded_at IS NULL``;
* closing flips ``status`` from ``open`` once, stores the final counts and
  deletes the RSVPs in the same transaction.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

import aiosqlite

from statisbot.db.connection import Database
from statisbot.domain.quedadas import Answer, Headcount, Quedada, Rsvp, Status
from statisbot.domain.time import iso_utc, parse_iso_utc

_COLUMNS = """
    id, chat_id, creator_user_id, place, starts_at, remind_at, reminded_at,
    message_id, status, going_count, maybe_count, no_count
"""


def _row_to_quedada(row: aiosqlite.Row) -> Quedada:
    status = Status(str(row["status"]))
    counts = None
    if row["going_count"] is not None:
        counts = {
            Answer.YES: int(row["going_count"]),
            Answer.MAYBE: int(row["maybe_count"] or 0),
            Answer.NO: int(row["no_count"] or 0),
        }
    return Quedada(
        id=int(row["id"]),
        chat_id=int(row["chat_id"]),
        creator_user_id=None if row["creator_user_id"] is None else int(row["creator_user_id"]),
        place=str(row["place"]),
        starts_at=parse_iso_utc(str(row["starts_at"])),
        remind_at=None if row["remind_at"] is None else parse_iso_utc(str(row["remind_at"])),
        reminded=row["reminded_at"] is not None,
        message_id=None if row["message_id"] is None else int(row["message_id"]),
        status=status,
        counts=counts,
    )


async def _rsvps(connection: aiosqlite.Connection, quedada_id: int) -> list[Rsvp]:
    cursor = await connection.execute(
        """
        SELECT user_id, answer FROM quedada_rsvps
        WHERE quedada_id = ? ORDER BY updated_at, user_id
        """,
        (quedada_id,),
    )
    return [
        Rsvp(int(row["user_id"]), Answer(str(row["answer"]))) for row in await cursor.fetchall()
    ]


class QuedadaRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def create(
        self,
        chat_id: int,
        creator_user_id: int,
        place: str,
        starts_at: datetime,
        remind_at: datetime | None,
        now: datetime,
    ) -> Quedada | None:
        """Open a plan. Returns None if the chat already has one open."""
        try:
            async with self._db.transaction() as connection:
                cursor = await connection.execute(
                    """
                    INSERT INTO quedadas (
                        chat_id, creator_user_id, place, starts_at, remind_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chat_id,
                        creator_user_id,
                        place,
                        iso_utc(starts_at),
                        None if remind_at is None else iso_utc(remind_at),
                        iso_utc(now),
                    ),
                )
                new_id = cursor.lastrowid
        except sqlite3.IntegrityError:
            return None
        if new_id is None:  # pragma: no cover - SQLite always sets it
            return None
        return await self.get(new_id)

    async def get(self, quedada_id: int) -> Quedada | None:
        row = await self._db.fetchone(
            f"SELECT {_COLUMNS} FROM quedadas WHERE id = ?",
            (quedada_id,),
        )
        return None if row is None else _row_to_quedada(row)

    async def active(self, chat_id: int) -> Quedada | None:
        row = await self._db.fetchone(
            f"SELECT {_COLUMNS} FROM quedadas WHERE chat_id = ? AND status = 'open'",
            (chat_id,),
        )
        return None if row is None else _row_to_quedada(row)

    async def set_message_id(self, quedada_id: int, message_id: int) -> None:
        await self._db.execute(
            "UPDATE quedadas SET message_id = ? WHERE id = ?",
            (message_id, quedada_id),
        )

    async def rsvp(
        self,
        quedada_id: int,
        chat_id: int,
        user_id: int,
        answer: Answer,
        now: datetime,
    ) -> bool:
        """Record or change an answer. False if the plan is closed or has started."""
        stamp = iso_utc(now)
        changed = await self._db.execute(
            """
            INSERT INTO quedada_rsvps (quedada_id, chat_id, user_id, answer, updated_at)
            SELECT id, chat_id, ?, ?, ? FROM quedadas
            WHERE id = ? AND chat_id = ? AND status = 'open' AND starts_at > ?
            ON CONFLICT (quedada_id, user_id) DO UPDATE SET
                answer = excluded.answer,
                updated_at = CASE
                    WHEN quedada_rsvps.answer = excluded.answer THEN quedada_rsvps.updated_at
                    ELSE excluded.updated_at
                END
            """,
            (user_id, answer.value, stamp, quedada_id, chat_id, stamp),
        )
        return changed > 0

    async def headcount(self, quedada_id: int) -> Headcount:
        async with self._db.reader() as connection:
            return Headcount.from_rsvps(await _rsvps(connection, quedada_id))

    async def due_reminders(self, now: datetime) -> list[Quedada]:
        """Open plans whose reminder time has come and that have not started."""
        stamp = iso_utc(now)
        rows = await self._db.fetchall(
            f"""
            SELECT {_COLUMNS} FROM quedadas
            WHERE status = 'open' AND reminded_at IS NULL
              AND remind_at IS NOT NULL AND remind_at <= ? AND starts_at > ?
            ORDER BY remind_at, id
            """,
            (stamp, stamp),
        )
        return [_row_to_quedada(row) for row in rows]

    async def claim_reminder(self, quedada_id: int, now: datetime) -> bool:
        """Take the reminder. Only one caller, ever, gets True for a plan."""
        changed = await self._db.execute(
            """
            UPDATE quedadas SET reminded_at = ?
            WHERE id = ? AND status = 'open' AND reminded_at IS NULL
            """,
            (iso_utc(now), quedada_id),
        )
        return changed > 0

    async def release_reminder(self, quedada_id: int) -> None:
        """Give a claimed reminder back after a failed send, for the next tick."""
        await self._db.execute(
            "UPDATE quedadas SET reminded_at = NULL WHERE id = ? AND status = 'open'",
            (quedada_id,),
        )

    async def started(self, now: datetime) -> list[Quedada]:
        """Open plans whose start has been reached: due for the final headcount."""
        rows = await self._db.fetchall(
            f"""
            SELECT {_COLUMNS} FROM quedadas
            WHERE status = 'open' AND starts_at <= ?
            ORDER BY starts_at, id
            """,
            (iso_utc(now),),
        )
        return [_row_to_quedada(row) for row in rows]

    async def close(
        self,
        quedada_id: int,
        status: Status,
        now: datetime,
    ) -> tuple[Quedada, Headcount] | None:
        """Close once: store the counts, delete every RSVP, return the final list.

        None if the plan was not open, so a second close (a click racing the
        job, a replay after a restart) announces nothing.
        """
        if status is Status.OPEN:
            raise ValueError("close needs a closed status")
        async with self._db.transaction() as connection:
            headcount = Headcount.from_rsvps(await _rsvps(connection, quedada_id))
            counts = headcount.counts()
            cursor = await connection.execute(
                """
                UPDATE quedadas
                SET status = ?, closed_at = ?, going_count = ?, maybe_count = ?, no_count = ?
                WHERE id = ? AND status = 'open'
                """,
                (
                    status.value,
                    iso_utc(now),
                    counts[Answer.YES],
                    counts[Answer.MAYBE],
                    counts[Answer.NO],
                    quedada_id,
                ),
            )
            if cursor.rowcount == 0:
                return None
            await connection.execute(
                "DELETE FROM quedada_rsvps WHERE quedada_id = ?",
                (quedada_id,),
            )
            cursor = await connection.execute(
                f"SELECT {_COLUMNS} FROM quedadas WHERE id = ?",
                (quedada_id,),
            )
            row = await cursor.fetchone()
        assert row is not None
        return _row_to_quedada(row), headcount
