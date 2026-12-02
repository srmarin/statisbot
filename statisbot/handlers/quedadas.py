"""/quedada: one plan per chat, RSVP buttons, a reminder and a final headcount.

The periodic job :meth:`QuedadaHandlers.tick` runs every minute. It holds no
state in memory: everything it needs is in the database, so a restart just
picks up where the last tick left off. A reminder is claimed in the database
before it is sent and released if Telegram refuses it, so it goes out once.
"""

from __future__ import annotations

import logging

from telegram import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.db.quedadas import QuedadaRepository
from statisbot.domain.quedadas import (
    CANCEL_WORDS,
    CLOSE_WORDS,
    Answer,
    Headcount,
    Quedada,
    QuedadaParseError,
    Status,
    can_manage,
    parse_callback,
    parse_quedada,
)
from statisbot.handlers.base import NO_PREVIEW, BaseHandler, BotSender
from statisbot.rendering.quedadas import (
    ANSWER_LABELS,
    already_open_text,
    answered_alert_text,
    closed_alert_text,
    closed_text,
    not_allowed_text,
    nothing_open_text,
    opted_out_alert_text,
    parse_error_text,
    poll_text,
    reminder_text,
    usage_text,
)

logger = logging.getLogger(__name__)

CALLBACK_PATTERN = r"^qd:"


def poll_markup(quedada_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    ANSWER_LABELS[answer], callback_data=f"qd:{quedada_id}:{answer}"
                )
                for answer in Answer
            ]
        ]
    )


class QuedadaHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._repo = QuedadaRepository(app.db)

    # -- command -----------------------------------------------------------

    async def quedada(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        if chat_id is None or user is None:
            return

        args = list(context.args or [])
        word = args[0].casefold() if len(args) == 1 else ""
        if not args:
            await self._show(update, chat_id)
        elif word in CLOSE_WORDS:
            await self._finish(update, context, chat_id, user.id, Status.CLOSED)
        elif word in CANCEL_WORDS:
            await self._finish(update, context, chat_id, user.id, Status.CANCELLED)
        else:
            await self._create(update, chat_id, user.id, args)

    async def _show(self, update: Update, chat_id: int) -> None:
        quedada = await self._repo.active(chat_id)
        if quedada is None:
            await self.reply(update, usage_text())
            return
        await self._post_poll(update, quedada)

    async def _create(self, update: Update, chat_id: int, user_id: int, args: list[str]) -> None:
        now = self.app.clock.now()
        try:
            parsed = parse_quedada(args, now, self.app.clock.tz)
        except QuedadaParseError as error:
            await self.reply(update, parse_error_text(error.reason))
            return

        if await self.app.users.is_opted_out(chat_id, user_id):
            await self.reply(update, opted_out_alert_text())
            return

        quedada = await self._repo.create(
            chat_id,
            user_id,
            parsed.place,
            parsed.starts_at,
            parsed.remind_at(now),
            now,
        )
        if quedada is None:
            await self.reply(update, already_open_text())
            return
        await self._post_poll(update, quedada)

    async def _post_poll(self, update: Update, quedada: Quedada) -> None:
        message = update.effective_message
        if message is None:
            return
        text = await self._poll_text(quedada)
        sent = await message.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_markup=poll_markup(quedada.id),
            link_preview_options=NO_PREVIEW,
        )
        # The latest poll is the one the close edits; older copies still work,
        # their buttons carry the plan id.
        message_id = getattr(sent, "message_id", None)
        if isinstance(message_id, int):
            await self._repo.set_message_id(quedada.id, message_id)

    async def _finish(
        self,
        update: Update,
        context: BotSender,
        chat_id: int,
        user_id: int,
        status: Status,
    ) -> None:
        quedada = await self._repo.active(chat_id)
        if quedada is None:
            await self.reply(update, nothing_open_text())
            return
        if not can_manage(quedada, user_id, is_admin=self.app.is_admin(user_id)):
            await self.reply(update, not_allowed_text())
            return
        closed = await self._repo.close(quedada.id, status, self.app.clock.now())
        if closed is None:
            await self.reply(update, nothing_open_text())
            return
        text = await self._closed_text(*closed)
        await self.reply(update, text)
        await self._retire_poll(context, closed[0], text)

    # -- buttons -----------------------------------------------------------

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        chat_id = self.chat_id(update)
        user = update.effective_user
        if chat_id is None or user is None:
            await query.answer()
            return

        parsed = parse_callback(query.data or "")
        if parsed is None:
            await query.answer()
            return
        quedada_id, answer = parsed

        if await self.app.users.is_opted_out(chat_id, user.id):
            await query.answer(opted_out_alert_text(), show_alert=True)
            return

        now = self.app.clock.now()
        # The name is what the poll shows; members who never wrote are unknown.
        await self.app.users.touch(chat_id, user.id, user.full_name, user.username, now)
        accepted = await self._repo.rsvp(quedada_id, chat_id, user.id, answer, now)
        quedada = await self._repo.get(quedada_id)
        if not accepted or quedada is None or quedada.chat_id != chat_id:
            await query.answer(closed_alert_text(), show_alert=True)
            if quedada is not None and quedada.chat_id == chat_id and not quedada.is_open:
                await self._edit_query(query, await self._closed_text(quedada, None), None)
            return

        await query.answer(answered_alert_text(answer))
        await self._edit_query(query, await self._poll_text(quedada), poll_markup(quedada.id))

    @staticmethod
    async def _edit_query(
        query: CallbackQuery,
        text: str,
        markup: InlineKeyboardMarkup | None,
    ) -> None:
        try:
            await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        except BadRequest:
            # "Message is not modified" when the same button is pressed twice.
            logger.debug("could not edit the quedada poll", exc_info=True)

    # -- periodic job ------------------------------------------------------

    async def tick(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Every minute: due reminders, then plans that have started."""
        await self.run_due(context)

    async def run_due(self, context: BotSender) -> None:
        now = self.app.clock.now()
        for quedada in await self._repo.due_reminders(now):
            if not self.app.allows_chat(quedada.chat_id):
                continue
            if not await self._repo.claim_reminder(quedada.id, now):
                continue
            try:
                headcount = await self._repo.headcount(quedada.id)
                names = await self.app.users.names(quedada.chat_id, headcount.user_ids())
                text = reminder_text(quedada, headcount, names, now=now, tz=self.app.clock.tz)
                await self.say(context, quedada.chat_id, text)
            except Exception:
                logger.exception("quedada %s: reminder failed; will retry", quedada.id)
                await self._repo.release_reminder(quedada.id)

        for quedada in await self._repo.started(now):
            try:
                closed = await self._repo.close(quedada.id, Status.CLOSED, now)
                if closed is None:
                    continue
                text = await self._closed_text(*closed)
                if self.app.allows_chat(quedada.chat_id):
                    await self.say(context, quedada.chat_id, text)
                    await self._retire_poll(context, closed[0], text)
            except Exception:
                # The plan is closed and its RSVPs are gone; the headcount is
                # not retried so nobody gets it twice.
                logger.exception("quedada %s: final headcount failed", quedada.id)

    # -- helpers -----------------------------------------------------------

    async def _poll_text(self, quedada: Quedada) -> str:
        headcount = await self._repo.headcount(quedada.id)
        names = await self.app.users.names(quedada.chat_id, headcount.user_ids())
        return poll_text(quedada, headcount, names, now=self.app.clock.now(), tz=self.app.clock.tz)

    async def _closed_text(self, quedada: Quedada, headcount: Headcount | None) -> str:
        names = (
            await self.app.users.names(quedada.chat_id, headcount.user_ids())
            if headcount is not None
            else {}
        )
        return closed_text(quedada, headcount, names, tz=self.app.clock.tz)

    async def _retire_poll(self, context: BotSender, quedada: Quedada, text: str) -> None:
        """Replace the poll's buttons with the final text. Best effort."""
        if quedada.message_id is None:
            return
        try:
            await context.bot.edit_message_text(
                text,
                chat_id=quedada.chat_id,
                message_id=quedada.message_id,
                parse_mode=ParseMode.HTML,
                reply_markup=None,
            )
        except TelegramError:
            logger.debug("could not retire the poll of quedada %s", quedada.id, exc_info=True)
