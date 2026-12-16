"""The /resumen flow: window picker, then a digest of that window.

The LLM call can take up to ``llm.summary_deadline_seconds`` (90s by default),
so the callback only validates the request, edits in a placeholder and hands
the work to an application task. PTB awaits those tasks before ``post_shutdown``,
which means the database is still open while the report is being built.
"""

from __future__ import annotations

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from statisbot.domain.stats import summarize_messages
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.format import split_message
from statisbot.rendering.reports import window_report
from statisbot.services.summarizer import NullSummarizer
from statisbot.services.windows import BUTTON_LABELS, WINDOW_KEYS, build_window

logger = logging.getLogger(__name__)

_MENU_TEXT = "¿De qué tramo quieres el resumen?"
_THINKING_TEXT = "⏳ Generando resumen…"
_UNKNOWN_WINDOW_TEXT = "Ese tramo no existe."
_ERROR_TEXT = "No he podido generar el resumen. Prueba otra vez en un rato."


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

        # Validate before reserving anything: a stale button must not lock the
        # chat for the length of the cooldown.
        key = (query.data or "").partition(":")[2]
        try:
            build_window(key, self.app.clock)
        except ValueError:
            await query.answer()
            try:
                await query.edit_message_text(_UNKNOWN_WINDOW_TEXT)
            except BadRequest:
                logger.debug("could not report an unknown window", exc_info=True)
            return

        if not self.app.try_begin_summary(chat_id):
            await query.answer(
                "Espera, que ya estoy con el anterior. Dame unos segundos.",
                show_alert=True,
            )
            return

        await query.answer()
        try:
            await query.edit_message_text(_THINKING_TEXT)
        except BadRequest:
            # The placeholder is a nicety; the report itself will still arrive.
            logger.debug("could not edit the summary placeholder", exc_info=True)

        context.application.create_task(
            self._run_summary(update, chat_id, key),
            update=update,
            name=f"summary:{chat_id}",
        )

    async def _run_summary(self, update: Update, chat_id: int, key: str) -> None:
        """Build and deliver one window report. Runs outside the update slot."""
        try:
            window = build_window(key, self.app.clock)
            messages = await self.app.messages.for_window(chat_id, window.start, window.end)
            stats = summarize_messages(messages, start=window.local_start, end=window.local_end)
            summary = (
                await self.app.summarizer.summarize(messages, chat_id=chat_id) if messages else None
            )
            report = window_report(
                stats,
                label=window.label,
                summary=summary,
                # Not a failure with no LLM configured, or with only stickers.
                summary_failed=(
                    summary is None
                    and not isinstance(self.app.summarizer, NullSummarizer)
                    and any(message.text for message in messages)
                ),
            )

            message = update.effective_message
            if message is None:
                logger.warning("summary for chat %s finished without a message to edit", chat_id)
                return

            chunks = split_message(report)
            try:
                await message.edit_text(chunks[0], parse_mode=ParseMode.HTML)
            except BadRequest:
                # Editing fails when nothing changed; a fresh message beats silence.
                await message.reply_text(chunks[0], parse_mode=ParseMode.HTML)
            for chunk in chunks[1:]:
                await message.reply_text(chunk, parse_mode=ParseMode.HTML)
        except Exception:
            logger.exception("summary failed for chat %s (window %s)", chat_id, key)
            await self._report_error(update)
        finally:
            self.app.end_summary(chat_id)

    async def _report_error(self, update: Update) -> None:
        message = update.effective_message
        if message is None:
            return
        try:
            await message.edit_text(_ERROR_TEXT)
            return
        except BadRequest:
            logger.debug("could not edit the failed summary; replying instead", exc_info=True)
        try:
            await message.reply_text(_ERROR_TEXT)
        except BadRequest:
            logger.warning("could not deliver the summary failure notice", exc_info=True)

    @staticmethod
    def _markup() -> InlineKeyboardMarkup:
        buttons = [
            InlineKeyboardButton(BUTTON_LABELS[key], callback_data=f"sum:{key}")
            for key in WINDOW_KEYS
        ]
        return InlineKeyboardMarkup(
            [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
        )
