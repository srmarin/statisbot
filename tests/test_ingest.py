"""Telegram object conversion, without a Telegram client."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

from statisbot.domain.models import MessageKind
from statisbot.domain.time import ChatClock
from statisbot.services.ingest import (
    detect_kind,
    display_name,
    extract_text,
    handle_of,
    to_message,
)

MADRID = ChatClock("Europe/Madrid")


def user(**overrides) -> SimpleNamespace:
    base = {
        "id": 42,
        "full_name": "Pablo",
        "first_name": "Pablo",
        "last_name": None,
        "username": "pablo",
    }
    return SimpleNamespace(**{**base, **overrides})


def telegram_message(**overrides):
    base = {
        "message_id": 10,
        "from_user": user(),
        "date": datetime(2026, 6, 1, 10, 0, tzinfo=UTC),
        "text": None,
        "caption": None,
        "sticker": None,
        "animation": None,
        "photo": None,
        "video": None,
        "video_note": None,
        "voice": None,
        "audio": None,
        "document": None,
        "reply_to_message": None,
    }
    return SimpleNamespace(**{**base, **overrides})


def test_detects_media_kinds() -> None:
    assert detect_kind(telegram_message(sticker=object())) is MessageKind.STICKER
    assert detect_kind(telegram_message(animation=object())) is MessageKind.GIF
    assert detect_kind(telegram_message(photo=[object()])) is MessageKind.PHOTO
    assert detect_kind(telegram_message(video=object())) is MessageKind.VIDEO
    assert detect_kind(telegram_message(video_note=object())) is MessageKind.VIDEO
    assert detect_kind(telegram_message(voice=object())) is MessageKind.VOICE
    assert detect_kind(telegram_message(audio=object())) is MessageKind.VOICE
    assert detect_kind(telegram_message(document=object())) is MessageKind.DOCUMENT
    assert detect_kind(telegram_message(text="hola")) is MessageKind.TEXT
    assert detect_kind(telegram_message(caption="pie de foto")) is MessageKind.TEXT
    assert detect_kind(telegram_message()) is MessageKind.OTHER


def test_extract_text_prefers_text_then_caption() -> None:
    assert extract_text(telegram_message(text="hola")) == "hola"
    assert extract_text(telegram_message(caption="pie")) == "pie"
    assert extract_text(telegram_message(text="  ")) is None
    assert extract_text(telegram_message()) is None


def test_display_name_falls_back_gracefully() -> None:
    assert display_name(user()) == "Pablo"
    assert (
        display_name(SimpleNamespace(full_name=None, first_name="Ana", last_name="Ruiz"))
        == "Ana Ruiz"
    )
    assert (
        display_name(SimpleNamespace(full_name=None, first_name=None, last_name=None)) == "Alguien"
    )


def test_handle_is_optional() -> None:
    assert handle_of(user()) == "pablo"
    assert handle_of(user(username=None)) is None
    assert handle_of(user(username="   ")) is None


def test_to_message_derives_local_parts() -> None:
    # 20:30 UTC in June is 22:30 in Madrid.
    message = to_message(
        -100,
        telegram_message(date=datetime(2026, 6, 1, 20, 30, tzinfo=UTC), text="hola"),
        MADRID,
    )
    assert message is not None
    assert message.local_hour == 22
    assert message.local_date.isoformat() == "2026-06-01"
    assert message.kind is MessageKind.TEXT
    assert message.text == "hola"
    assert message.handle == "pablo"


def test_to_message_survives_a_message_from_the_future() -> None:
    # Boundary of the local day: 22:30 UTC is 00:30 the next day in Madrid.
    message = to_message(
        -100, telegram_message(date=datetime(2026, 6, 1, 22, 30, tzinfo=UTC)), MADRID
    )
    assert message is not None
    assert message.local_date.isoformat() == "2026-06-02"
    assert message.local_hour == 0


def test_to_message_rejects_authorless_messages() -> None:
    assert to_message(-100, telegram_message(from_user=None), MADRID) is None


def test_to_message_keeps_reply_link() -> None:
    reply = SimpleNamespace(message_id=3)
    message = to_message(-100, telegram_message(reply_to_message=reply), MADRID)
    assert message is not None
    assert message.reply_to == 3
    # No chat on the target means the current chat, which is how pre-v6 rows
    # were implicitly treated.
    assert message.reply_to_chat_id == -100


def test_to_message_keeps_the_reply_target_chat() -> None:
    reply = SimpleNamespace(message_id=3, chat_id=-200)
    message = to_message(-100, telegram_message(reply_to_message=reply), MADRID)
    assert message is not None
    assert message.reply_to == 3
    assert message.reply_to_chat_id == -200
