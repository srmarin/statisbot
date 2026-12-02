"""Durable activity events and the rebuildable daily rollup.

The event table is append-only and text-free. The rollup is a cache: deleting
it and replaying the events must always produce the same rows. That is what
makes a timezone change safe after the original messages have been pruned.
"""

from __future__ import annotations

from datetime import date, datetime

import aiosqlite

from statisbot.db.connection import Database
from statisbot.domain.activity import (
    LATE_NIGHT_HOURS,
    Activity,
    ActivityEvent,
    MemberActivity,
    MemberDayActivity,
    response_bucket,
)
from statisbot.domain.models import Message, MessageKind
from statisbot.domain.time import ChatClock, iso_utc, parse_iso_utc

ACTIVITY_EVENTS_META = "activity_events_version"
ACTIVITY_ROLLUP_META = "activity_rollup_version"
ACTIVITY_EVENTS_VERSION = 1
ACTIVITY_ROLLUP_VERSION = 1

_INSERT_EVENT = """
INSERT INTO activity_events (
    chat_id, message_id, user_id, ts_utc, kind, reply_to, reply_to_chat_id,
    reply_to_user_id, response_seconds
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT (chat_id, message_id) DO NOTHING
"""

_SELECT_EVENT_COLUMNS = """
    chat_id, message_id, user_id, ts_utc, kind, reply_to, reply_to_chat_id,
    reply_to_user_id, response_seconds
"""

# The sender row counts messages, media, late-night and replies. first/last
# are only meaningful for a member's own messages, not for replies received.
_SENDER_SQL = """
INSERT INTO member_daily_activity (
    chat_id, user_id, local_date, messages, replies_given, media, late_night,
    first_ts_utc, last_ts_utc
) VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?)
ON CONFLICT (chat_id, user_id, local_date) DO UPDATE SET
    messages = member_daily_activity.messages + 1,
    replies_given = member_daily_activity.replies_given + excluded.replies_given,
    media = member_daily_activity.media + excluded.media,
    late_night = member_daily_activity.late_night + excluded.late_night,
    first_ts_utc = CASE
        WHEN member_daily_activity.first_ts_utc IS NULL THEN excluded.first_ts_utc
        WHEN excluded.first_ts_utc < member_daily_activity.first_ts_utc
            THEN excluded.first_ts_utc
        ELSE member_daily_activity.first_ts_utc
    END,
    last_ts_utc = CASE
        WHEN member_daily_activity.last_ts_utc IS NULL THEN excluded.last_ts_utc
        WHEN excluded.last_ts_utc > member_daily_activity.last_ts_utc
            THEN excluded.last_ts_utc
        ELSE member_daily_activity.last_ts_utc
    END
"""

_TARGET_SQL = """
INSERT INTO member_daily_activity (
    chat_id, user_id, local_date, replies_received, response_count,
    response_seconds, {bucket}
) VALUES (?, ?, ?, 1, 1, ?, 1)
ON CONFLICT (chat_id, user_id, local_date) DO UPDATE SET
    replies_received = member_daily_activity.replies_received + 1,
    response_count = member_daily_activity.response_count + 1,
    response_seconds = member_daily_activity.response_seconds + excluded.response_seconds,
    {bucket} = member_daily_activity.{bucket} + 1
"""

_BACKFILL_EVENTS_SQL = """
SELECT
    m.chat_id,
    m.message_id,
    m.user_id,
    m.ts_utc,
    m.kind,
    m.reply_to,
    CASE
        WHEN m.reply_to IS NULL THEN NULL
        ELSE COALESCE(m.reply_to_chat_id, m.chat_id)
    END AS reply_to_chat_id,
    CASE
        WHEN m.reply_to IS NULL THEN NULL
        WHEN m.reply_to_chat_id IS NOT NULL AND m.reply_to_chat_id <> m.chat_id
            THEN NULL
        ELSE t.user_id
    END AS target_user_id,
    t.ts_utc AS target_ts_utc
FROM messages m
LEFT JOIN messages t
    ON t.chat_id = COALESCE(m.reply_to_chat_id, m.chat_id)
   AND t.message_id = m.reply_to
   AND t.deleted_at IS NULL
WHERE m.deleted_at IS NULL
  AND m.kind <> 'other'
ORDER BY m.ts_utc
"""


class ActivityRepository:
    def __init__(self, db: Database) -> None:
        self._db = db

    # -- writes ------------------------------------------------------------

    async def record_message(
        self,
        connection: aiosqlite.Connection,
        message: Message,
    ) -> None:
        """Add one message to the ledger and rollup, exactly once.

        Called inside the message insert's transaction. If the event already
        exists (duplicate delivery or a prior backfill), the rollup is left
        alone so retries cannot double-count.
        """
        if not message.visible or not message.kind.storable:
            return
        if await _progression_opted_out(connection, message.chat_id, message.user_id):
            return

        target = await _resolve_target(connection, message)
        reply_to_user_id: int | None = None
        response_seconds: int | None = None
        if target is not None:
            target_user_id, target_ts = target
            target_chat = message.reply_to_chat_id or message.chat_id
            # A quote from another chat is a reply for the sender, but it must
            # not credit a member in a chat the reply does not belong to.
            if (
                target_chat == message.chat_id
                and target_user_id != message.user_id
                and not await _progression_opted_out(connection, message.chat_id, target_user_id)
            ):
                reply_to_user_id = target_user_id
                response_seconds = max(
                    0,
                    int((message.ts_utc - target_ts).total_seconds()),
                )

        event = ActivityEvent.from_message(
            message,
            reply_to_user_id=reply_to_user_id,
            response_seconds=response_seconds,
        )
        cursor = await connection.execute(_INSERT_EVENT, _event_params(event))
        if cursor.rowcount == 0:
            return
        await _apply_event(
            connection,
            event,
            local_date=message.local_date,
            local_hour=message.local_hour,
        )

    async def backfill_events(self) -> int:
        """Create events from messages that predate the ledger.

        Idempotent: the version key short-circuits a completed backfill, and
        every insert is guarded by the event primary key.
        """
        async with self._db.transaction() as connection:
            if await _meta(connection, ACTIVITY_EVENTS_META) == str(ACTIVITY_EVENTS_VERSION):
                return 0

            opted_out = await _opted_out_pairs(connection)
            cursor = await connection.execute(_BACKFILL_EVENTS_SQL)
            rows = await cursor.fetchall()
            inserted = 0
            for row in rows:
                chat_id = int(row["chat_id"])
                user_id = int(row["user_id"])
                if (chat_id, user_id) in opted_out:
                    continue

                target_user_id: int | None = None
                response_seconds: int | None = None
                raw_target = row["target_user_id"]
                if raw_target is not None:
                    candidate = int(raw_target)
                    if candidate != user_id and (chat_id, candidate) not in opted_out:
                        target_user_id = candidate
                        target_ts = row["target_ts_utc"]
                        if target_ts is not None:
                            delta = parse_iso_utc(str(row["ts_utc"])) - parse_iso_utc(
                                str(target_ts)
                            )
                            response_seconds = max(0, int(delta.total_seconds()))

                cursor = await connection.execute(
                    _INSERT_EVENT,
                    (
                        chat_id,
                        int(row["message_id"]),
                        user_id,
                        str(row["ts_utc"]),
                        str(row["kind"]),
                        row["reply_to"],
                        row["reply_to_chat_id"],
                        target_user_id,
                        response_seconds,
                    ),
                )
                inserted += max(0, cursor.rowcount)

            await _set_meta(connection, ACTIVITY_EVENTS_META, str(ACTIVITY_EVENTS_VERSION))
            return inserted

    async def rebuild(self, clock: ChatClock, chat_id: int | None = None) -> int:
        """Recompute the rollup from the event ledger.

        ``chat_id`` scopes a rebuild after a per-chat opt-out; omitting it
        rebuilds every chat, which is what /forget and startup need.
        """
        async with self._db.transaction() as connection:
            if chat_id is None:
                await connection.execute("DELETE FROM member_daily_activity")
                cursor = await connection.execute(
                    f"SELECT {_SELECT_EVENT_COLUMNS} FROM activity_events ORDER BY ts_utc"
                )
            else:
                await connection.execute(
                    "DELETE FROM member_daily_activity WHERE chat_id = ?",
                    (chat_id,),
                )
                cursor = await connection.execute(
                    f"SELECT {_SELECT_EVENT_COLUMNS} FROM activity_events "
                    "WHERE chat_id = ? ORDER BY ts_utc",
                    (chat_id,),
                )
            rows = list(await cursor.fetchall())
            for row in rows:
                event = _row_to_event(row)
                local_date, local_hour = clock.local_parts(event.ts_utc)
                await _apply_event(
                    connection,
                    event,
                    local_date=local_date,
                    local_hour=local_hour,
                )
            await _set_meta(connection, ACTIVITY_ROLLUP_META, str(ACTIVITY_ROLLUP_VERSION))
            return len(rows)

    async def ensure_ready(self, clock: ChatClock) -> None:
        """Backfill events and rebuild the rollup if either is stale."""
        inserted = await self.backfill_events()
        if inserted or await self.rollup_version() != ACTIVITY_ROLLUP_VERSION:
            await self.rebuild(clock)

    # -- reads -------------------------------------------------------------

    async def for_day(self, chat_id: int, day: date) -> tuple[MemberDayActivity, ...]:
        return await self.for_range(chat_id, day, day)

    async def for_range(
        self,
        chat_id: int,
        start: date,
        end: date,
    ) -> tuple[MemberDayActivity, ...]:
        rows = await self._db.fetchall(
            """
            SELECT chat_id, user_id, local_date, messages, replies_given,
                   replies_received, media, late_night, response_count,
                   response_seconds, rt_lt_1m, rt_lt_5m, rt_lt_15m, rt_lt_1h,
                   rt_lt_6h, rt_lt_24h, rt_gte_24h, first_ts_utc, last_ts_utc
            FROM member_daily_activity
            WHERE chat_id = ? AND local_date BETWEEN ? AND ?
            ORDER BY local_date, messages DESC, user_id
            """,
            (chat_id, start.isoformat(), end.isoformat()),
        )
        return tuple(_row_to_member_day(row) for row in rows)

    async def for_user(
        self,
        chat_id: int,
        user_id: int,
        start: date,
        end: date,
    ) -> tuple[MemberDayActivity, ...]:
        rows = await self._db.fetchall(
            """
            SELECT chat_id, user_id, local_date, messages, replies_given,
                   replies_received, media, late_night, response_count,
                   response_seconds, rt_lt_1m, rt_lt_5m, rt_lt_15m, rt_lt_1h,
                   rt_lt_6h, rt_lt_24h, rt_gte_24h, first_ts_utc, last_ts_utc
            FROM member_daily_activity
            WHERE chat_id = ? AND user_id = ? AND local_date BETWEEN ? AND ?
            ORDER BY local_date
            """,
            (chat_id, user_id, start.isoformat(), end.isoformat()),
        )
        return tuple(_row_to_member_day(row) for row in rows)

    async def totals_for_range(
        self,
        chat_id: int,
        start: date,
        end: date,
    ) -> tuple[MemberActivity, ...]:
        rows = await self._db.fetchall(
            """
            SELECT user_id,
                   SUM(messages) AS messages,
                   SUM(replies_given) AS replies_given,
                   SUM(replies_received) AS replies_received,
                   SUM(media) AS media,
                   SUM(late_night) AS late_night,
                   SUM(response_count) AS response_count,
                   SUM(response_seconds) AS response_seconds,
                   SUM(rt_lt_1m) AS rt_lt_1m,
                   SUM(rt_lt_5m) AS rt_lt_5m,
                   SUM(rt_lt_15m) AS rt_lt_15m,
                   SUM(rt_lt_1h) AS rt_lt_1h,
                   SUM(rt_lt_6h) AS rt_lt_6h,
                   SUM(rt_lt_24h) AS rt_lt_24h,
                   SUM(rt_gte_24h) AS rt_gte_24h,
                   MIN(first_ts_utc) AS first_ts_utc,
                   MAX(last_ts_utc) AS last_ts_utc
            FROM member_daily_activity
            WHERE chat_id = ? AND local_date BETWEEN ? AND ?
            GROUP BY user_id
            ORDER BY messages DESC, user_id
            """,
            (chat_id, start.isoformat(), end.isoformat()),
        )
        return tuple(
            MemberActivity(
                user_id=int(row["user_id"]),
                activity=_row_to_activity(row),
            )
            for row in rows
        )

    async def hour_counts(
        self,
        chat_id: int,
        start: date,
        end: date,
        clock: ChatClock,
        hours: frozenset[int],
    ) -> dict[tuple[int, date], int]:
        """Messages per ``(user_id, local_date)`` sent in the given local hours.

        The rollup has no per-hour counter, so this reads the ledger and
        localises ``ts_utc`` with the current clock. Like the rollup, it follows
        a timezone change and outlives message retention.
        """
        lower, _ = clock.day_bounds_utc(start)
        _, upper = clock.day_bounds_utc(end)
        rows = await self._db.fetchall(
            """
            SELECT user_id, ts_utc FROM activity_events
            WHERE chat_id = ? AND ts_utc >= ? AND ts_utc < ?
            """,
            (chat_id, iso_utc(lower), iso_utc(upper)),
        )
        counts: dict[tuple[int, date], int] = {}
        for row in rows:
            local_date, local_hour = clock.local_parts(parse_iso_utc(str(row["ts_utc"])))
            if local_hour not in hours or not start <= local_date <= end:
                continue
            key = (int(row["user_id"]), local_date)
            counts[key] = counts.get(key, 0) + 1
        return counts

    async def events_for_range(
        self,
        chat_id: int,
        start: date,
        end: date,
        clock: ChatClock,
    ) -> tuple[ActivityEvent, ...]:
        """Ledger events whose local date, under ``clock``, is in the range.

        Text-free and durable: used for per-hour, per-kind and reply-graph
        recaps that the daily rollup cannot answer.
        """
        lower, _ = clock.day_bounds_utc(start)
        _, upper = clock.day_bounds_utc(end)
        rows = await self._db.fetchall(
            f"""
            SELECT {_SELECT_EVENT_COLUMNS} FROM activity_events
            WHERE chat_id = ? AND ts_utc >= ? AND ts_utc < ?
            ORDER BY ts_utc
            """,
            (chat_id, iso_utc(lower), iso_utc(upper)),
        )
        events = (_row_to_event(row) for row in rows)
        return tuple(event for event in events if start <= clock.local_date(event.ts_utc) <= end)

    async def count_events(self, chat_id: int | None = None) -> int:
        if chat_id is None:
            value = await self._db.scalar("SELECT COUNT(*) FROM activity_events")
        else:
            value = await self._db.scalar(
                "SELECT COUNT(*) FROM activity_events WHERE chat_id = ?",
                (chat_id,),
            )
        return int(value or 0)

    async def rollup_version(self) -> int | None:
        value = await self._db.scalar(
            "SELECT value FROM app_meta WHERE key = ?",
            (ACTIVITY_ROLLUP_META,),
        )
        if value is None:
            return None
        try:
            return int(value)
        except ValueError:
            return None


async def _apply_event(
    connection: aiosqlite.Connection,
    event: ActivityEvent,
    *,
    local_date: date,
    local_hour: int,
) -> None:
    stamp = iso_utc(event.ts_utc)
    await connection.execute(
        _SENDER_SQL,
        (
            event.chat_id,
            event.user_id,
            local_date.isoformat(),
            int(event.reply_to_user_id is not None),
            int(event.kind.is_media),
            int(local_hour in LATE_NIGHT_HOURS),
            stamp,
            stamp,
        ),
    )
    if event.reply_to_user_id is None or event.response_seconds is None:
        return
    bucket = response_bucket(event.response_seconds)
    await connection.execute(
        _TARGET_SQL.format(bucket=bucket),
        (
            event.chat_id,
            event.reply_to_user_id,
            local_date.isoformat(),
            event.response_seconds,
        ),
    )


async def _progression_opted_out(
    connection: aiosqlite.Connection,
    chat_id: int,
    user_id: int,
) -> bool:
    cursor = await connection.execute(
        """
        SELECT value FROM user_prefs
        WHERE chat_id = ? AND user_id = ? AND key = 'progression'
        """,
        (chat_id, user_id),
    )
    row = await cursor.fetchone()
    return row is not None and str(row["value"]) == "off"


async def _resolve_target(
    connection: aiosqlite.Connection,
    message: Message,
) -> tuple[int, datetime] | None:
    if message.reply_to is None:
        return None
    target_chat = message.reply_to_chat_id or message.chat_id

    # The event ledger survives message retention, so it is the first place to
    # look. The messages fallback covers a reply arriving before the backfill.
    cursor = await connection.execute(
        "SELECT user_id, ts_utc FROM activity_events WHERE chat_id = ? AND message_id = ?",
        (target_chat, message.reply_to),
    )
    row = await cursor.fetchone()
    if row is None:
        cursor = await connection.execute(
            """
            SELECT user_id, ts_utc FROM messages
            WHERE chat_id = ? AND message_id = ? AND deleted_at IS NULL
            """,
            (target_chat, message.reply_to),
        )
        row = await cursor.fetchone()
    if row is None:
        return None
    return int(row["user_id"]), parse_iso_utc(str(row["ts_utc"]))


async def _opted_out_pairs(connection: aiosqlite.Connection) -> set[tuple[int, int]]:
    cursor = await connection.execute(
        "SELECT chat_id, user_id FROM user_prefs WHERE key = 'progression' AND value = 'off'"
    )
    rows = await cursor.fetchall()
    return {(int(row["chat_id"]), int(row["user_id"])) for row in rows}


async def _meta(connection: aiosqlite.Connection, key: str) -> str | None:
    cursor = await connection.execute("SELECT value FROM app_meta WHERE key = ?", (key,))
    row = await cursor.fetchone()
    return None if row is None else str(row["value"])


async def _set_meta(connection: aiosqlite.Connection, key: str, value: str) -> None:
    await connection.execute(
        """
        INSERT INTO app_meta (key, value) VALUES (?, ?)
        ON CONFLICT (key) DO UPDATE SET value = excluded.value
        """,
        (key, value),
    )


def _event_params(event: ActivityEvent) -> tuple[object, ...]:
    return (
        event.chat_id,
        event.message_id,
        event.user_id,
        iso_utc(event.ts_utc),
        event.kind.value,
        event.reply_to,
        event.reply_to_chat_id,
        event.reply_to_user_id,
        event.response_seconds,
    )


def _row_to_event(row: aiosqlite.Row) -> ActivityEvent:
    return ActivityEvent(
        chat_id=int(row["chat_id"]),
        message_id=int(row["message_id"]),
        user_id=int(row["user_id"]),
        ts_utc=parse_iso_utc(str(row["ts_utc"])),
        kind=MessageKind(str(row["kind"])),
        reply_to=row["reply_to"],
        reply_to_chat_id=row["reply_to_chat_id"],
        reply_to_user_id=row["reply_to_user_id"],
        response_seconds=row["response_seconds"],
    )


def _row_to_activity(row: aiosqlite.Row) -> Activity:
    return Activity(
        messages=int(row["messages"] or 0),
        replies_given=int(row["replies_given"] or 0),
        replies_received=int(row["replies_received"] or 0),
        media=int(row["media"] or 0),
        late_night=int(row["late_night"] or 0),
        response_count=int(row["response_count"] or 0),
        response_seconds=int(row["response_seconds"] or 0),
        rt_lt_1m=int(row["rt_lt_1m"] or 0),
        rt_lt_5m=int(row["rt_lt_5m"] or 0),
        rt_lt_15m=int(row["rt_lt_15m"] or 0),
        rt_lt_1h=int(row["rt_lt_1h"] or 0),
        rt_lt_6h=int(row["rt_lt_6h"] or 0),
        rt_lt_24h=int(row["rt_lt_24h"] or 0),
        rt_gte_24h=int(row["rt_gte_24h"] or 0),
        first_ts_utc=(
            None if row["first_ts_utc"] is None else parse_iso_utc(str(row["first_ts_utc"]))
        ),
        last_ts_utc=(
            None if row["last_ts_utc"] is None else parse_iso_utc(str(row["last_ts_utc"]))
        ),
    )


def _row_to_member_day(row: aiosqlite.Row) -> MemberDayActivity:
    return MemberDayActivity(
        chat_id=int(row["chat_id"]),
        user_id=int(row["user_id"]),
        local_date=date.fromisoformat(str(row["local_date"])),
        activity=_row_to_activity(row),
    )
