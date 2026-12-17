"""/logs: admins only, by private message, and never a secret."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from telegram import Chat, Message, MessageEntity, Update, User
from telegram.error import Forbidden
from telegram.ext import CommandHandler

from statisbot.bot import build_application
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
    username = "statis_bot"

    def __init__(self, *, blocked: bool = False) -> None:
        self.sent: list[tuple[int, str]] = []
        self.blocked = blocked

    async def send_message(self, *, chat_id: int, text: str, **kwargs: Any) -> None:
        if self.blocked:
            raise Forbidden("bot can't initiate conversation with a user")
        self.sent.append((chat_id, text))


async def ask(
    db: Any,
    tmp_path: Path,
    user_id: int,
    *args: str,
    private: bool = False,
    blocked: bool = False,
    command: str = "logs",
    urls: list[str] | None = None,
) -> tuple[list[str], list[tuple[int, str]]]:
    settings = Settings(
        telegram={"bot_token": TOKEN, "allowed_chat_ids": {CHAT_ID}, "admin_user_ids": {ADMIN}},
        app={"db_path": tmp_path / "live.db"},
    )
    replies: list[str] = []

    async def reply_text(text: str, **kwargs: Any) -> None:
        replies.append(text)
        if urls is not None and (markup := kwargs.get("reply_markup")):
            urls.extend(button.url for row in markup.inline_keyboard for button in row)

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
    await getattr(handlers, command)(update, SimpleNamespace(args=list(args), bot=bot))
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


async def test_an_admin_the_bot_cannot_write_to_gets_a_button(
    db: Any, tmp_path: Path, logs: RecentLogs
) -> None:
    logging.getLogger("statisbot.services.llm").error("boom")
    urls: list[str] = []
    [reply], sent = await ask(db, tmp_path, ADMIN, blocked=True, urls=urls)
    assert urls == ["https://t.me/statis_bot?start=logs"]
    # Both reasons for a Forbidden are covered, and no log line leaks.
    assert "Iniciar" in reply and "bloqueado" in reply
    assert "boom" not in reply and sent == []


async def test_private_start_sends_the_logs_or_says_hello(
    db: Any, tmp_path: Path, logs: RecentLogs
) -> None:
    logging.getLogger("statisbot.services.llm").error("boom")
    replies, sent = await ask(db, tmp_path, ADMIN, "logs", private=True, command="start")
    assert replies == []
    [(chat_id, text)] = sent
    assert chat_id == ADMIN and "boom" in text

    replies, sent = await ask(db, tmp_path, ADMIN, private=True, command="start")
    assert "/logs" in replies[0] and sent == []

    for args in ([], ["logs"]):
        result = await ask(db, tmp_path, OTHER, *args, private=True, command="start")
        assert result == ([], [])


def test_only_an_admins_private_start_reaches_the_admin_handler(tmp_path: Path) -> None:
    application = build_application(
        Settings(
            telegram={"bot_token": TOKEN, "allowed_chat_ids": {CHAT_ID}, "admin_user_ids": {ADMIN}},
            app={"db_path": tmp_path / "live.db"},
        )
    )
    handlers = application.bot_data["handlers"]
    starts = [
        handler
        for handler in application.handlers[0]
        if isinstance(handler, CommandHandler) and "start" in handler.commands
    ]

    def route(user_id: int, chat: Chat) -> Any:
        message = Message(
            message_id=1,
            date=datetime(2026, 6, 1, 10, tzinfo=UTC),
            chat=chat,
            from_user=User(id=user_id, first_name="Ana", is_bot=False),
            text="/start logs",
            entities=[MessageEntity(type=MessageEntity.BOT_COMMAND, offset=0, length=6)],
        )
        message.set_bot(FakeBot())  # type: ignore[arg-type]
        update = Update(update_id=1, message=message)
        return next(h.callback for h in starts if h.check_update(update))

    assert route(ADMIN, Chat(id=ADMIN, type="private")) == handlers.admin.start
    assert route(OTHER, Chat(id=OTHER, type="private")) == handlers.misc.start
    assert route(ADMIN, Chat(id=CHAT_ID, type="supergroup")) == handlers.misc.start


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
