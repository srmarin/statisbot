"""Charts: /grafica [@quien]."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.domain.stats import hour_histogram, visible
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.reports import no_messages_for_text, unknown_user_text
from statisbot.services.charts import render_hours_async


class ChartHandlers(BaseHandler):
    async def chart(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        message = update.effective_message
        if message is None:
            return

        # ``for_day`` filters deleted rows in SQL, but a legacy service row can
        # still be stored, so apply the same filter the reports use.
        messages = visible(await self.app.messages.for_day(chat_id, self.app.clock.today()))

        who = "todo el grupo"
        if context.args:
            found = await self.app.users.resolve(chat_id, context.args[0])
            if found is None:
                await self.reply(update, unknown_user_text())
                return
            user_id, who = found
            messages = [item for item in messages if item.user_id == user_id]

        # An empty day is a normal outcome, not an error. The old version
        # crashed here with zip(*[]) when someone had not written yet.
        if not messages:
            await self.reply(update, no_messages_for_text(who))
            return

        png = await render_hours_async(
            hour_histogram(messages), title=f"Mensajes de {who} por hora"
        )
        await message.reply_photo(photo=png, caption=f"Mensajes de {who} — hoy")
