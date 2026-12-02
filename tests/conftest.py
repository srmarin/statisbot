"""Shared test fixtures."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from statisbot.db.connection import Database
from statisbot.db.repositories import MessageRepository
from statisbot.domain.models import Message, MessageKind
from statisbot.domain.time import ChatClock

MADRID = ChatClock("Europe/Madrid")


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep a developer's local config out of every test.

    ``Settings`` reads ``config.toml`` and ``.env`` relative to the working
    directory, so running from an empty directory is what makes the defaults
    the actual defaults.
    """
    monkeypatch.chdir(tmp_path)


@pytest.fixture
async def db(tmp_path) -> AsyncIterator[Database]:
    database = Database(tmp_path / "test.db", readers=2)
    await database.connect()
    try:
        yield database
    finally:
        await database.close()


@pytest.fixture
def repo(db: Database) -> MessageRepository:
    return MessageRepository(db)


def message(
    *,
    chat_id: int = -100,
    message_id: int = 1,
    user_id: int = 1,
    username: str = "pablo",
    handle: str | None = "pablo",
    ts_utc: datetime | None = None,
    kind: MessageKind = MessageKind.TEXT,
    text: str | None = "hola",
    reply_to: int | None = None,
    reply_to_chat_id: int | None = None,
    deleted_at: datetime | None = None,
    clock: ChatClock = MADRID,
) -> Message:
    """Build a Message with local fields derived from ts_utc, like ingest does."""
    instant = ts_utc or datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    local_date, local_hour = clock.local_parts(instant)
    return Message(
        chat_id=chat_id,
        message_id=message_id,
        user_id=user_id,
        username=username,
        handle=handle,
        ts_utc=instant,
        local_date=local_date,
        local_hour=local_hour,
        kind=kind,
        text=text,
        reply_to=reply_to,
        reply_to_chat_id=reply_to_chat_id,
        deleted_at=deleted_at,
    )


@pytest.fixture
def make_message():
    return message


@pytest.fixture
def day() -> date:
    return date(2026, 6, 1)
