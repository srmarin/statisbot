"""/duelo: this week's pairing and where every point comes from."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.handlers.base import BaseHandler
from statisbot.rendering.duels import duel_board_text, duel_progression_off_text
from statisbot.rendering.reports import progression_forgotten_text


class DuelHandlers(BaseHandler):
    async def duel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        if chat_id is None or user is None:
            return

        if await self.app.users.is_opted_out(chat_id, user.id):
            await self.reply(update, progression_forgotten_text())
            return
        if not await self.app.privacy.progression_enabled(chat_id, user.id):
            await self.reply(update, duel_progression_off_text())
            return

        board = await self.app.duels.board(chat_id, self.app.clock.today())
        await self.reply(update, duel_board_text(board, user.id))
