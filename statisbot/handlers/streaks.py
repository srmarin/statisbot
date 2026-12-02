"""/rachas: consecutive-day streaks."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.handlers.base import BaseHandler
from statisbot.rendering.streaks import streaks_text
from statisbot.services.streaks import StreakService

# Enough for a friend group; the rest are summarised by their absence.
MAX_ROWS = 15


class StreakHandlers(BaseHandler):
    async def streaks(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        service = StreakService(self.app.activity, self.app.users, self.app.prefs)
        today = self.app.clock.today()
        streaks = (await service.for_chat(chat_id, today))[:MAX_ROWS]
        names = await service.names(chat_id, [streak.user_id for streak in streaks])

        user = update.effective_user
        caller_opted_out = user is not None and not await service.participates(chat_id, user.id)
        await self.reply(
            update,
            streaks_text(streaks, names, today, caller_opted_out=caller_opted_out),
        )
