"""Persisted weekly roasts: one row per chat and week, written once."""

from __future__ import annotations

import logging
from datetime import date, datetime

from statisbot.db.connection import Database
from statisbot.domain.roasts import RoastSource, StoredRoast
from statisbot.domain.time import iso_utc

logger = logging.getLogger(__name__)


class RoastRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def save(
        self,
        chat_id: int,
        week_start: date,
        user_id: int,
        text: str,
        source: RoastSource,
        now: datetime,
    ) -> bool:
        """Insert the week's roast unless one exists. Returns whether it wrote."""
        inserted = await self._db.execute(
            """
            INSERT OR IGNORE INTO weekly_roasts (
                chat_id, week_start, user_id, text, source, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (chat_id, week_start.isoformat(), user_id, text, source.value, iso_utc(now)),
        )
        return inserted > 0

    async def for_week(self, chat_id: int, week_start: date) -> StoredRoast | None:
        row = await self._db.fetchone(
            """
            SELECT week_start, user_id, text, source
            FROM weekly_roasts
            WHERE chat_id = ? AND week_start = ?
            """,
            (chat_id, week_start.isoformat()),
        )
        if row is None:
            return None
        try:
            source = RoastSource(str(row["source"]))
        except ValueError:
            logger.warning("unknown roast source %r; treating it as canned", row["source"])
            source = RoastSource.CANNED
        return StoredRoast(
            week_start=date.fromisoformat(str(row["week_start"])),
            user_id=int(row["user_id"]),
            text=str(row["text"]),
            source=source,
        )

    async def previous_target(self, chat_id: int, before: date) -> int | None:
        """Who was roasted in the latest week before ``before``, if anyone."""
        value = await self._db.scalar(
            """
            SELECT user_id FROM weekly_roasts
            WHERE chat_id = ? AND week_start < ?
            ORDER BY week_start DESC
            LIMIT 1
            """,
            (chat_id, before.isoformat()),
        )
        return None if value is None else int(value)
