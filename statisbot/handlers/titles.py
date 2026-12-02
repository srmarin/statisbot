"""Weekly titles: /apodos, and the jokes opt-in that gates El Fantasma."""

from __future__ import annotations

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.db.titles import TitleRepository
from statisbot.domain.prefs import JOKES_PREF, PREF_OFF, PREF_ON
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.titles import (
    jokes_forgotten_text,
    jokes_off_text,
    jokes_on_text,
    jokes_text,
    titles_report,
)
from statisbot.services.titles import TitleService


def build_title_service(app: AppContext) -> TitleService:
    return TitleService(TitleRepository(app.db), app.activity, app.prefs, app.clock)


class TitleHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._titles = build_title_service(app)

    async def titles(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return
        await self.reply(update, titles_report(await self._titles.latest(chat_id)))

    async def jokes(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        if chat_id is None or user is None:
            return

        if await self.app.users.is_opted_out(chat_id, user.id):
            await self.reply(update, jokes_forgotten_text())
            return

        args = context.args or []
        action = args[0].lower() if args else ""
        now = self.app.clock.now()
        if action in {"on", "activar", "si", "sí"}:
            await self.app.prefs.set(chat_id, user.id, JOKES_PREF, PREF_ON, now)
            await self.reply(update, jokes_on_text())
            return
        if action in {"off", "desactivar", "no"}:
            await self.app.prefs.set(chat_id, user.id, JOKES_PREF, PREF_OFF, now)
            await self.reply(update, jokes_off_text())
            return

        enabled = await self.app.prefs.get(chat_id, user.id, JOKES_PREF) == PREF_ON
        await self.reply(update, jokes_text(enabled))
