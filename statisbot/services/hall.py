"""Hall of fame: read the ledger, rollup and messages, pick the records.

Nothing is persisted, so there is nothing for /forget, /progreso off or
retention to miss: a record exists only while the data behind it does.
"""

from __future__ import annotations

from statisbot.db.hall import HallRepository
from statisbot.domain.hall import (
    DEFAULT_HALL_RULES,
    HallOfFame,
    HallRecord,
    HallRules,
    latest_hour,
    longest_monologue,
    most_replies,
    most_stickers,
    ordered,
)
from statisbot.domain.ports import ActivityStore, PrefsStore, UserStore
from statisbot.domain.prefs import JOKES_PREF, PREF_ON
from statisbot.domain.time import ChatClock
from statisbot.services.streaks import HISTORY_START


class HallService:
    def __init__(
        self,
        repo: HallRepository,
        activity: ActivityStore,
        users: UserStore,
        prefs: PrefsStore,
        clock: ChatClock,
        rules: HallRules = DEFAULT_HALL_RULES,
    ) -> None:
        self._repo = repo
        self._activity = activity
        self._users = users
        self._prefs = prefs
        self._clock = clock
        self._rules = rules

    async def records(self, chat_id: int) -> tuple[HallRecord, ...]:
        rules = self._rules
        excluded = await self._repo.excluded(chat_id)
        # The longest monologue is a callout, so it is opt-in like the live one.
        jokers = await self._prefs.users_with(chat_id, JOKES_PREF, PREF_ON)

        def eligible(user_id: int) -> bool:
            return user_id not in excluded

        def joker(user_id: int) -> bool:
            return user_id in jokers and user_id not in excluded

        days = await self._activity.for_range(chat_id, HISTORY_START, self._clock.today())
        events = await self._repo.events(chat_id, self._clock)
        return ordered(
            [
                await self._repo.longest_message(chat_id),
                most_replies(days, eligible, rules),
                latest_hour(events, eligible, rules),
                most_stickers(events, eligible, rules),
                longest_monologue(events, joker, rules),
            ]
        )

    async def hall(self, chat_id: int) -> HallOfFame:
        records = await self.records(chat_id)
        names = await self._users.names(chat_id, sorted({record.user_id for record in records}))
        return HallOfFame(records=records, names=names)
