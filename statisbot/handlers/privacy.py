"""Privacy: what is stored, and how to get rid of it."""

from __future__ import annotations

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from statisbot.handlers.base import BaseHandler
from statisbot.rendering.reports import confirm_forget_text, forget_text, privacy_text
from statisbot.services.backups import scrub_user_from_backups

logger = logging.getLogger(__name__)


class PrivacyHandlers(BaseHandler):
    async def privacy(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if self.chat_id(update) is None:
            return
        await self.reply(
            update,
            privacy_text(
                self.app.settings.app.retention_days,
                self.app.settings.llm.policy,
            ),
        )

    async def forget(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if self.chat_id(update) is None:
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
        await message.reply_text(confirm_forget_text(), reply_markup=keyboard)

    async def forget_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        await query.answer()

        chat_id = self.chat_id(update)
        user = update.effective_user
        if chat_id is None or user is None:
            return

        if (query.data or "") != "forget:yes":
            await query.edit_message_text("Nada borrado. Aquí sigo. 👋")
            return

        chat_ids = sorted(self.app.settings.telegram.allowed_chat_ids)
        deleted = await self.app.messages.forget_user(chat_ids, user.id)
        # Deleted rows still exist in freed pages and in backups until both are
        # physically rewritten.
        await self.app.db.vacuum()
        scrubbed = await scrub_user_from_backups(
            self.app.settings.app.db_path.parent / "backups",
            chat_ids,
            user.id,
        )
        # Ids and counts: never the content.
        logger.info(
            "forget: user=%s chats=%s messages=%s backups=%s",
            user.id,
            chat_ids,
            deleted,
            scrubbed,
        )
        await query.edit_message_text(forget_text(deleted), parse_mode=ParseMode.HTML)
