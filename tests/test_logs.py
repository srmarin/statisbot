"""/logs: admins only, by private message, and never a secret."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from telegram.error import Forbidden

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.handlers.admin import AdminHandlers
from statisbot.logging_setup import RecentLogs, configure_logging, recent_logs

CHAT_ID, ADMIN, OTHER = -100, 99, 1
TOKEN = "123456:SECRET"


@pytest.fixture
def logs(monkeypatch: pytest.MonkeyPatch) -> Iterator[RecentLogs]:
    buffer = RecentLogs()
    buffer.redact([TOKEN, ""])
    monkeypatch.setattr("statisbot.handlers.admin.recent_logs", buffer)
    logger = logging.getLogger("statisbot.services.llm")
    logger.addHandler(buffer)
    previous = logger.level
    logger.setLevel(logging.INFO)
    yield buffer
    logger.removeHandler(buffer)
    logger.setLevel(previous)


class FakeBot:
    def __init__(self, *, blocked: bool = False) -> None:
        self.sent: list[tuple[int, str]] = []
        self.blocked = blocked

    async def send_message(self, *, chat_id: int, text: str, **kwargs: Any) -> None:
        if self.blocked:
            raise Forbidden("bot can't initiate conversation with a user")
        self.sent.append((chat_id, text))


async def ask(
    db: Any, tmp_path: Path, user_id: int, *args: str, private: bool = False, blocked: bool = False
) -> tuple[list[str], list[tuple[int, str]]]:
    settings = Settings(
        telegram={"bot_token": TOKEN, "allowed_chat_ids": {CHAT_ID}, "admin_user_ids": {ADMIN}},
        app={"db_path": tmp_path / "live.db"},
    )
    replies: list[str] = []

    async def reply_text(text: str, **kwargs: Any) -> None:
        replies.append(text)

    chat = SimpleNamespace(
        id=user_id if private else CHAT_ID, type="private" if private else "supergroup"
    )
    update = SimpleNamespace(
        effective_chat=chat,
        effective_user=SimpleNamespace(id=user_id),
        effective_message=SimpleNamespace(reply_text=reply_text),
    )
    bot = FakeBot(blocked=blocked)
    handlers = AdminHandlers(AppContext.build(settings, db=db))
    await handlers.logs(update, SimpleNamespace(args=list(args), bot=bot))  # type: ignore[arg-type]
    return replies, bot.sent


async def test_an_admin_gets_redacted_errors_in_private(
    db: Any, tmp_path: Path, logs: RecentLogs
) -> None:
    logger = logging.getLogger("statisbot.services.llm")
    logger.info("llm ok")
    try:
        raise RuntimeError(f"401 <bad> https://api/bot{TOKEN}/x")
    except RuntimeError:
        logger.exception("call failed")

    replies, sent = await ask(db, tmp_path, ADMIN)
    assert replies == ["📬 Te los he mandado por privado."]
    [(chat_id, text)] = sent
    assert chat_id == ADMIN
    assert "services.llm: call failed | RuntimeError: 401 &lt;bad&gt;" in text
    assert "SECRET" not in text and "llm ok" not in text

    _, everything = await ask(db, tmp_path, ADMIN, "todo", private=True)
    assert "llm ok" in everything[0][1]
    _, last = await ask(db, tmp_path, ADMIN, "1", "todo", private=True)
    assert "llm ok" not in last[0][1]


async def test_nobody_else_gets_anything(db: Any, tmp_path: Path, logs: RecentLogs) -> None:
    replies, sent = await ask(db, tmp_path, OTHER)
    assert "solo para administradores" in replies[0] and sent == []
    assert await ask(db, tmp_path, OTHER, private=True) == ([], [])


async def test_an_admin_who_never_opened_the_chat_is_told_how(
    db: Any, tmp_path: Path, logs: RecentLogs
) -> None:
    replies, _ = await ask(db, tmp_path, ADMIN, blocked=True)
    assert "pulsa Iniciar" in replies[0]


async def test_empty_and_bounded(db: Any, tmp_path: Path) -> None:
    buffer = RecentLogs(capacity=3)
    for index in range(5):
        buffer.emit(logging.LogRecord("x", logging.ERROR, "", 0, "n%s", (index,), None))
    assert [line.text for line in buffer.recent(10)] == ["n2", "n3", "n4"]


async def test_normal_activity_never_pushes_out_an_error() -> None:
    buffer = RecentLogs(capacity=3)
    buffer.emit(logging.LogRecord("x", logging.ERROR, "", 0, "boom", (), None))
    for index in range(50):
        buffer.emit(logging.LogRecord("x", logging.INFO, "", 0, "tick%s", (index,), None))
    assert [line.text for line in buffer.recent(10)] == ["boom"]
    everything = [line.text for line in buffer.recent(10, level=logging.INFO)]
    assert everything == ["boom", "tick47", "tick48", "tick49"]


def test_scheduler_chatter_is_silenced_but_not_its_warnings() -> None:
    configure_logging("INFO")
    try:
        for name in ("apscheduler.executors.default", "apscheduler.scheduler", "httpx2"):
            assert not logging.getLogger(name).isEnabledFor(logging.INFO)
            assert logging.getLogger(name).isEnabledFor(logging.WARNING)
    finally:
        logging.getLogger().removeHandler(recent_logs)
