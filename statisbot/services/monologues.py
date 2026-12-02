"""Monologue callouts, on the ingest path.

The tracker is in memory and O(1) per message. The jokes opt-in is read only
when a run reaches the threshold and survives the cooldown and flat-chat
guards, so a normal message costs no database round trip.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime

from statisbot.domain.models import Message
from statisbot.domain.monologues import MonologueTracker
from statisbot.domain.ports import PrefsStore
from statisbot.domain.prefs import JOKES_PREF, PREF_ON
from statisbot.rendering.monologues import monologue_callout


class MonologueService:
    def __init__(
        self,
        prefs: PrefsStore,
        tracker: MonologueTracker | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self._prefs = prefs
        self._tracker = tracker or MonologueTracker()
        self._rng = rng or random.Random()

    async def observe(self, message: Message) -> str | None:
        """Feed a stored message; returns the callout to post, if any."""
        hit = self._tracker.observe(message.chat_id, message.user_id, message.ts_utc)
        if hit is None:
            return None
        if await self._prefs.get(hit.chat_id, hit.user_id, JOKES_PREF) != PREF_ON:
            return None
        self._tracker.record_callout(hit.chat_id, hit.user_id, message.ts_utc)
        return monologue_callout(message.username, hit.count, self._rng)

    def interrupt(self, chat_id: int, at: datetime) -> None:
        """A member who must not be tracked spoke: end the run, record nobody."""
        self._tracker.interrupt(chat_id, at if at.tzinfo is not None else at.replace(tzinfo=UTC))
