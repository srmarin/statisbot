"""/wrapped [mes|año] [pasado]: the monthly or yearly recap."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.domain.wrapped import parse_period
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.wrapped import unknown_wrapped_scope_text, wrapped_text
from statisbot.services.wrapped import WrappedService


def build_wrapped_service(app: AppContext) -> WrappedService:
    return WrappedService(
        app.messages,
        app.users,
        app.prefs,
        app.activity,
        app.clock,
        retention_days=app.settings.app.retention_days,
        stats_retention_days=app.settings.app.stats_retention_days,
    )


class WrappedHandlers(BaseHandler):
    async def wrapped(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        today = self.app.clock.today()
        period = parse_period(context.args or [], today)
        if period is None:
            await self.reply(update, unknown_wrapped_scope_text())
            return

        recap = await build_wrapped_service(self.app).build(chat_id, period, today)
        await self.reply(update, wrapped_text(recap))
