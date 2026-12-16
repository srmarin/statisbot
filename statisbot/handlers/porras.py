"""/porra: open a bet, take stakes with buttons and let the group call the result."""

from __future__ import annotations

import logging

from telegram import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.db.porras import PorraRepository
from statisbot.domain.porras import (
    STAKES,
    VOID,
    BetResult,
    Porra,
    PorraError,
    PorraStatus,
)
from statisbot.handlers.base import BaseHandler, BotSender
from statisbot.handlers.cards import edit_card, edit_pressed, send_card
from statisbot.rendering.porras import (
    bet_alert,
    busy_text,
    cannot_cancel_alert,
    moved_text,
    not_voting_alert,
    not_yours_alert,
    porra_text,
    problem_text,
    result_text,
    thinking_text,
    too_many_open_text,
    usage_text,
    voted_alert,
)
from statisbot.rendering.trials import opted_out_text
from statisbot.services.games import GameLLM
from statisbot.services.porras import Bookie

logger = logging.getLogger(__name__)

CALLBACK_PATTERN = r"^pb:"
ALL_IN = "all"


def porra_markup(porra: Porra) -> InlineKeyboardMarkup | None:
    """``pb:<id>:b:<option>:<stake>``, ``:v:<option>``, ``:close`` and ``:void``."""
    prefix = f"pb:{porra.id}"
    if porra.status is PorraStatus.OPEN:
        rows = [
            [
                InlineKeyboardButton(
                    f"{option} · {STAKES[0]}", callback_data=f"{prefix}:b:{index}:{STAKES[0]}"
                ),
                *(
                    InlineKeyboardButton(f"+{stake}", callback_data=f"{prefix}:b:{index}:{stake}")
                    for stake in STAKES[1:]
                ),
                InlineKeyboardButton("🔥 All in", callback_data=f"{prefix}:b:{index}:{ALL_IN}"),
            ]
            for index, option in enumerate(porra.options)
        ]
        rows.append(
            [
                InlineKeyboardButton("🔒 No va más", callback_data=f"{prefix}:close"),
                InlineKeyboardButton("🗑 Anular", callback_data=f"{prefix}:void"),
            ]
        )
        return InlineKeyboardMarkup(rows)
    if porra.status is PorraStatus.VOTING:
        rows = [
            [InlineKeyboardButton(f"✅ {option}", callback_data=f"{prefix}:v:{index}")]
            for index, option in enumerate(porra.options)
        ]
        rows.append([InlineKeyboardButton("🚫 Anular", callback_data=f"{prefix}:v:{VOID}")])
        return InlineKeyboardMarkup(rows)
    return None


class PorraHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._repo = PorraRepository(app.db)
        self._inflight: set[int] = set()

    # -- command -----------------------------------------------------------

    async def porra(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        message = update.effective_message
        if chat_id is None or user is None or message is None:
            return
        if await self.app.users.is_opted_out(chat_id, user.id):
            await self.reply(update, opted_out_text())
            return

        text = " ".join(context.args or [])
        replied = message.reply_to_message
        author = replied.from_user if replied is not None else None
        if (
            not text
            and replied is not None
            and author is not None
            # A member who used /forget must not have their words processed.
            and not await self.app.users.is_opted_out(chat_id, author.id)
        ):
            said = replied.text or replied.caption or ""
            text = f"{author.full_name} dice: {said}" if said else ""
        if not text:
            await self._show_active(update, context, chat_id)
            return
        if chat_id in self._inflight:
            await self.reply(update, busy_text())
            return
        self._inflight.add(chat_id)
        context.application.create_task(
            self.run_create(context, chat_id, user.id, text),
            update=update,
            name=f"porra:{chat_id}",
        )

    async def run_create(self, context: BotSender, chat_id: int, user_id: int, text: str) -> None:
        placeholder: int | None = None
        markup: InlineKeyboardMarkup | None = None
        porra: Porra | None = None
        try:
            placeholder = await send_card(context, chat_id, thinking_text())
            llm = self.app.summarizer if isinstance(self.app.summarizer, GameLLM) else None
            try:
                draft = await Bookie(self.app.clock, llm).draft(chat_id, text)
            except PorraError as error:
                answer = problem_text(error.problem)
            else:
                porra = await self._repo.create(chat_id, user_id, draft, self.app.clock.now())
                if porra is None:
                    answer = too_many_open_text()
                else:
                    answer, markup = await self._text(porra), porra_markup(porra)
            message_id = placeholder
            if not await edit_card(context, chat_id, placeholder, answer, markup):
                message_id = await send_card(context, chat_id, answer, markup)
            if porra is not None and message_id is not None:
                await self._repo.set_message_id(porra.id, message_id)
        except Exception:
            logger.exception("could not open a porra in chat %s", chat_id)
            await edit_card(context, chat_id, placeholder, usage_text())
        finally:
            self._inflight.discard(chat_id)

    async def _show_active(self, update: Update, context: BotSender, chat_id: int) -> None:
        active = await self._repo.active(chat_id)
        if not active:
            await self.reply(update, usage_text())
            return
        for porra in active:
            await self._post(context, porra)

    # -- buttons -----------------------------------------------------------

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        chat_id = self.chat_id(update)
        user = update.effective_user
        parts = (query.data or "").split(":")
        if chat_id is None or user is None or len(parts) < 3 or not parts[1].isdigit():
            await query.answer()
            return
        if await self.app.users.is_opted_out(chat_id, user.id):
            await query.answer(opted_out_text(), show_alert=True)
            return
        # The card shows names, and somebody who never wrote has none yet.
        await self.app.users.touch(
            chat_id, user.id, user.full_name, user.username, self.app.clock.now()
        )

        porra_id = int(parts[1])
        match parts[2:]:
            case ["b", option, stake] if option.isdigit() and (
                stake == ALL_IN or stake in map(str, STAKES)
            ):
                amount = None if stake == ALL_IN else int(stake)
                await self._bet(query, chat_id, porra_id, user.id, int(option), amount)
            case ["v", option] if option.lstrip("-").isdigit():
                await self._vote(query, context, chat_id, porra_id, user.id, int(option))
            case ["close"]:
                await self._close(query, chat_id, porra_id, user.id)
            case ["void"]:
                await self._cancel(query, chat_id, porra_id, user.id)
            case _:
                await query.answer()

    async def _bet(
        self,
        query: CallbackQuery,
        chat_id: int,
        porra_id: int,
        user_id: int,
        option: int,
        amount: int | None,
    ) -> None:
        result, riding = await self._repo.bet(
            chat_id, porra_id, user_id, option, amount, self.app.clock.now()
        )
        porra = await self._repo.get(chat_id, porra_id)
        placed = result is BetResult.PLACED
        label = porra.options[option] if placed and porra is not None else ""
        await query.answer(bet_alert(result, riding, label), show_alert=not placed)
        if porra is not None and result in (BetResult.PLACED, BetResult.CLOSED):
            await edit_pressed(query, await self._text(porra), porra_markup(porra))

    async def _vote(
        self,
        query: CallbackQuery,
        context: BotSender,
        chat_id: int,
        porra_id: int,
        user_id: int,
        option: int,
    ) -> None:
        porra = await self._repo.vote(chat_id, porra_id, user_id, option, self.app.clock.now())
        if porra is None:
            await query.answer(not_voting_alert(), show_alert=True)
            porra = await self._repo.get(chat_id, porra_id)
            if porra is not None:
                await edit_pressed(query, await self._text(porra), porra_markup(porra))
            return
        await query.answer(voted_alert())
        if porra.active:
            await edit_pressed(query, await self._text(porra), porra_markup(porra))
            return
        await edit_pressed(query, moved_text(porra))
        await self._announce(context, porra)

    async def _close(self, query: CallbackQuery, chat_id: int, porra_id: int, user_id: int) -> None:
        porra = await self._repo.get(chat_id, porra_id)
        if porra is None:
            await query.answer()
            return
        if porra.creator_user_id != user_id and not self.app.is_admin(user_id):
            await query.answer(not_yours_alert(), show_alert=True)
            return
        closed = await self._repo.close_betting(chat_id, porra_id, self.app.clock.now())
        await query.answer()
        porra = closed or porra
        await edit_pressed(query, await self._text(porra), porra_markup(porra))

    async def _cancel(
        self, query: CallbackQuery, chat_id: int, porra_id: int, user_id: int
    ) -> None:
        porra = await self._repo.cancel(
            chat_id,
            porra_id,
            user_id,
            self.app.clock.now(),
            is_admin=self.app.is_admin(user_id),
        )
        if porra is None:
            await query.answer(cannot_cancel_alert(), show_alert=True)
            return
        await query.answer()
        await edit_pressed(query, await self._text(porra))

    # -- periodic job ------------------------------------------------------

    async def tick(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Every minute: stop the bets that are due, and the votes that ran out."""
        await self.run_due(context)

    async def run_due(self, context: BotSender) -> None:
        now = self.app.clock.now()
        for chat_id, porra_id, status in await self._repo.due(now):
            if not self.app.allows_chat(chat_id):
                continue
            try:
                if status is PorraStatus.OPEN:
                    porra = await self._repo.close_betting(chat_id, porra_id, now)
                else:
                    porra = await self._repo.finish_vote(chat_id, porra_id, now)
                if porra is None:
                    continue
                await edit_card(context, chat_id, porra.message_id, moved_text(porra))
                if porra.active:
                    # A new message, so the question is at the bottom of the chat.
                    await self._post(context, porra)
                else:
                    await self._announce(context, porra)
            except Exception:
                # The state is already saved; /porra shows it again.
                logger.exception("porra %s: could not announce its new state", porra_id)

    # -- helpers -----------------------------------------------------------

    async def _post(self, context: BotSender, porra: Porra) -> None:
        message_id = await send_card(
            context, porra.chat_id, await self._text(porra), porra_markup(porra)
        )
        if message_id is not None:
            await self._repo.set_message_id(porra.id, message_id)

    async def _announce(self, context: BotSender, porra: Porra) -> None:
        names = await self.app.users.names(porra.chat_id, porra.user_ids())
        await self.say(context, porra.chat_id, result_text(porra, names))

    async def _text(self, porra: Porra) -> str:
        names = await self.app.users.names(porra.chat_id, porra.user_ids())
        return porra_text(porra, names, tz=self.app.clock.tz)
