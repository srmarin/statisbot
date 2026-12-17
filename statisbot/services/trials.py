"""/juicio: gather the evidence, ask the judge, store the ruling."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from statisbot.db.trials import TrialRepository
from statisbot.domain.answers import extract_json
from statisbot.domain.ports import MessageStore, PrefsStore
from statisbot.domain.prefs import JOKES_PREF, PREF_OFF
from statisbot.domain.time import ChatClock
from statisbot.domain.trials import (
    ANCHOR_AFTER,
    ANCHOR_BEFORE,
    JUDGE_SYSTEM,
    LOOKBACK,
    JudgedTrial,
    Refusal,
    judge_prompt,
    label_participants,
    parse_verdict,
    participant_names,
    select_evidence,
)
from statisbot.services.games import GameLLM
from statisbot.services.llm import LLMFailure

logger = logging.getLogger(__name__)

# About three times a normal ruling: a truncated answer is not valid JSON.
JUDGE_MAX_TOKENS = 1200
# A malformed answer is usually a one-off; a second one is not worth the money.
JUDGE_ATTEMPTS = 2


class TrialService:
    def __init__(
        self,
        repo: TrialRepository,
        messages: MessageStore,
        prefs: PrefsStore,
        clock: ChatClock,
        judge: GameLLM | None,
    ) -> None:
        self._repo = repo
        self._messages = messages
        self._prefs = prefs
        self._clock = clock
        self._judge = judge

    async def hold(
        self,
        chat_id: int,
        requester_id: int,
        *,
        motive: str = "",
        required: frozenset[int] = frozenset(),
        anchor: datetime | None = None,
        anchor_author: int | None = None,
    ) -> JudgedTrial | Refusal:
        """Try the current quarrel, or the one around ``anchor``.

        ``required`` are members named in the command and must be parties. The
        author of the replied-to message is one too, as long as there is room.
        Whoever said ``/bromas off`` is left out, words included.
        """
        if self._judge is None:
            return Refusal.NO_JUDGE

        now = self._clock.now()
        if anchor is None:
            start, end = now - LOOKBACK, now + timedelta(seconds=1)
        else:
            start, end = anchor - ANCHOR_BEFORE, anchor + ANCHOR_AFTER
        evidence = select_evidence(
            await self._messages.for_window(chat_id, start, end),
            excluded=await self._prefs.users_with(chat_id, JOKES_PREF, PREF_OFF),
            anchored=anchor is not None,
        )
        labels = label_participants(evidence)
        present = frozenset(labels.values())
        if not required <= present:
            return Refusal.PARTY_ABSENT
        if len(present) < 2:
            return Refusal.NO_QUARREL
        if anchor_author in present and len(required) < 2:
            required = required | {anchor_author}

        prompt = judge_prompt(evidence, labels, motive=motive, required=required)
        names = participant_names(evidence)
        for _ in range(JUDGE_ATTEMPTS):
            raw = await self._judge.play(
                system=JUDGE_SYSTEM,
                prompt=prompt,
                chat_id=chat_id,
                temperature=0.8,
                max_tokens=JUDGE_MAX_TOKENS,
            )
            if raw is None:
                # No budget or no model: asking again changes nothing.
                if self._judge.game_failure() is LLMFailure.BUDGET:
                    return Refusal.NO_BUDGET
                return Refusal.JUDGE_DOWN
            verdict = parse_verdict(raw, labels, names, required=required)
            if isinstance(verdict, Refusal):
                return verdict
            if verdict is not None:
                return await self._repo.create(chat_id, requester_id, verdict, now)
            # What it said quotes the chat, so only its shape is logged.
            logger.warning(
                "unusable ruling for chat %s: %s chars, %s",
                chat_id,
                len(raw),
                "wrong parties or empty ruling" if extract_json(raw) else "not a JSON object",
            )
        return Refusal.JUDGE_FAILED
