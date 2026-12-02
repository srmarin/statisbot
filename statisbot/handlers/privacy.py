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
        user = update.effective_user
        if message is None or user is None:
            return

        # The requester is part of the callback data, so a button from someone
        # else's confirmation can be recognised and refused.
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("Sí, bórralo", callback_data=f"forget:yes:{user.id}"),
                    InlineKeyboardButton("No, déjalo", callback_data=f"forget:no:{user.id}"),
                ]
            ]
        )
        await message.reply_text(confirm_forget_text(), reply_markup=keyboard)

    async def forget_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return

        action, requester_id = _parse_forget_callback(query.data or "")
        user = update.effective_user
        if action is None or requester_id is None or user is None:
            await query.answer()
            return

        chat_id = self.chat_id(update)
        if chat_id is None:
            await query.answer()
            return

        if user.id != requester_id:
            # Anyone in the group can see and tap the keyboard. Only the person
            # who asked to be forgotten may confirm it.
            logger.warning(
                "forget: user=%s tapped the confirmation of user=%s", user.id, requester_id
            )
            await query.answer("Este botón no es para ti.", show_alert=True)
            return

        await query.answer()
        if action == "no":
            await query.edit_message_text("Nada borrado. Aquí sigo. 👋")
            return

        chat_ids = sorted(self.app.settings.telegram.allowed_chat_ids)
        deleted = await self.app.messages.forget_user(chat_ids, user.id)
        # Deleted rows still exist in freed pages and in backups until both are
        # physically rewritten. A failed VACUUM is reported but must not stop
        # the deletion that already happened.
        if not await self.app.db.vacuum():
            logger.warning("forget: VACUUM failed; freed pages still hold deleted rows")
        scrub = await scrub_user_from_backups(
            self.app.settings.app.db_path.parent / "backups",
            chat_ids,
            user.id,
        )
        # Ids and counts: never the content.
        logger.info(
            "forget: user=%s chats=%s messages=%s backups_scrubbed=%s backups_failed=%s",
            user.id,
            chat_ids,
            deleted,
            scrub.scrubbed,
            scrub.failed,
        )
        await query.edit_message_text(
            forget_text(deleted, scrub.scrubbed, scrub.failed),
            parse_mode=ParseMode.HTML,
        )


def _parse_forget_callback(data: str) -> tuple[str | None, int | None]:
    """Strictly parse ``forget:<yes|no>:<user id>``.

    Anything else (old buttons without the id, extra fields, a non-numeric id)
    is rejected rather than guessed at.
    """
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "forget" or parts[1] not in {"yes", "no"}:
        return None, None
    try:
        requester_id = int(parts[2])
    except ValueError:
        return None, None
    return parts[1], requester_id
