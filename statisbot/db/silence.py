"""When did a chat last say anything. Read-only, no table of its own.

Both the stored messages and the text-free activity ledger are asked: the
ledger outlives message retention, and messages cover a member whose
progression is off (the ledger skips them). Deleted messages still count: the
group *was* talking.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from statisbot.db.connection import Database
from statisbot.domain.time import iso_utc, parse_iso_utc


class LastMessageRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def last_message_at(self, chat_id: int, since: datetime) -> datetime | None:
        """Newest message instant at or after ``since``, or ``None``.

        ``since`` bounds the scan to the indexed recent past; a chat silent for
        longer than that has already had its nudge.
        """
        from_messages = await self._db.scalar(
            """
            SELECT MAX(ts_utc) FROM messages
            WHERE chat_id = ? AND local_date >= ? AND kind <> 'other'
            """,
            # local_date is within a day of the UTC date; the final ts_utc
            # check is what actually bounds the result.
            (chat_id, (since.date() - timedelta(days=1)).isoformat()),
        )
        from_ledger = await self._db.scalar(
            "SELECT MAX(ts_utc) FROM activity_events WHERE chat_id = ? AND ts_utc >= ?",
            (chat_id, iso_utc(since)),
        )
        found = [
            parse_iso_utc(str(value)) for value in (from_messages, from_ledger) if value is not None
        ]
        latest = max(found, default=None)
        return latest if latest is not None and latest >= since else None
