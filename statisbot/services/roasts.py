"""Weekly roast: pick an opted-in member, ask the LLM once, persist, read back.

The roast is computed once per completed week, before the weekly report is
sent, and stored. A retried delivery renders the stored row, so the LLM is
never paid twice for the same week.

The LLM is optional. With no gateway, an exhausted roast budget or a failed
call, the roast falls back to a canned line built from the same numbers.
"""

from __future__ import annotations

import logging
import random
from datetime import date, timedelta
from typing import Protocol, runtime_checkable

from statisbot.db.roasts import RoastRepository
from statisbot.domain.ports import ActivityStore, PrefsStore, UserStore
from statisbot.domain.prefs import JOKES_PREF, PREF_ON
from statisbot.domain.roasts import (
    RoastSource,
    StoredRoast,
    canned_roast,
    clean_roast,
    pick_target,
    roast_prompt,
    weekly_facts,
)
from statisbot.domain.time import ChatClock

logger = logging.getLogger(__name__)


@runtime_checkable
class Roaster(Protocol):
    """The slice of the LLM gateway the roast needs."""

    async def roast(self, prompt: str, *, chat_id: int | None = None) -> str | None: ...


class RoastService:
    def __init__(
        self,
        repo: RoastRepository,
        activity: ActivityStore,
        prefs: PrefsStore,
        users: UserStore,
        clock: ChatClock,
        roaster: Roaster | None = None,
    ) -> None:
        self._repo = repo
        self._activity = activity
        self._prefs = prefs
        self._users = users
        self._clock = clock
        self._roaster = roaster

    async def roast_week(
        self,
        chat_id: int,
        week_start: date,
        rng: random.Random,
    ) -> StoredRoast | None:
        """Compute and persist the week's roast once; afterwards read it back."""
        stored = await self._repo.for_week(chat_id, week_start)
        if stored is not None:
            return stored

        opted_in = await self._prefs.users_with(chat_id, JOKES_PREF, PREF_ON)
        if not opted_in:
            return None
        days = await self._activity.for_range(chat_id, week_start, week_start + timedelta(days=6))
        names = await self._users.names(chat_id, sorted(opted_in))
        facts = weekly_facts(days, names, opted_in)
        previous = await self._repo.previous_target(chat_id, week_start)
        target = pick_target(facts, rng, previous=previous)
        if target is None:
            return None

        text: str | None = None
        source = RoastSource.CANNED
        if self._roaster is not None:
            try:
                text = clean_roast(await self._roaster.roast(roast_prompt(target), chat_id=chat_id))
            except Exception:
                # The gateway already swallows provider errors; this is for
                # anything unexpected. The canned line still goes out.
                logger.exception("roast LLM call failed for chat %s", chat_id)
                text = None
            if text is not None:
                source = RoastSource.LLM
        if text is None:
            text = canned_roast(target, rng)

        await self._repo.save(chat_id, week_start, target.user_id, text, source, self._clock.now())
        return await self._repo.for_week(chat_id, week_start)

    async def for_week(self, chat_id: int, week_start: date) -> StoredRoast | None:
        """The stored roast, unless its target has since left the joke."""
        stored = await self._repo.for_week(chat_id, week_start)
        if stored is None:
            return None
        if await self._prefs.get(chat_id, stored.user_id, JOKES_PREF) != PREF_ON:
            return None
        return stored
