"""Statistics commands: /stats, /semana, /top."""

from __future__ import annotations

import logging
from datetime import date, datetime, timedelta

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.domain.stats import summarize_day, summarize_range
from statisbot.handlers.common import app_of, is_served, reply_html
from statisbot.rendering.reports import day_report, top_report, week_report

logger = logging.getLogger(__name__)


def parse_day(raw: str, today: date) -> date | None:
    """Accept 2026-12-02, 02/12, 02/12/2026 and "ayer"."""
    value = raw.strip().lower()
    if value in {"hoy", "today"}:
        return today
    if value in {"ayer", "yesterday"}:
        return today - timedelta(days=1)

    for fmt in ("%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(value, fmt).date()  # noqa: DTZ007 - date only
        except ValueError:
            continue

    try:
        parsed = datetime.strptime(value, "%d/%m")  # noqa: DTZ007 - date only
    except ValueError:
        return None
    return parsed.replace(year=today.year).date()


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return

    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    today = app.clock.today()
    day = today
    if context.args:
        parsed = parse_day(context.args[0], today)
        if parsed is None:
            await reply_html(
                update,
                "No entiendo esa fecha. Prueba con <code>02/12</code> o <code>2026-12-02</code>.",
            )
            return
        day = parsed

    stats = summarize_day(day, await app.messages.for_day(chat_id, day))
    await reply_html(update, day_report(stats))


async def weekly_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return

    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    start = app.clock.week_start(app.clock.today())
    if context.args and context.args[0].lower() in {"pasada", "anterior", "last"}:
        start -= timedelta(days=7)
    end = start + timedelta(days=6)

    stats = summarize_range(start, end, await app.messages.for_range(chat_id, start, end))
    await reply_html(update, week_report(stats))


async def top_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return

    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    today = app.clock.today()
    scope = context.args[0].lower() if context.args else "semana"

    match scope:
        case "hoy" | "day":
            users = await app.messages.counts_by_user(chat_id, today, today)
            title = "Top de hoy"
        case "todo" | "all":
            users = await app.messages.counts_by_user(chat_id)
            title = "Top histórico"
        case _:
            start = app.clock.week_start(today)
            users = await app.messages.counts_by_user(chat_id, start, start + timedelta(days=6))
            title = "Top de la semana"

    await reply_html(update, top_report(users, title=title))
