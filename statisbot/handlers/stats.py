"""Statistics commands: /stats, /semana, /top."""

from __future__ import annotations

from datetime import timedelta

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.domain.stats import summarize_day, summarize_range
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.reports import day_report, top_report, unknown_date_text, week_report
from statisbot.services.dates import parse_local_date


class StatsHandlers(BaseHandler):
    async def stats(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        today = self.app.clock.today()
        day = today
        if context.args:
            parsed = parse_local_date(context.args[0], today)
            if parsed is None:
                await self.reply(update, unknown_date_text())
                return
            day = parsed

        stats = summarize_day(day, await self.app.messages.for_day(chat_id, day))
        await self.reply(update, day_report(stats))

    async def weekly(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        start = self.app.clock.week_start(self.app.clock.today())
        if context.args and context.args[0].lower() in {"pasada", "anterior", "last"}:
            start -= timedelta(days=7)
        end = start + timedelta(days=6)

        messages = await self.app.messages.for_range(chat_id, start, end)
        await self.reply(update, week_report(summarize_range(start, end, messages)))

    async def top(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        today = self.app.clock.today()
        scope = context.args[0].lower() if context.args else "semana"

        match scope:
            case "hoy" | "day":
                users = await self.app.messages.counts_by_user(chat_id, today, today)
                title = "Top de hoy"
            case "todo" | "all":
                users = await self.app.messages.counts_by_user(chat_id)
                title = "Top histórico"
            case _:
                start = self.app.clock.week_start(today)
                users = await self.app.messages.counts_by_user(
                    chat_id, start, start + timedelta(days=6)
                )
                title = "Top de la semana"

        await self.reply(update, top_report(users, title=title))
