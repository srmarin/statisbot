"""Admin-only diagnostics."""

from __future__ import annotations

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatType, ParseMode
from telegram.error import Forbidden
from telegram.ext import ContextTypes
from telegram.helpers import create_deep_linked_url

from statisbot.handlers.base import BaseHandler
from statisbot.logging_setup import LogLine, recent_logs
from statisbot.rendering.format import escape

LOGS_DEFAULT = 15
LOGS_MAX = 50
LOGS_PAYLOAD = "logs"
_ICONS = {logging.INFO: "▫️", logging.WARNING: "⚠️"}


class AdminHandlers(BaseHandler):
    async def status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if self.chat_id(update) is None:
            return
        if not self.is_admin(update):
            await self.reply(update, "Esto es solo para administradores.")
            return

        settings = self.app.settings
        status = await self.app.llm_status()

        lines = [
            "🩺 <b>Estado</b>",
            "",
            f"<b>Zona horaria:</b> {escape(settings.app.tz)}",
            f"<b>Retención:</b> {settings.app.retention_days} días",
            f"<b>Chats autorizados:</b> {len(settings.telegram.allowed_chat_ids)}",
        ]

        if status.enabled:
            if status.model:
                lines.append(f"<b>Modelo:</b> {escape(status.model)}")
            lines += [
                f"<b>Política:</b> {escape(status.policy)}",
                f"<b>Modelos ZDR:</b> {status.catalog_models} ({status.strict_models} estrictos)",
                f"<b>Gastado este mes:</b> ${status.spent_usd:.4f}",
                f"<b>Presupuesto restante:</b> ${status.remaining_usd:.2f}",
                f"<b>Roast semanal:</b> ${status.roast_spent_usd:.4f} "
                f"de ${status.roast_budget_usd:.2f} este mes",
                f"<b>Juegos con IA:</b> ${status.games_spent_usd:.4f} "
                f"de ${status.games_budget_usd:.2f} este mes",
            ]
        else:
            lines.append("<b>LLM:</b> desactivado (sin clave de API)")
            lines.append("<b>Roast semanal:</b> frases de reserva, sin gasto")
            lines.append("<b>Juicios:</b> cerrados. <b>Porras:</b> solo con hora exacta")

        await self.reply(update, "\n".join(lines))

    async def logs(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/logs [n] [todo]: recent warnings and errors, always by private message.

        They name chats, models and errors, which is nobody else's business. It
        is also the one command that works in a private chat besides /start, for
        admins only.
        """
        chat, user = update.effective_chat, update.effective_user
        if chat is None or user is None:
            return
        private = chat.type == ChatType.PRIVATE
        if not private and self.chat_id(update) is None:
            return
        if not self.is_admin(update):
            # A stranger writing in private gets silence, not a hint.
            if not private:
                await self.reply(update, "Esto es solo para administradores.")
            return

        try:
            await self._send_logs(context, user.id, context.args or [])
        except Forbidden:
            await self._offer_private_chat(update, context)
            return
        if not private:
            await self.reply(update, "📬 Te los he mandado por privado.")

    async def start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """/start in an admin's private chat: the other end of the /logs button."""
        chat, user = update.effective_chat, update.effective_user
        if chat is None or user is None or chat.type != ChatType.PRIVATE:
            return
        if not self.is_admin(update):
            return
        if context.args == [LOGS_PAYLOAD]:
            await self._send_logs(context, user.id, [])
            return
        await self.reply(
            update, "👋 Hola. Aquí puedes usar <code>/logs</code> para ver los últimos errores."
        )

    async def _send_logs(
        self, context: ContextTypes.DEFAULT_TYPE, user_id: int, args: list[str]
    ) -> None:
        words = [word.casefold() for word in args]
        everything = "todo" in words
        limit = next((int(word) for word in words if word.isdecimal()), LOGS_DEFAULT)
        lines = recent_logs.recent(
            max(1, min(limit, LOGS_MAX)),
            level=logging.INFO if everything else logging.WARNING,
        )
        await self.say(context, user_id, self._logs_text(lines, everything=everything))

    async def _offer_private_chat(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Telegram refuses both when the admin never wrote first and when they
        blocked the bot, so the text has to fit either case."""
        message = update.effective_message
        if message is None:
            return
        url = create_deep_linked_url(context.bot.username, LOGS_PAYLOAD)
        await message.reply_text(
            "📪 Telegram no me deja escribirte por privado: o aún no has abierto un chat "
            "conmigo, o me tienes bloqueado. Pulsa el botón, dale a Iniciar (o "
            "desbloquéame) y te los mando. Si no llegan, escribe /logs allí.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🪵 Ver los logs en privado", url=url)]]
            ),
        )

    def _logs_text(self, lines: list[LogLine], *, everything: bool) -> str:
        if not lines:
            hint = "" if everything else " Con <code>/logs todo</code> ves también lo normal."
            return f"🪵 Sin avisos ni errores desde el último arranque.{hint}"
        rows = [
            f"{_ICONS.get(line.level, '❌')} <b>{line.at.astimezone(self.app.clock.tz):%d/%m %H:%M:%S}"
            f"</b> {escape(line.name.removeprefix('statisbot.'))}: {escape(line.text)}"
            for line in lines
        ]
        return "\n".join(["🪵 <b>Logs</b>", *rows])
