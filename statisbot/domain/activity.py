"""Activity aggregates and the event shape they are rebuilt from.

Everything here is pure: no SQL, no clock, no formatting. The rollup is
additive, so a range can be merged from daily rows without revisiting events.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from statisbot.domain.models import Message, MessageKind

# A message sent before 06:00 local counts as late-night activity. The window
# is deliberately a constant, not a magic number at the call site.
LATE_NIGHT_HOURS = frozenset(range(0, 6))

# Additive response-time distribution. A median merged from daily rows is
# approximate at bucket resolution; exact percentiles would need reply events,
# which is a deliberate non-goal for the rollup.
RESPONSE_BUCKETS: tuple[tuple[str, int | None], ...] = (
    ("rt_lt_1m", 60),
    ("rt_lt_5m", 300),
    ("rt_lt_15m", 900),
    ("rt_lt_1h", 3_600),
    ("rt_lt_6h", 21_600),
    ("rt_lt_24h", 86_400),
    ("rt_gte_24h", None),
)

RESPONSE_BUCKET_KEYS: tuple[str, ...] = tuple(key for key, _ in RESPONSE_BUCKETS)


def response_bucket(seconds: int) -> str:
    """Bucket key for a non-negative response time in seconds."""
    value = max(0, seconds)
    for key, upper in RESPONSE_BUCKETS:
        if upper is None or value < upper:
            return key
    return RESPONSE_BUCKETS[-1][0]


@dataclass(frozen=True, slots=True)
class ActivityEvent:
    """One text-free fact from the durable activity ledger."""

    chat_id: int
    message_id: int
    user_id: int
    ts_utc: datetime
    kind: MessageKind
    reply_to: int | None = None
    reply_to_chat_id: int | None = None
    reply_to_user_id: int | None = None
    response_seconds: int | None = None

    @classmethod
    def from_message(
        cls,
        message: Message,
        *,
        reply_to_user_id: int | None,
        response_seconds: int | None,
    ) -> ActivityEvent:
        return cls(
            chat_id=message.chat_id,
            message_id=message.message_id,
            user_id=message.user_id,
            ts_utc=message.ts_utc,
            kind=message.kind,
            reply_to=message.reply_to,
            reply_to_chat_id=message.reply_to_chat_id,
            reply_to_user_id=reply_to_user_id,
            response_seconds=response_seconds,
        )


@dataclass(frozen=True, slots=True)
class Activity:
    """Additive counters for one member, one day, or any merge of those."""

    messages: int = 0
    replies_given: int = 0
    replies_received: int = 0
    media: int = 0
    late_night: int = 0
    response_count: int = 0
    response_seconds: int = 0
    rt_lt_1m: int = 0
    rt_lt_5m: int = 0
    rt_lt_15m: int = 0
    rt_lt_1h: int = 0
    rt_lt_6h: int = 0
    rt_lt_24h: int = 0
    rt_gte_24h: int = 0
    first_ts_utc: datetime | None = None
    last_ts_utc: datetime | None = None

    def merge(self, other: Activity) -> Activity:
        return Activity(
            messages=self.messages + other.messages,
            replies_given=self.replies_given + other.replies_given,
            replies_received=self.replies_received + other.replies_received,
            media=self.media + other.media,
            late_night=self.late_night + other.late_night,
            response_count=self.response_count + other.response_count,
            response_seconds=self.response_seconds + other.response_seconds,
            rt_lt_1m=self.rt_lt_1m + other.rt_lt_1m,
            rt_lt_5m=self.rt_lt_5m + other.rt_lt_5m,
            rt_lt_15m=self.rt_lt_15m + other.rt_lt_15m,
            rt_lt_1h=self.rt_lt_1h + other.rt_lt_1h,
            rt_lt_6h=self.rt_lt_6h + other.rt_lt_6h,
            rt_lt_24h=self.rt_lt_24h + other.rt_lt_24h,
            rt_gte_24h=self.rt_gte_24h + other.rt_gte_24h,
            first_ts_utc=_min_instant(self.first_ts_utc, other.first_ts_utc),
            last_ts_utc=_max_instant(self.last_ts_utc, other.last_ts_utc),
        )

    @property
    def bucket_counts(self) -> dict[str, int]:
        return {key: getattr(self, key) for key in RESPONSE_BUCKET_KEYS}

    @property
    def mean_response_seconds(self) -> float | None:
        if self.response_count == 0:
            return None
        return self.response_seconds / self.response_count

    @property
    def median_response_seconds(self) -> int | None:
        """Approximate median, reported as the upper edge of its bucket.

        The daily rollup stores counts per bucket, not individual samples, so
        this is the best a mergeable model can do without a reply-event table.
        """
        if self.response_count == 0:
            return None
        target = self.response_count / 2
        cumulative = 0
        for key, upper in RESPONSE_BUCKETS:
            cumulative += getattr(self, key)
            if cumulative >= target:
                return 86_400 if upper is None else upper
        return 86_400


@dataclass(frozen=True, slots=True)
class MemberDayActivity:
    chat_id: int
    user_id: int
    local_date: date
    activity: Activity


@dataclass(frozen=True, slots=True)
class MemberActivity:
    user_id: int
    activity: Activity


def _min_instant(left: datetime | None, right: datetime | None) -> datetime | None:
    if left is None:
        return right
    if right is None:
        return left
    return min(left, right)


def _max_instant(left: datetime | None, right: datetime | None) -> datetime | None:
    if left is None:
        return right
    if right is None:
        return left
    return max(left, right)
