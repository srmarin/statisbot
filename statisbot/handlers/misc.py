"""Small commands: /start, /help, /all."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.handlers.base import BaseHandler
from statisbot.rendering.reports import help_text, nobody_known_text


class MiscHandlers(BaseHandler):
    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if self.chat_id(update) is None:
            return
        await self.reply(update, "🤖 Hola. Soy el notario del grupo.\n\n" + help_text())

    async def help(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if self.chat_id(update) is None:
            return
        await self.reply(update, help_text())

    async def everyone(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        handles = await self.app.users.handles(chat_id)
        if not handles:
            await self.reply(update, nobody_known_text())
            return
        await self.reply(update, " ".join(handles))
