"""Wiring regressions.

The old bot registered a CallbackQueryHandler while polling with
``allowed_updates=message``, so every inline keyboard was dead on arrival.
"""

from __future__ import annotations

import pytest
from telegram import Update
from telegram.ext import CallbackQueryHandler, CommandHandler

from statisbot.bot import ALLOWED_UPDATES, build_application
from statisbot.config import Settings


def settings() -> Settings:
    return Settings(telegram={"bot_token": "123:abc", "allowed_chat_ids": {-1001190352220}})


def test_callback_queries_are_polled() -> None:
    assert Update.CALLBACK_QUERY in ALLOWED_UPDATES
    assert Update.EDITED_MESSAGE in ALLOWED_UPDATES


def test_application_registers_callbacks_and_commands() -> None:
    application = build_application(settings())
    handlers = [handler for group in application.handlers.values() for handler in group]

    assert any(isinstance(handler, CallbackQueryHandler) for handler in handlers)

    commands = {
        command
        for handler in handlers
        if isinstance(handler, CommandHandler)
        for command in handler.commands
    }
    assert {"stats", "semana", "resumen", "grafica", "top", "forget"} <= commands


def test_scheduled_reports_are_registered() -> None:
    application = build_application(settings())
    assert application.job_queue is not None
    names = {job.name for job in application.job_queue.jobs()}
    assert names == {"daily_digest", "weekly_digest"}


def test_missing_token_fails_with_an_explanation() -> None:
    with pytest.raises(RuntimeError, match="no bot token"):
        build_application(Settings())
