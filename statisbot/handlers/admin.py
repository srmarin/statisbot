"""Admin-only diagnostics."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.constants import ChatType
from telegram.error import Forbidden
from telegram.ext import ContextTypes

from statisbot.handlers.base import BaseHandler
from statisbot.logging_setup import LogLine, recent_logs
from statisbot.rendering.format import escape

LOGS_DEFAULT = 15
LOGS_MAX = 50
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
                f"<b>Juicios y porras:</b> ${status.games_spent_usd:.4f} "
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
        is also the one command that works in a private chat, for admins only.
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

        words = [word.casefold() for word in context.args or []]
        everything = "todo" in words
        limit = next((int(word) for word in words if word.isdecimal()), LOGS_DEFAULT)
        lines = recent_logs.recent(
            max(1, min(limit, LOGS_MAX)),
            level=logging.INFO if everything else logging.WARNING,
        )
        try:
            await self.say(context, user.id, self._logs_text(lines, everything=everything))
        except Forbidden:
            await self.reply(
                update,
                "No puedo escribirte por privado. Abre un chat conmigo, pulsa Iniciar "
                "y repite /logs.",
            )
            return
        if not private:
            await self.reply(update, "📬 Te los he mandado por privado.")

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
