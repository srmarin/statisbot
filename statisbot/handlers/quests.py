"""/misiones: this week's three quests and how far along each one is."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.db.quests import QuestRepository
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.quests import quest_board_text, quests_progression_off_text
from statisbot.rendering.reports import progression_forgotten_text
from statisbot.services.quests import QuestService


def build_quest_service(app: AppContext) -> QuestService:
    return QuestService(QuestRepository(app.db), app.users, app.clock)


class QuestHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._quests = build_quest_service(app)

    async def quests(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        if chat_id is None or user is None:
            return

        if await self.app.users.is_opted_out(chat_id, user.id):
            await self.reply(update, progression_forgotten_text())
            return
        if not await self.app.privacy.progression_enabled(chat_id, user.id):
            await self.reply(update, quests_progression_off_text())
            return

        board = await self._quests.board(chat_id, user.id, self.app.clock.today())
        await self.reply(update, quest_board_text(board))
