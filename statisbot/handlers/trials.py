"""/juicio and /juicios.

The LLM can take a while, so the command only validates, posts a placeholder
and leaves the trial to an application task. One trial per chat at a time, with
a cooldown: each one costs money.
"""

from __future__ import annotations

import logging
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity, Update
from telegram.ext import ContextTypes

from statisbot.context import AppContext
from statisbot.db.trials import TrialRepository
from statisbot.domain.trials import (
    AppealResult,
    AppealVote,
    JudgedTrial,
    Refusal,
    Trial,
    TrialStatus,
    VoteResult,
)
from statisbot.handlers.base import BaseHandler, BotSender
from statisbot.handlers.cards import edit_card, edit_pressed, send_card
from statisbot.rendering.trials import (
    appeal_text,
    closed_appeal_text,
    court_busy_text,
    deliberating_text,
    opted_out_text,
    records_text,
    refusal_text,
    settled_text,
    too_many_parties_text,
    unknown_party_text,
    verdict_text,
)
from statisbot.services.games import GameLLM
from statisbot.services.trials import TrialService

logger = logging.getLogger(__name__)

CALLBACK_PATTERN = r"^tr:"
COOLDOWN_SECONDS = 60.0


def _appeal_markup(trial_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("📣 Apelar (solo quien pierde)", callback_data=f"tr:{trial_id}:a")]]
    )


def _jury_markup(trial_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "👨‍⚖️ Confirmar", callback_data=f"tr:{trial_id}:{AppealVote.UPHOLD}"
                ),
                InlineKeyboardButton(
                    "🔄 Anular", callback_data=f"tr:{trial_id}:{AppealVote.OVERTURN}"
                ),
            ]
        ]
    )


class TrialHandlers(BaseHandler):
    def __init__(self, app: AppContext) -> None:
        super().__init__(app)
        self._repo = TrialRepository(app.db)
        self._inflight: set[int] = set()
        self._last: dict[int, float] = {}

    def _service(self) -> TrialService:
        judge = self.app.summarizer if isinstance(self.app.summarizer, GameLLM) else None
        return TrialService(self._repo, self.app.messages, self.app.prefs, self.app.clock, judge)

    # -- commands ----------------------------------------------------------

    async def trial(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        user = update.effective_user
        message = update.effective_message
        if chat_id is None or user is None or message is None:
            return
        if await self.app.users.is_opted_out(chat_id, user.id):
            await self.reply(update, opted_out_text())
            return

        parties: set[int] = set()
        words: list[str] = []
        for word in context.args or []:
            if not word.startswith("@"):
                words.append(word)
                continue
            found = await self.app.users.resolve(chat_id, word.rstrip(",.;:"))
            if found is None:
                await self.reply(update, unknown_party_text())
                return
            parties.add(found[0])
        # Members without a @handle arrive as text mentions carrying the user.
        for entity in message.entities or ():
            if entity.type == MessageEntity.TEXT_MENTION and entity.user is not None:
                parties.add(entity.user.id)
        if len(parties) > 2:
            await self.reply(update, too_many_parties_text())
            return

        if chat_id in self._inflight or (
            time.monotonic() - self._last.get(chat_id, -COOLDOWN_SECONDS) < COOLDOWN_SECONDS
        ):
            await self.reply(update, court_busy_text())
            return

        replied = message.reply_to_message
        author = replied.from_user if replied is not None else None
        self._inflight.add(chat_id)
        context.application.create_task(
            self.run_trial(
                context,
                chat_id,
                user.id,
                motive=" ".join(words),
                required=frozenset(parties),
                anchor=replied.date if replied is not None else None,
                anchor_author=author.id if author is not None else None,
            ),
            update=update,
            name=f"trial:{chat_id}",
        )

    async def run_trial(
        self, context: BotSender, chat_id: int, requester_id: int, **case: object
    ) -> None:
        """Deliberate and publish. Owns the chat's slot until it ends."""
        placeholder: int | None = None
        try:
            placeholder = await send_card(context, chat_id, deliberating_text())
            outcome = await self._service().hold(chat_id, requester_id, **case)  # type: ignore[arg-type]
            if isinstance(outcome, JudgedTrial):
                # Only a real ruling starts the cooldown: a refusal was free or
                # nearly, and the next try may name the right people.
                self._last[chat_id] = time.monotonic()
                await self._publish(context, outcome, placeholder)
                return
            await self._replace(context, chat_id, placeholder, refusal_text(outcome))
        except Exception:
            logger.exception("trial failed for chat %s", chat_id)
            await edit_card(context, chat_id, placeholder, refusal_text(Refusal.JUDGE_FAILED))
        finally:
            self._inflight.discard(chat_id)

    async def _publish(
        self, context: BotSender, judged: JudgedTrial, placeholder: int | None
    ) -> None:
        trial = judged.trial
        names = await self._names(trial, judged.contempt_user_id)
        message_id = await self._replace(
            context,
            trial.chat_id,
            placeholder,
            verdict_text(trial, names, judged),
            _appeal_markup(trial.id),
        )
        if message_id is not None:
            await self._repo.set_message_id(trial.id, message_id)

    @staticmethod
    async def _replace(
        context: BotSender,
        chat_id: int,
        placeholder: int | None,
        text: str,
        markup: InlineKeyboardMarkup | None = None,
    ) -> int | None:
        if await edit_card(context, chat_id, placeholder, text, markup):
            return placeholder
        return await send_card(context, chat_id, text, markup)

    async def records(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        chat_id = self.chat_id(update)
        if chat_id is None:
            return
        records = await self._repo.records(chat_id)
        names = await self.app.users.names(chat_id, [record.user_id for record in records])
        await self.reply(update, records_text(records, names))

    # -- buttons -----------------------------------------------------------

    async def callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        query = update.callback_query
        if query is None:
            return
        chat_id = self.chat_id(update)
        user = update.effective_user
        _, _, rest = (query.data or "").partition(":")
        raw_id, _, action = rest.partition(":")
        if chat_id is None or user is None or not raw_id.isdigit():
            await query.answer()
            return
        if await self.app.users.is_opted_out(chat_id, user.id):
            await query.answer(opted_out_text(), show_alert=True)
            return

        trial_id, now = int(raw_id), self.app.clock.now()
        if action == "a":
            result = await self._repo.appeal(chat_id, trial_id, user.id, now)
            alert = {
                AppealResult.OPENED: "Apelación admitida. A llorar al jurado.",
                AppealResult.NOT_LOSER: "Solo puede apelar quien ha perdido.",
                AppealResult.UNAVAILABLE: "Esta sentencia ya no se puede apelar.",
            }[result]
            await query.answer(alert, show_alert=result is not AppealResult.OPENED)
            if result is AppealResult.NOT_LOSER:
                return
        elif action in set(AppealVote):
            voted = await self._repo.vote(chat_id, trial_id, user.id, AppealVote(action), now)
            alert = {
                VoteResult.COUNTED: "Voto apuntado. Puedes cambiarlo.",
                VoteResult.IS_PARTY: "Eres parte del juicio: no votas. Buen intento.",
                VoteResult.CLOSED: "Esta apelación ya está cerrada.",
            }[voted]
            await query.answer(alert, show_alert=voted is not VoteResult.COUNTED)
            if voted is VoteResult.IS_PARTY:
                return
            if voted is VoteResult.COUNTED and (await self._repo.tally(trial_id)).decided:
                await self._close(context, chat_id, trial_id)
                return
        else:
            await query.answer()
            return

        trial = await self._repo.get(chat_id, trial_id)
        if trial is None:
            return
        names = await self._names(trial)
        if trial.status is TrialStatus.APPEALED:
            tally = await self._repo.tally(trial_id)
            await edit_pressed(query, appeal_text(trial, names, tally), _jury_markup(trial_id))
        else:
            await edit_pressed(query, settled_text(trial, names))

    # -- periodic job ------------------------------------------------------

    async def tick(self, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Every minute: close the appeals whose vote is over."""
        await self.run_due(context)

    async def run_due(self, context: BotSender) -> None:
        for trial in await self._repo.due_appeals(self.app.clock.now()):
            if not self.app.allows_chat(trial.chat_id):
                continue
            try:
                await self._close(context, trial.chat_id, trial.id)
            except Exception:
                # Already settled in the database, so it is not announced twice.
                logger.exception("trial %s: could not announce the appeal", trial.id)

    async def _close(self, context: BotSender, chat_id: int, trial_id: int) -> None:
        closed = await self._repo.close_appeal(chat_id, trial_id, self.app.clock.now())
        if closed is None:
            return
        names = await self._names(closed.trial)
        await edit_card(
            context, chat_id, closed.trial.message_id, settled_text(closed.trial, names)
        )
        await self.say(context, chat_id, closed_appeal_text(closed, names))

    async def _names(self, trial: Trial, *extra: int | None) -> dict[int, str]:
        wanted = {trial.winner_user_id, trial.loser_user_id, *extra} - {None}
        return await self.app.users.names(
            trial.chat_id, [user_id for user_id in wanted if user_id is not None]
        )
