"""/sobrevive: post the mess, collect the plans replied to it, tell who made it.

Everything happens in the group. Inventing and judging wait for the LLM, so both
run as application tasks and never hold up an update or the periodic job.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.constants import ReactionEmoji
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.db.profiles import ProfileRepository
from statisbot.db.survival import SurvivalRepository
from statisbot.domain.survival import (
    MAX_PLAN,
    MAX_PLAYERS,
    MIN_PLAYERS,
    OPEN_FOR,
    Game,
    Scenario,
    SubmitResult,
    SurvivalProblem,
    SurvivalStatus,
)
from statisbot.handlers.base import BaseHandler, BotSender
from statisbot.handlers.cards import edit_card, send_card
from statisbot.rendering.format import escape, split_message
from statisbot.rendering.survival import (
    CancelReason,
    cancelled_text,
    game_card,
    judging_card,
    problem_text,
    records_text,
    result_text,
)
from statisbot.services.games import GameLLM
from statisbot.services.survival import SurvivalService

logger = logging.getLogger(__name__)

CALLBACK_PATTERN = r"^sv:"

INVENTING_TEXT = "🧨 Buscando un marrón a vuestra altura…"
BUSY_TEXT = "Ya estoy preparando un marrón. Paciencia."
LIVE_TEXT = "Ya hay un marrón en marcha. Responde a su mensaje con tu plan."
JUDGING_TEXT = "Estoy decidiendo quién sale vivo del último marrón. Espera a que acabe."
LATE_TEXT = "Tarde: ya no se admiten planes."
FULL_TEXT = f"No cabe nadie más: ya sois {MAX_PLAYERS}."
OPTED_OUT_TEXT = "Usaste /forget, así que no guardo nada tuyo y no puedes jugar."
NOT_YOURS_ALERT = "Solo puede cerrarla quien la empezó o un admin."
CLOSED_ALERT = "Esta partida ya está cerrada."
TOO_FEW_ALERT = f"Hacen falta al menos {MIN_PLAYERS} planes para cerrar."


def close_markup(game: Game) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🔒 Cerrar ya", callback_data=f"sv:{game.id}:close")]]
    )


def _over_card(game: Game) -> str:
    """The card once the ending is in a message of its own."""
    return (
        f"🧨 <b>{escape(game.scenario.title)}</b>\n\n{escape(game.scenario.text)}\n\n"
        "🔒 Partida cerrada. El desenlace, más abajo."
    )


class SurvivalHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._games = SurvivalRepository(app.db)
        self._profiles = ProfileRepository(app.db)
        self._inflight: set[int] = set()
        # Plans arrive at once: reading and editing in turns keeps an old list,
        # or a button on a closed game, from landing last.
        self._card_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    def _service(self) -> SurvivalService:
        narrator = self.app.summarizer if isinstance(self.app.summarizer, GameLLM) else None
        return SurvivalService(self._profiles, self._games, narrator)

    # -- command -----------------------------------------------------------

    async def survive(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        if chat_id is None or user is None:
            return
        theme = " ".join(context.args or [])
        if theme.casefold() == "ranking":
            records = await self._games.records(chat_id)
            names = await self.app.users.names(chat_id, [record.user_id for record in records])
            await self.reply(update, records_text(records, names))
            return
        if await self.app.users.is_opted_out(chat_id, user.id):
            await self.reply(update, OPTED_OUT_TEXT)
            return
        if chat_id in self._inflight:
            await self.reply(update, BUSY_TEXT)
            return
        self._inflight.add(chat_id)
        context.application.create_task(
            self.run_start(context, chat_id, user.id, theme),
            update=update,
            name=f"survival:{chat_id}",
        )

    async def run_start(self, context: BotSender, chat_id: int, user_id: int, theme: str) -> None:
        """Invent and publish. Owns the chat's slot until it ends."""
        placeholder: int | None = None
        game: Game | None = None
        try:
            live = await self._games.active(chat_id)
            if live is not None:
                judging = live.status is SurvivalStatus.JUDGING
                await self.say(context, chat_id, JUDGING_TEXT if judging else LIVE_TEXT)
                return
            placeholder = await send_card(context, chat_id, INVENTING_TEXT)
            scenario = await self._service().invent(chat_id, theme)
            if not isinstance(scenario, Scenario):
                await self._replace(context, chat_id, placeholder, problem_text(scenario))
                return
            now = self.app.clock.now()
            game = await self._games.create(chat_id, user_id, scenario, now + OPEN_FOR, now)
            if game is None:
                await self._replace(context, chat_id, placeholder, LIVE_TEXT)
                return
            await self._publish(context, game, placeholder)
        except Exception:
            logger.exception("could not start a survival game in chat %s", chat_id)
            if game is not None:
                # Nobody can reply to a card that is not there.
                await self._cancel(context, game, CancelReason.STUCK)
            else:
                await edit_card(
                    context, chat_id, placeholder, problem_text(SurvivalProblem.LLM_DOWN)
                )
        finally:
            self._inflight.discard(chat_id)

    async def _publish(self, context: BotSender, game: Game, placeholder: int | None) -> None:
        text, markup = game_card(game, {}, now=self.app.clock.now()), close_markup(game)
        if placeholder is not None:
            # Saved before the card shows, so the fastest reply already counts.
            await self._games.set_message_id(game.id, placeholder)
            if await edit_card(context, game.chat_id, placeholder, text, markup):
                return
        message_id = await send_card(context, game.chat_id, text, markup)
        if message_id is None:
            raise RuntimeError(f"survival game {game.id} has no card")
        await self._games.set_message_id(game.id, message_id)

    @staticmethod
    async def _replace(
        context: BotSender, chat_id: int, placeholder: int | None, text: str
    ) -> None:
        if not await edit_card(context, chat_id, placeholder, text):
            await send_card(context, chat_id, text)

    # -- plans -------------------------------------------------------------

    async def plan_reply(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Runs for every reply in the group, next to ingest: leave early."""
        chat_id = self.chat_id(update)
        message = update.effective_message
        user = update.effective_user
        if chat_id is None or message is None or user is None:
            return
        # An anonymous admin or a channel is nobody who can die.
        if user.is_bot or message.sender_chat is not None:
            return
        replied = message.reply_to_message
        if replied is None or replied.from_user is None or replied.from_user.id != context.bot.id:
            return
        plan = (message.text or "").strip()[:MAX_PLAN].rstrip()
        if not plan:
            return
        game = await self._games.active(chat_id)
        if game is None or game.message_id != replied.message_id:
            return
        if await self.app.users.is_opted_out(chat_id, user.id):
            await self.reply(update, OPTED_OUT_TEXT)
            return

        now = self.app.clock.now()
        # The card shows names, even if ingest failed to store this message.
        await self.app.users.touch(chat_id, user.id, user.full_name, user.username, now)
        result = await self._games.submit(game.id, user.id, plan, now)
        if result is SubmitResult.CLOSED:
            await self.reply(update, LATE_TEXT)
        elif result is SubmitResult.FULL:
            await self.reply(update, FULL_TEXT)
        else:
            await self._react(message, updated=result is SubmitResult.UPDATED)
            await self._refresh(context, game)

    @staticmethod
    async def _react(message: Message, *, updated: bool) -> None:
        emoji = ReactionEmoji.WRITING_HAND if updated else ReactionEmoji.SALUTING_FACE
        try:
            await message.set_reaction(emoji)
        except TelegramError:
            logger.debug("could not react to message %s", message.message_id, exc_info=True)

    async def _refresh(self, context: BotSender, game: Game) -> None:
        """Show the game as it is now, not as the caller last saw it."""
        async with self._card_locks[game.chat_id]:
            current = await self._games.get(game.id)
            if current is None:
                return
            names = await self.app.users.names(current.chat_id, current.user_ids())
            if current.status is SurvivalStatus.OPEN:
                text = game_card(current, names, now=self.app.clock.now())
                markup = close_markup(current)
            elif current.status is SurvivalStatus.JUDGING:
                text, markup = judging_card(current, names), None
            else:
                return
            await edit_card(context, current.chat_id, current.message_id, text, markup)

    # -- button ------------------------------------------------------------

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        chat_id = self.chat_id(update)
        user = update.effective_user
        _, _, rest = (query.data or "").partition(":")
        raw_id, _, action = rest.partition(":")
        if chat_id is None or user is None or not raw_id.isdecimal() or action != "close":
            await query.answer()
            return
        game = await self._games.get(int(raw_id))
        if game is None or game.chat_id != chat_id:
            await query.answer(CLOSED_ALERT, show_alert=True)
            return
        if game.creator_user_id != user.id and not self.app.is_admin(user.id):
            await query.answer(NOT_YOURS_ALERT, show_alert=True)
            return
        if game.status is not SurvivalStatus.OPEN:
            await query.answer(CLOSED_ALERT, show_alert=True)
            return
        if len(game.entries) < MIN_PLAYERS:
            await query.answer(TOO_FEW_ALERT, show_alert=True)
            return
        if not await self._start_judging(context, game):
            await query.answer(CLOSED_ALERT, show_alert=True)
            return
        await query.answer()

    # -- periodic job ------------------------------------------------------

    async def tick(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Every minute: bury stuck games, judge the due ones, update the other cards."""
        now = self.app.clock.now()
        for game in await self._games.stuck(now):
            if self.app.allows_chat(game.chat_id):
                await self._cancel(context, game, CancelReason.STUCK)
        for game in await self._games.due(now):
            if not self.app.allows_chat(game.chat_id):
                continue
            try:
                await self._start_judging(context, game)
            except Exception:
                # Still open, so the next tick tries again.
                logger.exception("survival game %s: could not close it", game.id)
        for chat_id in self.app.settings.telegram.allowed_chat_ids:
            try:
                live = await self._games.active(chat_id)
                if live is not None and live.status is SurvivalStatus.OPEN and live.closes_at > now:
                    await self._refresh(context, live)  # the minutes left
            except Exception:
                logger.exception("chat %s: could not refresh its survival card", chat_id)

    # -- the end -----------------------------------------------------------

    async def _start_judging(self, context: ContextTypes.DEFAULT_TYPE, game: Game) -> bool:
        """The tick and the button race here, and only one of them gets the game."""
        judging = await self._games.start_judging(game.id, self.app.clock.now())
        if judging is None:
            return False
        context.application.create_task(
            self.run_judging(context, judging), name=f"survival-judge:{judging.id}"
        )
        return True

    async def run_judging(self, context: BotSender, game: Game) -> None:
        """Ends in a result or in a refund, and in both cases in the group."""
        reason = CancelReason.LLM_FAILED
        finished: Game | None = None
        try:
            if len(game.entries) < MIN_PLAYERS:
                reason = CancelReason.TOO_FEW
            else:
                await self._refresh(context, game)
                names = await self.app.users.names(game.chat_id, game.user_ids())
                outcome = await self._service().judge(game, names)
                if outcome is not None:
                    finished = await self._games.finish(game.id, outcome, self.app.clock.now())
        except Exception:
            logger.exception("survival game %s: judging failed", game.id)
        if finished is None:
            await self._cancel(context, game, reason)
            return
        try:
            names = await self.app.users.names(finished.chat_id, finished.user_ids())
            await self._announce(context, finished, result_text(finished, names))
        except Exception:
            logger.exception("survival game %s: could not announce the result", game.id)

    async def _cancel(self, context: BotSender, game: Game, reason: CancelReason) -> None:
        """Never raises: it is the last resort of everything above.

        If the refund itself fails the game stays as it was, and the tick finds it.
        """
        try:
            cancelled = await self._games.cancel(game.id, self.app.clock.now())
            if cancelled is not None:
                await self._announce(context, cancelled, cancelled_text(cancelled, reason))
        except Exception:
            logger.exception("survival game %s: could not cancel it", game.id)

    async def _announce(self, context: BotSender, game: Game, text: str) -> None:
        """A new message, so the ending is at the bottom of the chat.

        If it cannot be sent, the ending goes in the card: an edit is safe to
        try after a send that may or may not have arrived.
        """
        card = _over_card(game)
        try:
            await self.say(context, game.chat_id, text)
        except TelegramError:
            logger.warning("survival game %s: ending not sent, using its card", game.id)
            card = split_message(text)[0]
        async with self._card_locks[game.chat_id]:
            await edit_card(context, game.chat_id, game.message_id, card)
