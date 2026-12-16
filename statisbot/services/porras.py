"""/porra: turn what somebody typed into a bet."""

from __future__ import annotations

import logging

from statisbot.domain.porras import (
    BOOKIE_SYSTEM,
    PorraDraft,
    PorraError,
    PorraProblem,
    bookie_prompt,
    parse_draft,
    parse_exact,
)
from statisbot.domain.time import ChatClock
from statisbot.services.games import GameLLM

logger = logging.getLogger(__name__)


class Bookie:
    """Exact syntax is parsed here; free text needs the LLM."""

    def __init__(self, clock: ChatClock, llm: GameLLM | None) -> None:
        self._clock = clock
        self._llm = llm

    async def draft(self, chat_id: int, text: str) -> PorraDraft:
        """Raises :class:`PorraError` when there is no bet to make."""
        now, tz = self._clock.now(), self._clock.tz
        exact = parse_exact(text, now, tz)
        if exact is not None:
            return exact
        if self._llm is None:
            raise PorraError(PorraProblem.USAGE)
        raw = await self._llm.play(
            system=BOOKIE_SYSTEM,
            prompt=bookie_prompt(text, now, tz),
            chat_id=chat_id,
            temperature=0.2,
            max_tokens=250,
        )
        draft = parse_draft(raw, now, tz)
        if draft is None:
            logger.warning("no usable bet from the LLM for chat %s", chat_id)
            raise PorraError(PorraProblem.USAGE)
        return draft
