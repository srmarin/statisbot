"""Shared handler helpers: context lookup, HTML replies, chat guards."""

from __future__ import annotations

import logging
from typing import Any

from telegram import LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.rendering.format import split_message

logger = logging.getLogger(__name__)

_NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


def app_of(context: ContextTypes.DEFAULT_TYPE) -> AppContext:
    app = context.bot_data.get("app")
    if not isinstance(app, AppContext):
        raise RuntimeError("application context is not initialised")
    return app


def chat_id_of(update: Update) -> int | None:
    chat = update.effective_chat
    return None if chat is None else chat.id


def user_id_of(update: Update) -> int | None:
    user = update.effective_user
    return None if user is None else user.id


def is_served(app: AppContext, update: Update) -> bool:
    """Silently ignore chats that are not allowlisted.

    The allowlist starts empty on purpose: adding the bot to a group must not
    start archiving it.
    """
    chat_id = chat_id_of(update)
    if chat_id is None:
        return False
    if app.allows_chat(chat_id):
        return True
    logger.debug("ignoring update from chat %s: not allowlisted", chat_id)
    return False


async def reply_html(update: Update, text: str) -> None:
    message = update.effective_message
    if message is None:
        return
    for chunk in split_message(text):
        await message.reply_text(
            chunk,
            parse_mode=ParseMode.HTML,
            link_preview_options=_NO_PREVIEW,
        )


async def send_html(bot: Any, chat_id: int, text: str) -> None:
    for chunk in split_message(text):
        await bot.send_message(
            chat_id=chat_id,
            text=chunk,
            parse_mode=ParseMode.HTML,
            link_preview_options=_NO_PREVIEW,
        )
