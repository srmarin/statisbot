"""Messages that change after being sent: the trial and the porra card.

A card is sent once and then edited as people press its buttons. Losing an edit
is harmless, the database is what counts, so every helper here is best effort.
"""

from __future__ import annotations

import logging

from telegram import CallbackQuery, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError

from statisbot.handlers.base import NO_PREVIEW, BotSender

logger = logging.getLogger(__name__)


async def send_card(
    context: BotSender, chat_id: int, text: str, markup: InlineKeyboardMarkup | None = None
) -> int | None:
    """Send and return the message id, to edit it later."""
    sent = await context.bot.send_message(
        chat_id=chat_id,
        text=text,
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
        link_preview_options=NO_PREVIEW,
    )
    message_id = getattr(sent, "message_id", None)
    return message_id if isinstance(message_id, int) else None


async def edit_card(
    context: BotSender,
    chat_id: int,
    message_id: int | None,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
) -> bool:
    if message_id is None:
        return False
    try:
        await context.bot.edit_message_text(
            text,
            chat_id=chat_id,
            message_id=message_id,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
            link_preview_options=NO_PREVIEW,
        )
    except TelegramError:
        logger.debug("could not edit message %s in %s", message_id, chat_id, exc_info=True)
        return False
    return True


async def edit_pressed(
    query: CallbackQuery, text: str, markup: InlineKeyboardMarkup | None = None
) -> None:
    """Edit the message whose button was pressed."""
    try:
        await query.edit_message_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
            link_preview_options=NO_PREVIEW,
        )
    except BadRequest:
        # "Message is not modified", when a press changes nothing.
        logger.debug("could not edit the pressed message", exc_info=True)
