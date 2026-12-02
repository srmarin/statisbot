"""Pure statistics.

Input: messages. Output: frozen dataclasses. No IO, no timezone conversion, no
formatting. Rendering lives elsewhere so the numbers can be tested in isolation.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, timedelta

from statisbot.domain.models import (
    DayStats,
    Message,
    RangeStats,
    UserCount,
)

HOURS_IN_DAY = 24
MEDALS = ("🥇", "🥈", "🥉")
CROWD = "👥"


def rank_icon(rank: int) -> str:
    """Icon for a one-based rank. Never raises, however many users there are."""
    if 1 <= rank <= len(MEDALS):
        return MEDALS[rank - 1]
    return CROWD


def visible(messages: Iterable[Message]) -> list[Message]:
    """Messages that count as conversation.

    Hidden rows and service messages are excluded here as well as at ingest, so
    a legacy row of kind ``OTHER`` cannot skew a report.
    """
    return [message for message in messages if message.visible and message.kind.storable]


def hour_histogram(messages: Iterable[Message]) -> tuple[int, ...]:
    counts = [0] * HOURS_IN_DAY
    for message in messages:
        counts[message.local_hour] += 1
    return tuple(counts)


def rank_users(messages: Iterable[Message]) -> tuple[UserCount, ...]:
    """Users ordered by message count, then by most recent activity.

    The username shown is the most recent one seen, not whichever row happened
    to come back first: people rename themselves.
    """
    counts: dict[int, int] = defaultdict(int)
    names: dict[int, str] = {}
    last_seen: dict[int, datetime] = {}

    for message in messages:
        counts[message.user_id] += 1
        previous = last_seen.get(message.user_id)
        if previous is None or message.ts_utc >= previous:
            names[message.user_id] = message.username
            last_seen[message.user_id] = message.ts_utc

    ordered = sorted(
        counts,
        key=lambda user_id: (-counts[user_id], names[user_id].casefold(), user_id),
    )
    return tuple(
        UserCount(
            user_id=user_id,
            username=names[user_id],
            count=counts[user_id],
            last_seen=last_seen[user_id],
        )
        for user_id in ordered
    )


def summarize_day(day: date, messages: Iterable[Message]) -> DayStats:
    """Statistics for one local day. Messages from other days are ignored."""
    of_day = [message for message in visible(messages) if message.local_date == day]
    return DayStats(
        day=day,
        total=len(of_day),
        per_hour=hour_histogram(of_day),
        per_user=rank_users(of_day),
        media=sum(1 for message in of_day if message.kind.is_media),
    )


def summarize_messages(
    messages: Iterable[Message],
    *,
    start: date,
    end: date,
) -> RangeStats:
    """Aggregate an arbitrary set of messages, without filtering by date."""
    items = visible(messages)

    per_day_counts: dict[date, int] = defaultdict(int)
    for message in items:
        per_day_counts[message.local_date] += 1

    per_day = tuple(
        (day, per_day_counts.get(day, 0))
        for day in (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    )

    return RangeStats(
        start=start,
        end=end,
        total=len(items),
        per_hour=hour_histogram(items),
        per_user=rank_users(items),
        per_day=per_day,
        media=sum(1 for message in items if message.kind.is_media),
    )


def summarize_range(start: date, end: date, messages: Iterable[Message]) -> RangeStats:
    """Aggregate over an inclusive range of local dates."""
    if end < start:
        raise ValueError("end cannot be before start")

    in_range = [message for message in messages if start <= message.local_date <= end]
    return summarize_messages(in_range, start=start, end=end)
