"""Charts: /grafica [@quien]."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.domain.stats import hour_histogram
from statisbot.handlers.common import app_of, is_served, reply_html
from statisbot.services.charts import render_hours_async

logger = logging.getLogger(__name__)


async def chart_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return

    message = update.effective_message
    if message is None:
        return

    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    day = app.clock.today()
    messages = await app.messages.for_day(chat_id, day)

    user_id: int | None = None
    who = "todo el grupo"
    if context.args:
        found = await app.users.resolve(chat_id, context.args[0])
        if found is None:
            await reply_html(update, "No sé quién es ese. Prueba con su @usuario.")
            return
        user_id, username = found
        who = username
        messages = [item for item in messages if item.user_id == user_id]

    # The old implementation crashed here with zip(*[]) when a user had not
    # written anything yet. An empty day is a normal outcome, not an error.
    if not messages:
        await reply_html(update, f"Hoy no hay mensajes de {who}. 📉")
        return

    histogram = hour_histogram(messages)
    png = await render_hours_async(histogram, title=f"Mensajes de {who} por hora")
    await message.reply_photo(photo=png, caption=f"Mensajes de {who} — hoy")
