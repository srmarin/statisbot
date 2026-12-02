"""Message ingestion: store new messages and edits.

Deletions are not delivered by Telegram for regular bots, so ``deleted_at`` is
only set by retention or admin actions.
"""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.handlers.base import BaseHandler
from statisbot.services.ingest import extract_text, to_message

logger = logging.getLogger(__name__)


class IngestHandlers(BaseHandler):
    async def message(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        message = update.effective_message
        user = update.effective_user
        if chat_id is None or message is None or user is None or user.is_bot:
            return

        if await self.app.users.is_opted_out(chat_id, user.id):
            return

        domain = to_message(chat_id, message, self.app.clock)
        if domain is None or not domain.kind.storable:
            # Service messages (joins, pins, title changes) reach this handler
            # too. They are not conversation and must not count as one.
            return

        result = await self.app.messages.insert_many([domain])
        if result.inserted:
            await self.app.users.touch(
                chat_id, user.id, domain.username, domain.handle, domain.ts_utc
            )
            logger.debug("stored message chat=%s id=%s", chat_id, message.message_id)

    async def edited(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        message = update.edited_message
        if chat_id is None or message is None:
            return

        changed = await self.app.messages.apply_edit(
            chat_id,
            message.message_id,
            extract_text(message) or "",
            message.edit_date or message.date,
        )
        if changed:
            logger.debug("edited message chat=%s id=%s", chat_id, message.message_id)
