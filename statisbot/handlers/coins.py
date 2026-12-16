"""/monedas: balance, today's allowance and the rich list."""

from __future__ import annotations

import logging

from telegram import Update
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.db.coins import CoinRepository
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.coins import no_wallet_text, wallet_text

logger = logging.getLogger(__name__)


class CoinHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._repo = CoinRepository(app.db)

    async def wallet(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        if chat_id is None or user is None:
            return
        now = self.app.clock.now()
        if await self.app.users.is_opted_out(chat_id, user.id):
            await self.reply(update, no_wallet_text())
            return
        # Somebody who never wrote has no name yet, and the ranking needs one.
        await self.app.users.touch(chat_id, user.id, user.full_name, user.username, now)
        await self._repo.pay_rewards(chat_id, now)
        wallet = await self._repo.visit(chat_id, user.id, self.app.clock.today(), now)
        if wallet is None:
            await self.reply(update, no_wallet_text())
            return
        ranking = await self._repo.ranking(chat_id)
        names = await self.app.users.names(chat_id, [user_id for user_id, _ in ranking])
        await self.reply(update, wallet_text(wallet, ranking, names))

    async def rewards(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Every few minutes: pay finished quests and duels, silently."""
        for chat_id in sorted(self.app.settings.telegram.allowed_chat_ids):
            try:
                await self._repo.pay_rewards(chat_id, self.app.clock.now())
            except Exception:
                logger.exception("could not pay the rewards of chat %s", chat_id)
