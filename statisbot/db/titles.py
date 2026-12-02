"""Persisted weekly titles.

A week is written once, in one transaction, and never recomputed. Names are
not stored: they are joined from ``users`` when the titles are read.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date, datetime

import aiosqlite

from statisbot.db.connection import Database
from statisbot.domain.time import iso_utc
from statisbot.domain.titles import TITLE_PRIORITY, StoredTitle, Title, TitleAward

logger = logging.getLogger(__name__)


class TitleRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def save_week(
        self,
        chat_id: int,
        week_start: date,
        awards: Sequence[TitleAward],
        *,
        rules_version: int,
        now: datetime,
    ) -> bool:
        """Persist a week's awards unless that week already has some.

        Returns whether anything was written. The existence check and the
        inserts share a transaction, so a concurrent /apodos and the weekly job
        cannot both write the week.
        """
        if not awards:
            return False
        async with self._db.transaction() as connection:
            cursor = await connection.execute(
                "SELECT 1 FROM weekly_titles WHERE chat_id = ? AND week_start = ? LIMIT 1",
                (chat_id, week_start.isoformat()),
            )
            if await cursor.fetchone() is not None:
                return False
            stamp = iso_utc(now)
            await connection.executemany(
                """
                INSERT INTO weekly_titles (
                    chat_id, week_start, title, user_id, value, rules_version, awarded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        chat_id,
                        week_start.isoformat(),
                        award.title.value,
                        award.user_id,
                        award.value,
                        rules_version,
                        stamp,
                    )
                    for award in awards
                ],
            )
        return True

    async def for_week(self, chat_id: int, week_start: date) -> tuple[StoredTitle, ...]:
        rows = await self._db.fetchall(
            """
            SELECT t.week_start, t.title, t.user_id, t.value, t.rules_version,
                   COALESCE(u.username, '') AS name
            FROM weekly_titles t
            LEFT JOIN users u ON u.chat_id = t.chat_id AND u.user_id = t.user_id
            WHERE t.chat_id = ? AND t.week_start = ?
            """,
            (chat_id, week_start.isoformat()),
        )
        return _ordered(rows)

    async def latest_week(self, chat_id: int) -> date | None:
        value = await self._db.scalar(
            "SELECT MAX(week_start) FROM weekly_titles WHERE chat_id = ?",
            (chat_id,),
        )
        return None if value is None else date.fromisoformat(str(value))


def _ordered(rows: Sequence[aiosqlite.Row]) -> tuple[StoredTitle, ...]:
    titles: list[StoredTitle] = []
    for row in rows:
        try:
            title = Title(str(row["title"]))
        except ValueError:
            # A title from a newer build: skip it rather than break /apodos.
            logger.warning("unknown weekly title %r; skipping", row["title"])
            continue
        titles.append(
            StoredTitle(
                week_start=date.fromisoformat(str(row["week_start"])),
                title=title,
                user_id=int(row["user_id"]),
                value=int(row["value"]),
                rules_version=int(row["rules_version"]),
                name=str(row["name"]),
            )
        )
    return tuple(sorted(titles, key=lambda item: TITLE_PRIORITY.index(item.title)))
