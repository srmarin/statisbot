"""/sorteo [@a @b ...] [sin mí] [cruel]: settle "who pays" in one message."""

from __future__ import annotations

import random

from telegram import MessageEntity, Update
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.domain.raffle import draw, parse_raffle_args
from statisbot.handlers.base import BaseHandler
from statisbot.rendering.raffle import raffle_empty_text, raffle_text
from statisbot.services.raffle import RaffleService


class RaffleHandlers(BaseHandler):
    def __init__(self, app: AppContext, rng: random.Random | None = None) -> None:
        super().__init__(app)
        # Injectable so a seeded RNG makes a draw reproducible in tests.
        self._rng = rng or random.Random()
        self._service = RaffleService(app.activity, app.users, app.prefs)

    async def raffle(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        message = update.effective_message
        if chat_id is None or message is None:
            return

        request = parse_raffle_args(context.args or [])

        explicit: list[int] = []
        fallback_names: dict[int, str] = {}
        skipped = 0
        for handle in request.handles:
            user_id = await self._service.resolve(chat_id, handle)
            if user_id is None:
                skipped += 1
            else:
                explicit.append(user_id)
        # Members without a @handle arrive as text mentions carrying the user.
        for entity in message.entities:
            if entity.type != MessageEntity.TEXT_MENTION or entity.user is None:
                continue
            if entity.user.is_bot:
                skipped += 1
                continue
            explicit.append(entity.user.id)
            fallback_names[entity.user.id] = entity.user.full_name

        exclude: set[int] = set()
        bot = getattr(context, "bot", None)
        if bot is not None:
            exclude.add(bot.id)
        user = update.effective_user
        if request.exclude_requester and user is not None:
            exclude.add(user.id)

        named = bool(explicit) or skipped > 0
        entrants = await self._service.entrants(
            chat_id,
            self.app.clock.today(),
            request.mode,
            explicit=explicit if named else None,
            exclude=exclude,
        )
        if not entrants:
            await self.reply(update, raffle_empty_text(explicit=named))
            return

        if named:
            # Opted-out mentions are counted, never named. "sin mí" is not a skip.
            skipped += len(set(explicit) - exclude) - len(entrants)
        winner = draw(entrants, self._rng)
        names = fallback_names | await self._service.names(
            chat_id, [entrant.user_id for entrant in entrants]
        )
        await self.reply(
            update,
            raffle_text(entrants, winner, names, request.mode, self._rng, skipped=skipped),
        )
