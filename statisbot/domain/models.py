"""Domain models.

Nothing in this module imports Telegram, SQLite or HTTP. That is deliberate: the
statistics can be tested with plain objects and a clock.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum


class MessageKind(StrEnum):
    TEXT = "text"
    STICKER = "sticker"
    GIF = "gif"
    PHOTO = "photo"
    VIDEO = "video"
    VOICE = "voice"
    DOCUMENT = "document"
    OTHER = "other"

    @property
    def is_media(self) -> bool:
        """True only for kinds that are actually media.

        ``OTHER`` is deliberately excluded: service messages (joins, pins,
        titles) must not inflate the multimedia count.
        """
        return self in _MEDIA_KINDS

    @property
    def storable(self) -> bool:
        """Whether this kind is worth storing at all."""
        return self is not MessageKind.OTHER


_MEDIA_KINDS = frozenset(
    {
        MessageKind.STICKER,
        MessageKind.GIF,
        MessageKind.PHOTO,
        MessageKind.VIDEO,
        MessageKind.VOICE,
        MessageKind.DOCUMENT,
    }
)


@dataclass(frozen=True, slots=True)
class Message:
    """A single message as stored.

    ``ts_utc`` is authoritative and always timezone-aware. ``local_date`` and
    ``local_hour`` are derived once, at ingest, in the chat's timezone. Queries
    and statistics use the local columns only, which is what keeps DST out of
    every call site.
    """

    chat_id: int
    message_id: int
    user_id: int
    username: str
    ts_utc: datetime
    local_date: date
    local_hour: int
    kind: MessageKind = MessageKind.TEXT
    text: str | None = None
    handle: str | None = None
    reply_to: int | None = None
    # Telegram can quote a message from another chat. Joining only on
    # message_id would then credit a same-numbered message in the current chat,
    # so the target's chat id is part of the reply identity.
    reply_to_chat_id: int | None = None
    revision: int = 0
    deleted_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.ts_utc.tzinfo is None or self.ts_utc.utcoffset() is None:
            raise ValueError("ts_utc must be timezone-aware")
        if not 0 <= self.local_hour <= 23:
            raise ValueError(f"local_hour out of range: {self.local_hour}")
        if self.revision < 0:
            raise ValueError("revision cannot be negative")
        if self.reply_to is not None and self.reply_to_chat_id is None:
            # Replies stored before this column existed were same-chat. Making
            # that explicit keeps every join on (chat, message) valid.
            object.__setattr__(self, "reply_to_chat_id", self.chat_id)

    @property
    def visible(self) -> bool:
        return self.deleted_at is None


@dataclass(frozen=True, slots=True)
class IngestResult:
    """Outcome of one ingest batch: how much was offered and how much was new."""

    attempted: int
    inserted: int

    @property
    def duplicates(self) -> int:
        return self.attempted - self.inserted


@dataclass(frozen=True, slots=True)
class UserCount:
    user_id: int
    username: str
    count: int
    last_seen: datetime


@dataclass(frozen=True, slots=True)
class DayStats:
    day: date
    total: int
    per_hour: tuple[int, ...]
    per_user: tuple[UserCount, ...]
    media: int

    @property
    def unique_users(self) -> int:
        return len(self.per_user)

    @property
    def top_user(self) -> UserCount | None:
        return self.per_user[0] if self.per_user else None

    @property
    def busiest_hour(self) -> int | None:
        if self.total == 0:
            return None
        return max(range(24), key=lambda hour: (self.per_hour[hour], -hour))

    @property
    def busiest_hour_count(self) -> int:
        hour = self.busiest_hour
        return 0 if hour is None else self.per_hour[hour]

    @property
    def messages_per_hour(self) -> float:
        active = sum(1 for count in self.per_hour if count)
        return self.total / active if active else 0.0


@dataclass(frozen=True, slots=True)
class RangeStats:
    """Aggregate over several local days, used by the weekly report."""

    start: date
    end: date
    total: int
    per_hour: tuple[int, ...]
    per_user: tuple[UserCount, ...]
    per_day: tuple[tuple[date, int], ...]
    media: int

    @property
    def unique_users(self) -> int:
        return len(self.per_user)

    @property
    def top_user(self) -> UserCount | None:
        return self.per_user[0] if self.per_user else None

    @property
    def busiest_day(self) -> tuple[date, int] | None:
        if not self.per_day:
            return None
        return max(self.per_day, key=lambda item: (item[1], -item[0].toordinal()))
