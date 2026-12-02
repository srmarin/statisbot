"""Message ingestion: store new messages and edits.

Deletions are not delivered by Telegram for regular bots, so `deleted_at` is
only set by retention or admin actions.
"""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.handlers.common import app_of, is_served
from statisbot.services.ingest import extract_text, to_message

logger = logging.getLogger(__name__)


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return

    chat = update.effective_chat
    message = update.effective_message
    user = update.effective_user
    if chat is None or message is None or user is None or user.is_bot:
        return

    if await app.users.is_opted_out(chat.id, user.id):
        return

    domain = to_message(chat.id, message, app.clock)
    if domain is None:
        return

    result = await app.messages.insert_many([domain])
    if result.inserted:
        await app.users.touch(chat.id, user.id, domain.username, domain.handle, domain.ts_utc)
        logger.debug("stored message chat=%s id=%s", chat.id, message.message_id)


async def on_edited_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    app = app_of(context)
    if not is_served(app, update):
        return

    chat = update.effective_chat
    message = update.edited_message
    if chat is None or message is None:
        return

    edited_at = message.edit_date or message.date
    changed = await app.messages.apply_edit(
        chat.id,
        message.message_id,
        extract_text(message) or "",
        edited_at,
    )
    if changed:
        logger.debug("edited message chat=%s id=%s", chat.id, message.message_id)
