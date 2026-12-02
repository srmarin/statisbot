"""Handler base class.

Handlers receive their dependencies in the constructor. There is no service
locator and no ``bot_data`` lookup: the old bot reached for a module-level
MongoDB connection, and swapping that for a dictionary lookup would not be an
improvement.
"""

from __future__ import annotations

import logging
from typing import Protocol

from telegram import Bot, LinkPreviewOptions, Update
from telegram.constants import ParseMode

from statisbot.context import AppContext
from statisbot.rendering.format import split_message

logger = logging.getLogger(__name__)

NO_PREVIEW = LinkPreviewOptions(is_disabled=True)


class BotSender(Protocol):
    """Anything that can send: a PTB context or the application itself.

    Scheduled jobs receive a ``CallbackContext``; the startup catch-up only has
    the ``Application``. Both expose ``bot``, and a protocol keeps the delivery
    code independent of which one it was called with.
    """

    @property
    def bot(self) -> Bot: ...


class BaseHandler:
    def __init__(self, app: AppContext) -> None:
        self.app = app

    def chat_id(self, update: Update) -> int | None:
        """Return the chat id if this chat is served, else None.

        Returning the id rather than a bool removes the ``effective_chat``
        None-check from every caller.
        """
        chat = update.effective_chat
        if chat is None:
            return None
        if not self.app.allows_chat(chat.id):
            logger.debug("ignoring update from chat %s: not allowlisted", chat.id)
            return None
        return chat.id

    def is_admin(self, update: Update) -> bool:
        user = update.effective_user
        return self.app.is_admin(user.id if user is not None else None)

    async def reply(self, update: Update, text: str) -> None:
        message = update.effective_message
        if message is None:
            return
        for chunk in split_message(text):
            await message.reply_text(
                chunk,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW,
            )

    async def say(
        self,
        context: BotSender,
        chat_id: int,
        text: str,
    ) -> None:
        for chunk in split_message(text):
            await context.bot.send_message(
                chat_id=chat_id,
                text=chunk,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW,
            )
