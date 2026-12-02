"""/preguntas: questions nobody answered, on demand."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.handlers.base import BaseHandler
from statisbot.rendering.questions import no_questions_text, questions_block
from statisbot.services.questions import find_unanswered


class QuestionHandlers(BaseHandler):
    async def questions(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        now = self.app.clock.now()
        found = await find_unanswered(self.app.messages, self.app.users, chat_id, now)
        if not found:
            await self.reply(update, no_questions_text())
            return
        await self.reply(update, questions_block(found, now))
