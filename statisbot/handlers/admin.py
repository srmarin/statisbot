"""Admin-only diagnostics."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.handlers.base import BaseHandler
from statisbot.rendering.format import escape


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
