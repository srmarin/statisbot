"""/momento [hoy|ayer] and /taldia: quoted messages on demand."""

from __future__ import annotations

from datetime import timedelta

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.handlers.base import BaseHandler
from statisbot.rendering.moments import moment_block, no_moment_text, unknown_moment_scope_text
from statisbot.rendering.onthisday import no_on_this_day_text, on_this_day_block
from statisbot.services.moments import find_moment
from statisbot.services.onthisday import find_on_this_day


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

    async def on_this_day(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        found = await find_on_this_day(
            self.app.messages,
            self.app.users,
            chat_id,
            self.app.clock.today(),
            retention_days=self.app.settings.app.retention_days,
        )
        if found is None:
            await self.reply(update, no_on_this_day_text())
            return
        await self.reply(update, on_this_day_block(found.message, found.day, found.replies))
