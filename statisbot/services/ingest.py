"""Turning Telegram objects into domain objects.

Duck-typed on purpose: the conversion is the part worth testing, and it should
not need a Telegram client or a running event loop to exercise.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from statisbot.domain.models import Message, MessageKind
from statisbot.domain.time import ChatClock


def detect_kind(message: Any) -> MessageKind:
    if getattr(message, "sticker", None) is not None:
        return MessageKind.STICKER
    if getattr(message, "animation", None) is not None:
        return MessageKind.GIF
    if getattr(message, "photo", None) is not None:
        return MessageKind.PHOTO
    if getattr(message, "video", None) is not None:
        return MessageKind.VIDEO
    if getattr(message, "video_note", None) is not None:
        return MessageKind.VIDEO
    if getattr(message, "voice", None) is not None:
        return MessageKind.VOICE
    if getattr(message, "audio", None) is not None:
        return MessageKind.VOICE
    if getattr(message, "document", None) is not None:
        return MessageKind.DOCUMENT
    if getattr(message, "text", None) or getattr(message, "caption", None):
        return MessageKind.TEXT
    return MessageKind.OTHER


def extract_text(message: Any) -> str | None:
    """Text, or the caption of a media message. Empty strings become None."""
    for attribute in ("text", "caption"):
        value = getattr(message, attribute, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def display_name(user: Any) -> str:
    full_name = getattr(user, "full_name", None)
    if isinstance(full_name, str) and full_name.strip():
        return full_name.strip()

    parts = [
        part
        for part in (getattr(user, "first_name", None), getattr(user, "last_name", None))
        if isinstance(part, str) and part.strip()
    ]
    return " ".join(parts) if parts else "Alguien"


def handle_of(user: Any) -> str | None:
    handle = getattr(user, "username", None)
    return handle.strip() if isinstance(handle, str) and handle.strip() else None


def _aware(value: datetime) -> datetime:
    # PTB hands us aware datetimes; if anything ever does not, assume UTC rather
    # than silently using the host timezone.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value


def to_message(chat_id: int, message: Any, clock: ChatClock) -> Message | None:
    """Build a domain message, or None for messages that have no author."""
    user = getattr(message, "from_user", None)
    if user is None:
        return None

    ts_utc = _aware(message.date)
    local_date, local_hour = clock.local_parts(ts_utc)

    reply_to_message = getattr(message, "reply_to_message", None)
    reply_to = getattr(reply_to_message, "message_id", None) if reply_to_message else None
    # PTB exposes Message.chat_id; fall back to the nested chat object and then
    # to the current chat, which is where pre-v6 replies were assumed to live.
    reply_to_chat_id = None
    if reply_to is not None:
        reply_to_chat_id = (
            getattr(reply_to_message, "chat_id", None)
            or getattr(getattr(reply_to_message, "chat", None), "id", None)
            or chat_id
        )

    return Message(
        chat_id=chat_id,
        message_id=int(message.message_id),
        user_id=int(user.id),
        username=display_name(user),
        handle=handle_of(user),
        ts_utc=ts_utc,
        local_date=local_date,
        local_hour=local_hour,
        kind=detect_kind(message),
        text=extract_text(message),
        reply_to=int(reply_to) if reply_to is not None else None,
        reply_to_chat_id=reply_to_chat_id,
    )
