"""Streaks from the daily activity rollup, and their 21:00 edition section.

There is no streak table: a streak is derived from ``member_daily_activity``
on demand. The rollup is rebuilt from the event ledger after a timezone change,
/forget or /progreso off, so streaks follow those automatically and cannot
drift from the data they describe.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date

from statisbot.domain.ports import ActivityStore, PrefsStore, UserStore
from statisbot.domain.streaks import (
    NUDGE_CAP,
    Streak,
    compute_streak,
    evening_nudges,
    rank_streaks,
)
from statisbot.rendering.streaks import edition_streaks_block
from statisbot.services.editions import EditionContext

# The rollup is small (one row per member and active day), so the full history
# is read: the best streak can be arbitrarily old.
HISTORY_START = date(2000, 1, 1)


class StreakService:
    def __init__(self, activity: ActivityStore, users: UserStore, prefs: PrefsStore) -> None:
        self._activity = activity
        self._users = users
        self._prefs = prefs

    async def for_chat(self, chat_id: int, today: date) -> tuple[Streak, ...]:
        """Ranked streaks of every member who still takes part in progression."""
        days = await self.active_days(chat_id, today)
        return rank_streaks(
            compute_streak(user_id, active, today) for user_id, active in days.items()
        )

    async def active_days(self, chat_id: int, today: date) -> dict[int, list[date]]:
        """Local dates on which each participating member spoke, up to ``today``.

        Shared with anything else grown from active days (the plant), so every
        feature agrees on what an active day is and who takes part.
        """
        days: defaultdict[int, list[date]] = defaultdict(list)
        for row in await self._activity.for_range(chat_id, HISTORY_START, today):
            # A row can exist only because someone replied to this member;
            # being replied to is not speaking.
            if row.activity.messages > 0:
                days[row.user_id].append(row.local_date)

        return {
            user_id: active
            for user_id, active in days.items()
            if await self.participates(chat_id, user_id)
        }

    async def participates(self, chat_id: int, user_id: int) -> bool:
        """False after /progreso off in this chat or /forget anywhere.

        The rollup already drops those members' rows; checking again here keeps
        a streak from surfacing in the window between a preference change and
        the rollup rebuild.
        """
        if await self._users.is_opted_out(chat_id, user_id):
            return False
        return await self._prefs.get(chat_id, user_id, "progression") != "off"

    async def names(self, chat_id: int, user_ids: list[int]) -> dict[int, str]:
        return await self._users.names(chat_id, user_ids)


class StreakSection:
    """Evening block: top live streaks, plus one capped at-risk/broken nudge.

    The edition runs once per chat per day (the scheduler's claim), so the
    nudge cannot repeat on the same day, and a broken streak is only reported
    on the day after its last missed day.
    """

    name = "rachas"
    order = 10
    optional = True

    def __init__(self, service: StreakService, *, cap: int = NUDGE_CAP) -> None:
        self._service = service
        self._cap = cap

    async def build(self, context: EditionContext) -> str | None:
        streaks = await self._service.for_chat(context.chat_id, context.day)
        leaders = streaks[: self._cap]
        nudges = evening_nudges(streaks, cap=self._cap)
        ids = sorted({s.user_id for s in leaders} | {n.user_id for n in nudges})
        names = await self._service.names(context.chat_id, ids)
        return edition_streaks_block(leaders, nudges, names)
