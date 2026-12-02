"""Read-only queries behind the hall of fame. There is no hall table.

The longest message is picked in SQL and only its length leaves the database:
the text itself is never selected.
"""

from __future__ import annotations

from datetime import date

from statisbot.db.connection import Database
from statisbot.domain.hall import HallMetric, HallRecord, LocalEvent
from statisbot.domain.models import MessageKind
from statisbot.domain.time import ChatClock, parse_iso_utc


class HallRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def events(self, chat_id: int, clock: ChatClock) -> tuple[LocalEvent, ...]:
        """The chat's whole ledger, chronological, localised with ``clock``."""
        rows = await self._db.fetchall(
            """
            SELECT user_id, message_id, ts_utc, kind FROM activity_events
            WHERE chat_id = ?
            ORDER BY ts_utc, message_id
            """,
            (chat_id,),
        )
        events: list[LocalEvent] = []
        for row in rows:
            instant = parse_iso_utc(str(row["ts_utc"]))
            local = instant.astimezone(clock.tz)
            try:
                kind = MessageKind(str(row["kind"]))
            except ValueError:
                kind = MessageKind.OTHER
            events.append(
                LocalEvent(
                    user_id=int(row["user_id"]),
                    message_id=int(row["message_id"]),
                    ts_utc=instant,
                    local_date=local.date(),
                    minute_of_day=local.hour * 60 + local.minute,
                    kind=kind,
                )
            )
        return tuple(events)

    async def excluded(self, chat_id: int) -> frozenset[int]:
        """Members who used /forget or /progreso off in this chat."""
        rows = await self._db.fetchall(
            """
            SELECT user_id FROM users WHERE chat_id = ? AND opted_out = 1
            UNION
            SELECT user_id FROM user_prefs
            WHERE chat_id = ? AND key = 'progression' AND value = 'off'
            """,
            (chat_id, chat_id),
        )
        return frozenset(int(row["user_id"]) for row in rows)

    async def longest_message(self, chat_id: int) -> HallRecord | None:
        """The longest message still stored that anyone could still quote.

        A message qualifies only while it is visible, unedited (padding it
        afterwards does not count), its author has not used /forget or
        /progreso off, and its ledger event still exists. The ledger join is
        what keeps a message from before /progreso off out after /progreso on.
        """
        row = await self._db.fetchone(
            """
            SELECT m.user_id, m.message_id, m.local_date, length(m.text) AS chars
            FROM messages m
            JOIN activity_events e
              ON e.chat_id = m.chat_id AND e.message_id = m.message_id
             AND e.user_id = m.user_id
            LEFT JOIN users u ON u.chat_id = m.chat_id AND u.user_id = m.user_id
            WHERE m.chat_id = ?
              AND m.deleted_at IS NULL
              AND m.revision = 0
              AND m.text IS NOT NULL
              AND length(trim(m.text)) > 0
              AND COALESCE(u.opted_out, 0) = 0
              AND NOT EXISTS (
                SELECT 1 FROM user_prefs p
                WHERE p.chat_id = m.chat_id AND p.user_id = m.user_id
                  AND p.key = 'progression' AND p.value = 'off'
              )
            ORDER BY chars DESC, m.ts_utc ASC, m.message_id ASC
            LIMIT 1
            """,
            (chat_id,),
        )
        if row is None:
            return None
        return HallRecord(
            metric=HallMetric.LONGEST_MESSAGE,
            user_id=int(row["user_id"]),
            value=int(row["chars"]),
            local_date=date.fromisoformat(str(row["local_date"])),
            message_id=int(row["message_id"]),
        )
