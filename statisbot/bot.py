"""Telegram wiring.

Two things here are load-bearing and were wrong before:

* ``ALLOWED_UPDATES`` includes ``callback_query``; without it every inline
  keyboard silently does nothing.
* the database is opened in ``post_init`` and closed in ``post_shutdown``, so
  connections belong to the running loop and shutdown is clean.
"""

from __future__ import annotations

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
    Defaults,
    MessageHandler,
    filters,
)

from statisbot.config import Settings
from statisbot.context import AppContext
from statisbot.db.connection import Database
from statisbot.handlers import charts, ingest, jobs, misc, privacy, stats, summary

logger = logging.getLogger(__name__)

# PTB's Application carries six type parameters; the bot does not need them all
# spelled out, and pinning them would only break on library upgrades.
TelegramApp = Application[Any, Any, Any, Any, Any, Any]

ALLOWED_UPDATES = [Update.MESSAGE, Update.EDITED_MESSAGE, Update.CALLBACK_QUERY]

ERROR_TEXT = (
    "Ups, algo se ha roto por dentro. Ya está apuntado en el log. Prueba otra vez en un rato."
)


async def _post_init(application: TelegramApp) -> None:
    settings: Settings = application.bot_data["settings"]
    db = Database(settings.app.db_path)
    await db.connect()
    application.bot_data["app"] = AppContext.build(settings, db)
    logger.info("ready: tz=%s db=%s", settings.app.tz, settings.app.db_path)


async def _post_shutdown(application: TelegramApp) -> None:
    app = application.bot_data.get("app")
    if isinstance(app, AppContext):
        await app.db.close()
        logger.info("database closed")


async def on_error(update: object, context: object) -> None:
    error = getattr(context, "error", None)
    logger.error("unhandled exception", exc_info=error)

    if isinstance(update, Update) and update.effective_message is not None:
        try:
            await update.effective_message.reply_text(ERROR_TEXT, parse_mode=ParseMode.HTML)
        except Exception:
            logger.debug("could not notify user about the error", exc_info=True)


def _register_handlers(application: TelegramApp) -> None:
    application.add_handler(CommandHandler(["start", "help"], misc.start_command))
    application.add_handler(CommandHandler("stats", stats.stats_command))
    application.add_handler(CommandHandler(["semana", "weekly_stats"], stats.weekly_command))
    application.add_handler(CommandHandler("top", stats.top_command))
    application.add_handler(
        CommandHandler(["resumen", "resumen_pls", "summary"], summary.summary_menu)
    )
    application.add_handler(CommandHandler(["grafica", "graph"], charts.chart_command))
    application.add_handler(CommandHandler("all", misc.all_command))
    application.add_handler(CommandHandler("privacidad", privacy.privacy_command))
    application.add_handler(CommandHandler("forget", privacy.forget_command))

    application.add_handler(CallbackQueryHandler(summary.summary_callback, pattern=r"^sum:"))
    application.add_handler(CallbackQueryHandler(privacy.forget_callback, pattern=r"^forget:"))

    application.add_handler(
        MessageHandler(filters.UpdateType.MESSAGE & ~filters.COMMAND, ingest.on_message)
    )
    application.add_handler(
        MessageHandler(filters.UpdateType.EDITED_MESSAGE, ingest.on_edited_message)
    )


def _schedule_jobs(application: TelegramApp, settings: Settings) -> None:
    queue = application.job_queue
    if queue is None:
        logger.warning("job queue unavailable: no scheduled reports")
        return

    tz = ZoneInfo(settings.app.tz)
    queue.run_daily(jobs.daily_digest, time=dt_time(23, 59, tzinfo=tz), name="daily_digest")
    queue.run_daily(
        jobs.weekly_digest,
        time=dt_time(23, 59, tzinfo=tz),
        days=(6,),  # Sunday
        name="weekly_digest",
    )


def build_application(settings: Settings) -> TelegramApp:
    token = settings.telegram.bot_token.get_secret_value()
    if not token:
        raise RuntimeError("no bot token configured (STATISBOT_TELEGRAM__BOT_TOKEN)")

    if not settings.telegram.allowed_chat_ids:
        logger.warning("telegram.allowed_chat_ids is empty: the bot will ignore every message")

    application = (
        ApplicationBuilder()
        .token(token)
        .defaults(Defaults(tzinfo=ZoneInfo(settings.app.tz)))
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )

    application.bot_data["settings"] = settings
    _register_handlers(application)
    application.add_error_handler(on_error)
    _schedule_jobs(application, settings)
    return application


def run(settings: Settings) -> None:
    application = build_application(settings)
    application.run_polling(allowed_updates=ALLOWED_UPDATES)
