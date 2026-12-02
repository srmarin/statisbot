"""/sorteo: who goes into the draw, from the activity rollup and opt-outs.

Nothing is stored: a draw is computed, announced and forgotten.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Collection, Sequence
from datetime import date, timedelta

from statisbot.domain.ports import ActivityStore, PrefsStore, UserStore
from statisbot.domain.raffle import RAFFLE_WINDOW_DAYS, Entrant, RaffleMode, tickets_for
from statisbot.services.streaks import StreakService


class RaffleService:
    def __init__(self, activity: ActivityStore, users: UserStore, prefs: PrefsStore) -> None:
        self._activity = activity
        self._users = users
        # Same "takes part" rule as streaks, duels and quests: /forget anywhere
        # or /progreso off in this chat keeps a member out of every game.
        self._members = StreakService(activity, users, prefs)

    async def resolve(self, chat_id: int, handle: str) -> int | None:
        found = await self._users.resolve(chat_id, handle)
        return found[0] if found is not None else None

    async def entrants(
        self,
        chat_id: int,
        today: date,
        mode: RaffleMode,
        *,
        explicit: Sequence[int] | None = None,
        exclude: Collection[int] = (),
    ) -> tuple[Entrant, ...]:
        """Everyone active in the window, or exactly ``explicit``, minus opt-outs.

        Active days are read once for both purposes: picking the default
        participants and, in cruel mode, weighting them.
        """
        start = today - timedelta(days=RAFFLE_WINDOW_DAYS - 1)
        active_days: Counter[int] = Counter()
        for row in await self._activity.for_range(chat_id, start, today):
            # Being replied to is not speaking.
            if row.activity.messages > 0:
                active_days[row.user_id] += 1

        candidates = list(active_days) if explicit is None else list(explicit)
        eligible = [
            user_id
            for user_id in dict.fromkeys(candidates)
            if user_id not in exclude and await self._members.participates(chat_id, user_id)
        ]
        return tickets_for(eligible, active_days, mode)

    async def names(self, chat_id: int, user_ids: Sequence[int]) -> dict[int, str]:
        return await self._users.names(chat_id, user_ids)
