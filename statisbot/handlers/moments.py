"""/momento [hoy|ayer]: the most-replied message on demand."""

from __future__ import annotations

from datetime import timedelta

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.handlers.base import BaseHandler
from statisbot.rendering.moments import moment_block, no_moment_text, unknown_moment_scope_text
from statisbot.services.moments import find_moment


class MomentHandlers(BaseHandler):
    async def moment(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        today = self.app.clock.today()
        scope = context.args[0].lower() if context.args else "hoy"
        match scope:
            case "hoy" | "today":
                day, title, label = today, "Momento de hoy", "Hoy"
            case "ayer" | "yesterday":
                day, title, label = today - timedelta(days=1), "Momento de ayer", "Ayer"
            case _:
                await self.reply(update, unknown_moment_scope_text())
                return

        moment = await find_moment(self.app.messages, self.app.users, chat_id, day)
        if moment is None:
            await self.reply(update, no_moment_text(label))
            return
        await self.reply(update, moment_block(moment.message, moment.replies, title=title))
