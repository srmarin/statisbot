"""/recordatorio, /recordatorios and the once-a-minute delivery job."""

from __future__ import annotations

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.db.reminders import ReminderRepository
from statisbot.domain.reminders import Reminder, ReminderError, ReminderProblem
from statisbot.handlers.base import NO_PREVIEW, BaseHandler, BotSender
from statisbot.rendering.reminders import (
    reminder_created_text,
    reminder_list_text,
    reminder_problem_text,
)
from statisbot.services.ingest import display_name, handle_of
from statisbot.services.reminders import ReminderService

logger = logging.getLogger(__name__)

CALLBACK_PREFIX = "rem"
# A cancel button per reminder the viewer may cancel; a member has at most
# MAX_PER_MEMBER, an admin sees the whole chat's.
_MAX_BUTTONS = 20


def build_reminder_service(app: AppContext) -> ReminderService:
    return ReminderService(ReminderRepository(app.db), app.users, app.clock)


class ReminderHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._reminders = build_reminder_service(app)

    async def remind(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        if chat_id is None or user is None:
            return

        raw = " ".join(context.args or [])
        if not raw.strip():
            await self.reply(update, reminder_problem_text(ReminderProblem.USAGE))
            return
        if await self.app.users.is_opted_out(chat_id, user.id):
            await self.reply(update, reminder_problem_text(ReminderProblem.OPTED_OUT))
            return

        try:
            reminder = await self._reminders.create(chat_id, user.id, raw)
        except ReminderError as error:
            await self.reply(update, reminder_problem_text(error.problem))
            return

        # Commands are not ingested, so a member who has only ever used
        # commands would have no name to be mentioned by at delivery time.
        await self.app.users.touch(
            chat_id, user.id, display_name(user), handle_of(user), self.app.clock.now()
        )
        await self.reply(
            update, reminder_created_text(reminder, self.app.clock.tz, self.app.clock.today())
        )

    async def pending(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        message = update.effective_message
        if chat_id is None or user is None or message is None:
            return
        text, markup = await self._render_list(chat_id, user.id)
        await message.reply_text(
            text,
            reply_markup=markup,
            parse_mode=ParseMode.HTML,
            link_preview_options=NO_PREVIEW,
        )

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        reminder_id = parse_cancel_callback(query.data or "")
        user = update.effective_user
        chat_id = self.chat_id(update)
        if reminder_id is None or user is None or chat_id is None:
            await query.answer()
            return

        reminder = await self._reminders.get(chat_id, reminder_id)
        if reminder is None:
            await query.answer("Ese recordatorio ya no existe.")
        elif reminder.user_id != user.id and not self.app.is_admin(user.id):
            await query.answer("Este recordatorio no es tuyo.", show_alert=True)
            return
        else:
            await self._reminders.cancel(chat_id, reminder_id)
            await query.answer("Cancelado.")

        text, markup = await self._render_list(chat_id, user.id)
        try:
            await query.edit_message_text(
                text,
                reply_markup=markup,
                parse_mode=ParseMode.HTML,
                link_preview_options=NO_PREVIEW,
            )
        except BadRequest:
            # "Message is not modified": the list was already current.
            logger.debug("could not refresh the reminder list", exc_info=True)

    async def due(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """The ``reminders_due`` job: deliver what is due, once."""
        await self.deliver(context)

    async def deliver(self, context: BotSender) -> None:
        async def send(chat_id: int, text: str) -> None:
            await self.say(context, chat_id, text)

        try:
            report = await self._reminders.deliver_due(
                sorted(self.app.settings.telegram.allowed_chat_ids), send
            )
        except Exception:
            # The next tick tries again; a database hiccup must not kill the job.
            logger.exception("reminders: delivery tick failed")
            return
        if report.sent or report.retried or report.dropped:
            logger.info(
                "reminders: sent=%s retried=%s dropped=%s",
                report.sent,
                report.retried,
                report.dropped,
            )

    async def _render_list(
        self, chat_id: int, viewer_id: int
    ) -> tuple[str, InlineKeyboardMarkup | None]:
        reminders = await self._reminders.pending(chat_id)
        names = await self._reminders.names(chat_id, [r.user_id for r in reminders])
        text = reminder_list_text(reminders, names, self.app.clock.tz, self.app.clock.today())
        return text, self._markup(reminders, viewer_id)

    def _markup(
        self, reminders: tuple[Reminder, ...], viewer_id: int
    ) -> InlineKeyboardMarkup | None:
        admin = self.app.is_admin(viewer_id)
        buttons = [
            InlineKeyboardButton(
                f"❌ Cancelar {index}",
                callback_data=f"{CALLBACK_PREFIX}:del:{reminder.id}",
            )
            for index, reminder in enumerate(reminders, start=1)
            if admin or reminder.user_id == viewer_id
        ][:_MAX_BUTTONS]
        if not buttons:
            return None
        return InlineKeyboardMarkup(
            [buttons[index : index + 2] for index in range(0, len(buttons), 2)]
        )


def parse_cancel_callback(data: str) -> int | None:
    """Strictly parse ``rem:del:<reminder id>``."""
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != CALLBACK_PREFIX or parts[1] != "del":
        return None
    try:
        reminder_id = int(parts[2])
    except ValueError:
        return None
    return reminder_id if reminder_id > 0 else None
