"""The /resumen flow: window picker, then a digest of that window."""

from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from statisbot.domain.stats import summarize_messages
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.reports import window_report
from statisbot.services.windows import BUTTON_LABELS, WINDOW_KEYS, build_window

_MENU_TEXT = "¿De qué tramo quieres el resumen?"


class SummaryHandlers(BaseHandler):
    async def menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if self.chat_id(update) is None:
            return
        message = update.effective_message
        if message is None:
            return
        await message.reply_text(_MENU_TEXT, reply_markup=self._markup())

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return

        chat_id = self.chat_id(update)
        if chat_id is None:
            return

        if not self.app.try_begin_summary(chat_id):
            await query.answer(
                "Espera, que ya estoy con el anterior. Dame unos segundos.",
                show_alert=True,
            )
            return

        await query.answer()
        try:
            key = (query.data or "").partition(":")[2]
            try:
                window = build_window(key, self.app.clock)
            except ValueError:
                await query.edit_message_text("Ese tramo no existe.")
                return

            messages = await self.app.messages.for_window(chat_id, window.start, window.end)
            stats = summarize_messages(messages, start=window.local_start, end=window.local_end)
            summary = (
                await self.app.summarizer.summarize(messages, chat_id=chat_id) if messages else None
            )
            text = window_report(stats, label=window.label, summary=summary)

            try:
                await query.edit_message_text(text, parse_mode=ParseMode.HTML)
            except BadRequest:
                # Editing fails when nothing changed; a fresh message beats silence.
                if update.effective_message is not None:
                    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)
        finally:
            self.app.end_summary(chat_id)

    @staticmethod
    def _markup() -> InlineKeyboardMarkup:
        buttons = [
            InlineKeyboardButton(BUTTON_LABELS[key], callback_data=f"sum:{key}")
            for key in WINDOW_KEYS
        ]
        return InlineKeyboardMarkup(
            [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
        )
