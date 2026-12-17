"""Telegram wiring.

The application object is assembled once. Dependencies are constructed in
:class:`AppContext` and injected into handlers, so nothing reaches into
``bot_data`` at request time; it only carries the context for the lifecycle
hooks.

``ALLOWED_UPDATES`` includes ``callback_query``. Without it every inline
keyboard would be silently dead, which is exactly what happened before.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import time as dt_time
from typing import Any
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    Defaults,
    MessageHandler,
    filters,
)

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.handlers import Handlers, build_handlers
from statisbot.handlers.bits import silence_chat_ids
from statisbot.handlers.porras import CALLBACK_PATTERN as PORRA_CALLBACK_PATTERN
from statisbot.handlers.quedadas import CALLBACK_PATTERN as QUEDADA_CALLBACK_PATTERN
from statisbot.handlers.survival import CALLBACK_PATTERN as SURVIVAL_CALLBACK_PATTERN
from statisbot.handlers.trials import CALLBACK_PATTERN as TRIAL_CALLBACK_PATTERN
from statisbot.health import write_heartbeat
from statisbot.services.editions import EDITION_HOUR

logger = logging.getLogger(__name__)

# PTB's Application carries six type parameters; spelling them all out buys
# nothing here and breaks on library upgrades.
TelegramApp = Application[Any, Any, Any, Any, Any, Any]

ALLOWED_UPDATES = [Update.MESSAGE, Update.EDITED_MESSAGE, Update.CALLBACK_QUERY]

# Commands are handled by CommandHandler, and status updates (joins, pins,
# title changes) are not conversation. The ingester also rejects kind=OTHER.
MESSAGE_FILTER = filters.UpdateType.MESSAGE & ~filters.COMMAND & ~filters.StatusUpdate.ALL

# A plan for /sobrevive is an ordinary reply. Its handler runs in a group of its
# own, after ingest, because PTB stops at the first match within a group.
PLAN_FILTER = filters.UpdateType.MESSAGE & filters.REPLY & filters.TEXT & ~filters.COMMAND
PLAN_GROUP = 1

# How often modo silencio looks for quiet chats. The claim in job_runs is what
# limits it to one nudge per quiet period, not this interval.
SILENCE_CHECK_SECONDS = 15 * 60

ERROR_TEXT = (
    "Ups, algo se ha roto por dentro. Ya está apuntado en el log. Prueba otra vez en un rato."
)


async def _post_init(application: TelegramApp) -> None:
    context: AppContext = application.bot_data["context"]
    await context.start()
    handlers: Handlers = application.bot_data["handlers"]
    try:
        # A report missed while the bot was down is more important than a
        # perfect startup, but a Telegram error here must not stop polling.
        await handlers.jobs.catch_up(application)
    except Exception:
        logger.exception("catch-up delivery failed; continuing to poll")
    logger.info(
        "ready: tz=%s db=%s llm=%s",
        context.settings.app.tz,
        context.settings.app.db_path,
        "on" if context.settings.llm.enabled else "off",
    )
    logger.debug("settings: %s", context.settings.as_public_dict())


async def _post_shutdown(application: TelegramApp) -> None:
    context: AppContext = application.bot_data["context"]
    await context.stop()
    logger.info("database closed")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error("unhandled exception", exc_info=context.error)

    if isinstance(update, Update) and update.effective_message is not None:
        try:
            await update.effective_message.reply_text(ERROR_TEXT, parse_mode=ParseMode.HTML)
        except Exception:
            logger.debug("could not notify user about the error", exc_info=True)


def _register_handlers(application: TelegramApp, handlers: Handlers) -> None:
    # First match wins: only an admin's private /start goes to the admin handler.
    admins = filters.User(user_id=handlers.admin.app.settings.telegram.admin_user_ids)
    application.add_handler(
        CommandHandler("start", handlers.admin.start, filters=filters.ChatType.PRIVATE & admins)
    )
    application.add_handler(CommandHandler(["start"], handlers.misc.start))
    application.add_handler(CommandHandler(["help"], handlers.misc.help))
    application.add_handler(CommandHandler("stats", handlers.stats.stats))
    application.add_handler(CommandHandler(["semana", "weekly_stats"], handlers.stats.weekly))
    application.add_handler(CommandHandler("top", handlers.stats.top))
    application.add_handler(
        CommandHandler(["resumen", "resumen_pls", "summary"], handlers.summary.menu)
    )
    application.add_handler(CommandHandler(["grafica", "graph"], handlers.charts.chart))
    application.add_handler(CommandHandler("all", handlers.misc.everyone))
    application.add_handler(CommandHandler("privacidad", handlers.privacy.privacy))
    application.add_handler(CommandHandler("forget", handlers.privacy.forget))
    application.add_handler(CommandHandler(["progreso", "juego"], handlers.privacy.progression))
    application.add_handler(CommandHandler("apodos", handlers.titles.titles))
    application.add_handler(CommandHandler("bromas", handlers.titles.jokes))
    application.add_handler(CommandHandler(["duelo", "duelos"], handlers.duels.duel))
    application.add_handler(CommandHandler("estado", handlers.admin.status))
    application.add_handler(CommandHandler("logs", handlers.admin.logs))
    application.add_handler(CommandHandler("rachas", handlers.streaks.streaks))
    application.add_handler(CommandHandler("momento", handlers.moments.moment))
    application.add_handler(CommandHandler("taldia", handlers.moments.on_this_day))
    application.add_handler(CommandHandler("planta", handlers.plants.plant))
    application.add_handler(CommandHandler("jardin", handlers.plants.garden))
    application.add_handler(CommandHandler("wrapped", handlers.wrapped.wrapped))
    application.add_handler(CommandHandler(["misiones", "mision"], handlers.quests.quests))
    application.add_handler(CommandHandler("preguntas", handlers.questions.questions))
    application.add_handler(CommandHandler("sorteo", handlers.raffle.raffle))
    application.add_handler(CommandHandler("quedada", handlers.quedadas.quedada))
    application.add_handler(CommandHandler("recordatorio", handlers.reminders.remind))
    application.add_handler(CommandHandler("recordatorios", handlers.reminders.pending))
    application.add_handler(CommandHandler(["hall", "records"], handlers.hall.hall))
    application.add_handler(CommandHandler(["mapa", "heatmap"], handlers.bits.heatmap))
    application.add_handler(CommandHandler("palabra", handlers.bits.word))
    application.add_handler(CommandHandler(["monedas", "saldo"], handlers.coins.wallet))
    application.add_handler(CommandHandler("juicios", handlers.trials.records))
    application.add_handler(CommandHandler("perfil", handlers.profiles.profile))
    application.add_handler(CommandHandler("perfiles", handlers.profiles.profiles))
    # New messages only: fixing a typo in the command must not hold a second
    # trial, open a second porra or start a second game.
    once = filters.UpdateType.MESSAGE
    application.add_handler(CommandHandler("juicio", handlers.trials.trial, filters=once))
    application.add_handler(CommandHandler("porra", handlers.porras.porra, filters=once))
    application.add_handler(CommandHandler("sobrevive", handlers.survival.survive, filters=once))

    application.add_handler(CallbackQueryHandler(handlers.summary.callback, pattern=r"^sum:"))
    application.add_handler(
        CallbackQueryHandler(handlers.privacy.forget_callback, pattern=r"^forget:")
    )
    application.add_handler(
        CallbackQueryHandler(
            handlers.privacy.progression_callback,
            pattern=r"^progress:",
        )
    )
    application.add_handler(CallbackQueryHandler(handlers.reminders.callback, pattern=r"^rem:"))

    application.add_handler(
        CallbackQueryHandler(handlers.quedadas.callback, pattern=QUEDADA_CALLBACK_PATTERN)
    )

    application.add_handler(
        CallbackQueryHandler(handlers.trials.callback, pattern=TRIAL_CALLBACK_PATTERN)
    )
    application.add_handler(
        CallbackQueryHandler(handlers.porras.callback, pattern=PORRA_CALLBACK_PATTERN)
    )
    application.add_handler(
        CallbackQueryHandler(handlers.survival.callback, pattern=SURVIVAL_CALLBACK_PATTERN)
    )

    application.add_handler(MessageHandler(MESSAGE_FILTER, handlers.ingest.message))
    application.add_handler(
        MessageHandler(filters.UpdateType.EDITED_MESSAGE, handlers.ingest.edited)
    )
    application.add_handler(
        MessageHandler(PLAN_FILTER, handlers.survival.plan_reply), group=PLAN_GROUP
    )


async def publish_heartbeat(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Stamp the liveness file the container healthcheck reads.

    The database being readable does not prove the event loop still turns, so a
    fresh heartbeat is what distinguishes "idle" from "wedged".
    """
    app: AppContext = context.application.bot_data["context"]
    path = app.settings.app.db_path.parent / "heartbeat"
    try:
        await asyncio.to_thread(write_heartbeat, path)
    except OSError:
        # The next tick retries. Logging the path is what makes a permissions
        # mistake visible instead of a healthcheck that silently never turns
        # green.
        logger.exception("could not write the heartbeat to %s", path)


def _schedule_jobs(application: TelegramApp, settings: Settings, runner: Handlers) -> None:
    queue = application.job_queue
    if queue is None:
        logger.warning("job queue unavailable: no scheduled reports")
        return

    # Five seconds after startup, then every minute: frequent enough that a
    # three-minute health grace period catches a wedged loop.
    queue.run_repeating(publish_heartbeat, interval=60, first=5, name="heartbeat")

    # /quedada: reminders and final headcounts. State lives in the database
    # (claimed with a guarded UPDATE), so the job is restart-safe and a missed
    # tick is simply picked up by the next one.
    queue.run_repeating(runner.quedadas.tick, interval=60, first=10, name="quedada_tick")
    # One-off reminders (/recordatorio): the database is the schedule, so one
    # repeating tick delivers whatever is due, including after a restart.
    queue.run_repeating(runner.reminders.due, interval=60, first=15, name="reminders_due")
    # Appeals and porras keep their deadlines in the database too.
    queue.run_repeating(runner.trials.tick, interval=60, first=20, name="trial_tick")
    queue.run_repeating(runner.porras.tick, interval=60, first=25, name="porra_tick")
    # /monedas pays what it owes on the spot; this is for whoever never asks.
    queue.run_repeating(runner.coins.rewards, interval=600, first=30, name="coin_rewards")
    # /sobrevive: judge the games whose five minutes are up.
    queue.run_repeating(runner.survival.tick, interval=60, first=35, name="survival_tick")

    tz = ZoneInfo(settings.app.tz)
    # Five seconds past midnight: the previous day is over, including 23:59.
    queue.run_daily(runner.jobs.daily, time=dt_time(0, 0, 5, tzinfo=tz), name="daily_digest")
    queue.run_daily(
        runner.jobs.weekly,
        time=dt_time(0, 0, 5, tzinfo=tz),
        # PTB counts days as 0 = Sunday ... 6 = Saturday, so 1 = Monday. At
        # 00:00:05 on Monday the Monday-Sunday week is fully over, including
        # the last minute of Sunday. days=(0,) would fire on Sunday morning,
        # before most of the week it is supposed to report has happened.
        days=(1,),
        name="weekly_digest",
    )
    # Duels settle the week that just ended and draw the next one. Five
    # seconds after the weekly digest so the two Monday posts keep their order.
    queue.run_daily(
        runner.jobs.duels,
        time=dt_time(0, 0, 10, tzinfo=tz),
        days=(1,),
        name="weekly_duel",
    )

    # Quests close last week and draw this week's. They post nothing; the
    # Monday edition mentions them.
    queue.run_daily(
        runner.jobs.quests,
        time=dt_time(0, 0, 15, tzinfo=tz),
        days=(1,),
        name="weekly_quests",
    )

    # The daily edition: one evening post per chat, composed from sections
    # registered in handlers/edition.py.
    queue.run_daily(
        runner.jobs.edition,
        time=dt_time(EDITION_HOUR, 0, tzinfo=tz),
        name="daily_edition",
    )

    # Modo silencio is opt-in per chat: no job at all unless a chat asked.
    if silence_chat_ids(settings):
        queue.run_repeating(
            runner.bits.silence,
            interval=SILENCE_CHECK_SECONDS,
            first=SILENCE_CHECK_SECONDS,
            name="silence_check",
        )

    # Maintenance runs after the daily digest, in local time.
    queue.run_daily(runner.jobs.refresh_catalog, time=dt_time(4, 10, tzinfo=tz), name="catalog")
    queue.run_daily(runner.jobs.retention, time=dt_time(4, 20, tzinfo=tz), name="retention")
    queue.run_daily(runner.jobs.backup, time=dt_time(4, 30, tzinfo=tz), name="backup")


def build_application(settings: Settings) -> TelegramApp:
    token = settings.telegram.bot_token.get_secret_value()
    if not token:
        raise RuntimeError("no bot token configured (STATISBOT_TELEGRAM__BOT_TOKEN)")

    if not settings.telegram.allowed_chat_ids:
        logger.warning("telegram.allowed_chat_ids is empty: the bot will ignore every message")

    context = AppContext.build(settings)
    handlers = build_handlers(context)

    application = (
        ApplicationBuilder()
        .token(token)
        .defaults(Defaults(tzinfo=ZoneInfo(settings.app.tz)))
        # A long /resumen must not hold up ingest or a command.
        .concurrent_updates(8)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )

    # The lifecycle hook needs the container and the job runner (for catch-up);
    # handlers already own their dependencies.
    application.bot_data["context"] = context
    application.bot_data["handlers"] = handlers
    _register_handlers(application, handlers)
    application.add_error_handler(on_error)
    _schedule_jobs(application, settings, handlers)
    return application


def run(settings: Settings) -> None:
    build_application(settings).run_polling(allowed_updates=ALLOWED_UPDATES)
