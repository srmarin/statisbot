"""Privacy: what is stored, and how to get rid of it."""

from __future__ import annotations

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from statisbot.handlers.common import app_of, is_served, reply_html
from statisbot.rendering.reports import forget_text, privacy_text
from statisbot.services.ingest import display_name, handle_of

logger = logging.getLogger(__name__)

_CONFIRM_TEXT = (
    "¿Borro todos tus mensajes de este chat y dejo de guardar los nuevos?\n\n"
    "Esto no se puede deshacer."
)


async def privacy_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return
    await reply_html(update, privacy_text(app.settings.app.retention_days))


async def forget_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return
    message = update.effective_message
    if message is None:
        return

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("Sí, bórralo", callback_data="forget:yes"),
                InlineKeyboardButton("No, déjalo", callback_data="forget:no"),
            ]
        ]
    )
    await message.reply_text(_CONFIRM_TEXT, reply_markup=keyboard)


async def forget_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    await query.answer()

    app = app_of(context)
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None or not app.allows_chat(chat.id):
        return

    if (query.data or "") != "forget:yes":
        await query.edit_message_text("Nada borrado. Aquí sigo. 👋")
        return

    deleted = await app.messages.delete_user(chat.id, user.id)
    await app.users.set_opted_out(
        chat.id,
        user.id,
        display_name(user),
        handle_of(user),
        opted_out=True,
    )
    logger.info("forget: chat=%s user=%s messages=%s", chat.id, user.id, deleted)
    await query.edit_message_text(forget_text(deleted), parse_mode=ParseMode.HTML)
