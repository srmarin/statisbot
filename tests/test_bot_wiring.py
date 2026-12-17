"""Wiring regressions.

The old bot registered a CallbackQueryHandler while polling with
``allowed_updates=message``, so every inline keyboard was dead on arrival.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from telegram import Chat, Message, MessageEntity, Update, User
from telegram.ext import CallbackQueryHandler, CommandHandler

from statisbot.bot import ALLOWED_UPDATES, MESSAGE_FILTER, build_application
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
    assert {
        "stats",
        "semana",
        "resumen",
        "grafica",
        "top",
        "forget",
        "progreso",
        "rachas",
        "momento",
        "taldia",
        "wrapped",
        "apodos",
        "bromas",
        "duelo",
        "planta",
        "jardin",
        "misiones",
        "preguntas",
        "sorteo",
        "quedada",
        "recordatorio",
        "recordatorios",
        "mapa",
        "palabra",
        "monedas",
        "juicio",
        "juicios",
        "porra",
        "sobrevive",
        "perfil",
        "perfiles",
        "logs",
    } <= commands
    patterns = {
        handler.pattern.pattern
        for handler in handlers
        if isinstance(handler, CallbackQueryHandler) and handler.pattern is not None
    }
    assert {r"^qd:", r"^tr:", r"^pb:", r"^sv:"} <= patterns


def test_scheduled_jobs_are_registered() -> None:
    application = build_application(settings())
    assert application.job_queue is not None
    jobs = {job.name: job for job in application.job_queue.jobs()}
    assert set(jobs) == {
        "heartbeat",
        "daily_digest",
        "weekly_digest",
        "weekly_duel",
        "weekly_quests",
        "catalog",
        "retention",
        "backup",
        "daily_edition",
        "quedada_tick",
        "reminders_due",
        "trial_tick",
        "porra_tick",
        "coin_rewards",
        "survival_tick",
    }

    # The healthcheck allows 180s of silence; a minute between stamps leaves
    # room for two missed ticks before the container is declared unhealthy.
    assert jobs["heartbeat"].trigger.interval == timedelta(seconds=60)
    # Reminders are at most a minute late and a missed tick is caught by the next.
    assert jobs["quedada_tick"].trigger.interval == timedelta(seconds=60)
    # Reminders are delivered by a once-a-minute tick that reads the database.
    assert jobs["reminders_due"].trigger.interval == timedelta(seconds=60)

    # PTB/APScheduler map 0 to Sunday, so the weekly job must use 1 (Monday):
    # it fires at 00:00:05 on Monday for the Monday-Sunday week that just ended.
    weekly = str(jobs["weekly_digest"].trigger)
    assert "day_of_week='mon'" in weekly
    assert "hour='0'" in weekly
    assert "minute='0'" in weekly
    assert "second='5'" in weekly

    edition = str(jobs["daily_edition"].trigger)
    assert "hour='21'" in edition
    assert "minute='0'" in edition
    duel = str(jobs["weekly_duel"].trigger)
    assert "day_of_week='mon'" in duel
    assert "second='10'" in duel
    quests = str(jobs["weekly_quests"].trigger)
    assert "day_of_week='mon'" in quests
    assert "second='15'" in quests

    # Five seconds past midnight, so the previous day ends at 23:59:59.
    daily = str(jobs["daily_digest"].trigger)
    assert "hour='0'" in daily
    assert "minute='0'" in daily
    assert "second='5'" in daily


def test_updates_are_processed_concurrently() -> None:
    application = build_application(settings())
    assert application.concurrent_updates == 8


def test_lifecycle_hook_can_reach_the_handlers() -> None:
    application = build_application(settings())
    assert application.bot_data["handlers"].jobs is not None
    assert application.bot_data["context"] is not None


def test_service_messages_are_not_ingested() -> None:
    chat = Chat(id=-100, type="group")
    user = User(id=1, first_name="Ana", is_bot=False)

    def update_with(**kwargs):
        message = Message(
            message_id=1,
            date=datetime(2026, 6, 1, 10, tzinfo=UTC),
            chat=chat,
            from_user=user,
            **kwargs,
        )
        return Update(update_id=1, message=message)

    assert MESSAGE_FILTER.check_update(update_with(text="hola"))
    assert not MESSAGE_FILTER.check_update(update_with(new_chat_members=[user]))
    assert not MESSAGE_FILTER.check_update(
        update_with(
            text="/stats",
            entities=[MessageEntity(type=MessageEntity.BOT_COMMAND, offset=0, length=6)],
        )
    )


def test_missing_token_fails_with_an_explanation() -> None:
    with pytest.raises(RuntimeError, match="no bot token"):
        build_application(Settings())
