"""Small commands: /start, /help, /all."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.handlers.common import app_of, is_served, reply_html
from statisbot.rendering.reports import help_text


async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return
    await reply_html(update, "🤖 Hola. Soy el notario del grupo.\n\n" + help_text())


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return
    await reply_html(update, help_text())


async def all_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return

    chat_id = update.effective_chat.id  # type: ignore[union-attr]
    handles = await app.users.handles(chat_id)
    if not handles:
        await reply_html(update, "Todavía no conozco a nadie en este chat.")
        return
    await reply_html(update, " ".join(handles))
