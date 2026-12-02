"""The /resumen flow: window picker, then a digest of that window."""

from __future__ import annotations

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from statisbot.domain.stats import summarize_messages
from statisbot.handlers.common import app_of, is_served
from statisbot.rendering.reports import window_report
from statisbot.services.windows import BUTTON_LABELS, WINDOW_KEYS, build_window

logger = logging.getLogger(__name__)

_MENU_TEXT = "¿De qué tramo quieres el resumen?"


def menu_markup() -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(BUTTON_LABELS[key], callback_data=f"sum:{key}") for key in WINDOW_KEYS
    ]
    rows = [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(rows)


async def summary_menu(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return
    message = update.effective_message
    if message is None:
        return
    await message.reply_text(_MENU_TEXT, reply_markup=menu_markup())


async def summary_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None:
        return
    await query.answer()

    app = app_of(context)
    chat = update.effective_chat
    if chat is None or not app.allows_chat(chat.id):
        return

    key = (query.data or "").partition(":")[2]
    try:
        window = build_window(key, app.clock)
    except ValueError:
        await query.edit_message_text("Ese tramo no existe.")
        return

    messages = await app.messages.for_window(chat.id, window.start, window.end)
    start_local = window.start.astimezone(app.clock.tz).date()
    end_local = window.end.astimezone(app.clock.tz).date()
    stats = summarize_messages(messages, start=start_local, end=end_local)

    summary = await app.summarizer.summarize(messages) if messages else None
    text = window_report(stats, label=window.label, summary=summary)

    try:
        await query.edit_message_text(text, parse_mode=ParseMode.HTML)
    except BadRequest:
        # Editing can fail if nothing changed; a fresh message beats silence.
        if update.effective_message is not None:
            await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def summary_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Backwards-compatible alias: the old bot used /resumen_pls."""
    await summary_menu(update, context)
