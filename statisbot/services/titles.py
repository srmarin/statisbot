"""Weekly titles: read the ledger/rollup, award, persist, read back.

The awards are computed once per completed week and stored with the rules
version. Rendering always reads the stored rows, so a timezone change, message
retention or a later rules change cannot rewrite a week that was announced.
"""

from __future__ import annotations

from datetime import date, timedelta

from statisbot.db.titles import TitleRepository
from statisbot.domain.ports import ActivityStore, PrefsStore
from statisbot.domain.prefs import JOKES_PREF, PREF_ON
from statisbot.domain.time import ChatClock
from statisbot.domain.titles import (
    LAST_HOUR,
    TITLE_RULES_VERSION,
    GhostCandidate,
    StoredTitle,
    TitleAward,
    award_titles,
    capped_messages,
    capped_week,
    title_rules_for,
)


class TitleService:
    def __init__(
        self,
        repo: TitleRepository,
        activity: ActivityStore,
        prefs: PrefsStore,
        clock: ChatClock,
        *,
        rules_version: int = TITLE_RULES_VERSION,
    ) -> None:
        self._repo = repo
        self._activity = activity
        self._prefs = prefs
        self._clock = clock
        self._rules = title_rules_for(rules_version)

    async def compute(self, chat_id: int, week_start: date) -> tuple[TitleAward, ...]:
        """Awards for the Monday-Sunday week starting ``week_start``. Not persisted."""
        rules = self._rules
        week_end = week_start + timedelta(days=6)
        days = await self._activity.for_range(chat_id, week_start, week_end)
        last_hour = await self._activity.hour_counts(
            chat_id, week_start, week_end, self._clock, LAST_HOUR
        )
        members = capped_week(rules, days, last_hour)

        # Only members who opted in can be El Fantasma. Everyone else is never
        # even passed to the award function.
        opted_in = await self._prefs.users_with(chat_id, JOKES_PREF, PREF_ON)
        ghosts: tuple[GhostCandidate, ...] = ()
        if opted_in:
            lookback_start = week_start - timedelta(days=rules.ghost_lookback_days)
            recent = capped_messages(
                rules,
                await self._activity.for_range(
                    chat_id, lookback_start, week_start - timedelta(days=1)
                ),
            )
            ghosts = tuple(
                GhostCandidate(user_id=user_id, recent_messages=recent.get(user_id, 0))
                for user_id in sorted(opted_in)
            )
        return award_titles(rules, members, ghosts)

    async def award_week(self, chat_id: int, week_start: date) -> tuple[StoredTitle, ...]:
        """Compute and persist a week once; afterwards always read it back."""
        stored = await self._repo.for_week(chat_id, week_start)
        if stored:
            return stored
        awards = await self.compute(chat_id, week_start)
        await self._repo.save_week(
            chat_id,
            week_start,
            awards,
            rules_version=self._rules.version,
            now=self._clock.now(),
        )
        return await self._repo.for_week(chat_id, week_start)

    async def for_week(self, chat_id: int, week_start: date) -> tuple[StoredTitle, ...]:
        return await self._repo.for_week(chat_id, week_start)

    async def latest(self, chat_id: int) -> tuple[StoredTitle, ...]:
        """The most recent awarded week, awarding the last completed one if due.

        A week missed while the bot was down is awarded on the first /apodos
        instead of never.
        """
        last_week = self._clock.week_start(self._clock.today()) - timedelta(days=7)
        await self.award_week(chat_id, last_week)
        latest = await self._repo.latest_week(chat_id)
        if latest is None:
            return ()
        return await self._repo.for_week(chat_id, latest)
