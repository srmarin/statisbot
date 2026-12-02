"""Scheduled reports.

Both jobs are idempotent per chat and per period, so a restart, a double
registration or a manual trigger cannot post the same report twice.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from telegram.ext import ContextTypes

from statisbot.domain.stats import summarize_day, summarize_range
from statisbot.handlers.common import app_of, send_html
from statisbot.rendering.reports import day_report, week_report

logger = logging.getLogger(__name__)


async def daily_digest(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    today = app.clock.today()

    for chat_id in sorted(app.settings.telegram.allowed_chat_ids):
        key = f"daily:{chat_id}"
        if await app.jobs.last_run(key) == today:
            continue

        stats = summarize_day(today, await app.messages.for_day(chat_id, today))
        text = day_report(stats)

        await app.jobs.try_acquire(key, today, app.clock.now())
        try:
            await send_html(context.bot, chat_id, text)
        except Exception:
            logger.exception("daily digest failed for chat %s", chat_id)


async def weekly_digest(context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    today = app.clock.today()
    start = app.clock.week_start(today)
    end = start + timedelta(days=6)

    for chat_id in sorted(app.settings.telegram.allowed_chat_ids):
        key = f"weekly:{chat_id}"
        if await app.jobs.last_run(key) == start:
            continue

        messages = await app.messages.for_range(chat_id, start, end)
        text = week_report(summarize_range(start, end, messages))

        await app.jobs.try_acquire(key, start, app.clock.now())
        try:
            await send_html(context.bot, chat_id, text)
        except Exception:
            logger.exception("weekly digest failed for chat %s", chat_id)
