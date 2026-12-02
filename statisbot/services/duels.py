"""Weekly 1v1 duels: Monday settlement, Monday pairing and /duelo.

On Monday the task settles the week that just ended, then draws and stores the
new week's pairings, and only then renders the announcement from what is
stored. A missed Monday is not replayed: the old week stays unsettled and
nobody is crowned after the fact.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Sequence
from datetime import date, datetime, timedelta

from statisbot.db.duels import DuelRepository
from statisbot.domain.duels import (
    ACTIVE_WINDOW_DAYS,
    DuelBoard,
    DuelEntry,
    DuelOutcome,
    DuelScore,
    DuelWeek,
    decide,
    duel_rules,
    pair_members,
    score_week,
)
from statisbot.domain.ports import ActivityStore
from statisbot.domain.scoring import RULES_VERSION, DuelRules
from statisbot.domain.time import ChatClock
from statisbot.rendering.duels import duel_announcement
from statisbot.services.scheduler import CatchUp, CatchUpMode

logger = logging.getLogger(__name__)

WEEK = timedelta(days=7)


class DuelService:
    def __init__(self, repo: DuelRepository, activity: ActivityStore) -> None:
        self._repo = repo
        self._activity = activity

    async def week(self, chat_id: int, week_start: date) -> DuelWeek | None:
        return await self._repo.week(chat_id, week_start)

    async def open_week(
        self,
        chat_id: int,
        week_start: date,
        rng: random.Random,
        *,
        now: datetime,
    ) -> bool:
        """Draw and store this week's pairings, once.

        An existing week is never redrawn: that is what keeps a restart from
        reshuffling who plays whom.
        """
        if await self._repo.week(chat_id, week_start) is not None:
            return False
        members = await self._repo.active_members(
            chat_id,
            week_start - timedelta(days=ACTIVE_WINDOW_DAYS),
            week_start - timedelta(days=1),
        )
        pairings = pair_members(members, rng)
        return await self._repo.create_week(chat_id, week_start, RULES_VERSION, pairings, now)

    async def settle_week(
        self,
        chat_id: int,
        week_start: date,
        *,
        today: date,
        now: datetime,
    ) -> bool:
        """Score a finished week and crown its winners, on the Monday after only.

        The date guard is the second line of defence after ``CatchUp.NONE``:
        whatever calls this late, a week that missed its Monday stays without
        a crown.
        """
        if today != week_start + WEEK:
            logger.info(
                "duel: not settling chat %s week %s on %s; only the Monday after may",
                chat_id,
                week_start,
                today,
            )
            return False
        week = await self._repo.week(chat_id, week_start)
        if week is None or week.settled:
            return False

        rules = duel_rules(week.rules_version)
        scores = {
            entry.user_id: await self._score(
                chat_id, entry.user_id, week_start, week.week_end, rules
            )
            for entry in week.entries
        }
        results: dict[int, tuple[DuelOutcome, DuelScore]] = {}
        for match in week.matches():
            for entry in match:
                results[entry.user_id] = (_outcome(entry, match, scores), scores[entry.user_id])
        return await self._repo.settle_week(chat_id, week_start, results, now)

    async def board(self, chat_id: int, today: date) -> DuelBoard:
        """This week's pairings with live scores so far, and last week's crowns."""
        week_start = today - timedelta(days=today.weekday())
        week = await self._repo.week(chat_id, week_start)
        previous = await self._repo.week(chat_id, week_start - WEEK)
        rules = duel_rules(week.rules_version if week is not None else RULES_VERSION)

        live: dict[int, DuelScore] = {}
        if week is not None:
            for entry in week.entries:
                live[entry.user_id] = await self._score(
                    chat_id, entry.user_id, week_start, today, rules
                )
        crowned = previous.crowned if previous is not None else ()
        names = await self._repo.names(chat_id, _user_ids(week, previous))
        return DuelBoard(
            week_start=week_start,
            through=today,
            week=week,
            live=live,
            crowned=crowned,
            names=names,
            rules=rules,
        )

    async def announcement(self, chat_id: int, week_start: date) -> str:
        """Monday post, rendered only from stored state."""
        current = await self._repo.week(chat_id, week_start)
        previous = await self._repo.week(chat_id, week_start - WEEK)
        if previous is not None and not previous.settled:
            previous = None
        names = await self._repo.names(chat_id, _user_ids(current, previous))
        return duel_announcement(current, previous, names)

    async def _score(
        self,
        chat_id: int,
        user_id: int,
        start: date,
        end: date,
        rules: DuelRules,
    ) -> DuelScore:
        rows = await self._activity.for_user(chat_id, user_id, start, end)
        return score_week(rules, [(row.local_date, row.activity) for row in rows])


class DuelTask:
    """Monday at 00:00:10: settle last week, pair this week, announce both."""

    name = "duel"
    # Never replayed: a duel announced on Wednesday would crown last week late.
    catch_up = CatchUp(mode=CatchUpMode.NONE)

    def __init__(self, duels: DuelService, clock: ChatClock) -> None:
        self._duels = duels
        self._clock = clock

    def due_periods(
        self,
        clock: ChatClock,
        now: datetime,
        *,
        catch_up: bool,
    ) -> Sequence[date]:
        today = clock.today()
        if catch_up or today.weekday() != 0:
            return []
        return [today]

    def period_end(self, period: date) -> date:
        return period + timedelta(days=6)

    async def compute(
        self,
        chat_id: int,
        period: date,
        rng: random.Random,
    ) -> None:
        today = self._clock.today()
        now = self._clock.now()
        await self._duels.settle_week(chat_id, period - WEEK, today=today, now=now)
        await self._duels.open_week(chat_id, period, rng, now=now)

    async def render(self, chat_id: int, period: date) -> str:
        return await self._duels.announcement(chat_id, period)


def _outcome(
    entry: DuelEntry,
    match: Sequence[DuelEntry],
    scores: dict[int, DuelScore],
) -> DuelOutcome:
    if entry.is_bye:
        return DuelOutcome.BYE
    rival = next((other for other in match if other.user_id != entry.user_id), None)
    if rival is None:
        return DuelOutcome.NO_RIVAL
    return decide(scores[entry.user_id], scores[rival.user_id])


def _user_ids(*weeks: DuelWeek | None) -> list[int]:
    ids: set[int] = set()
    for week in weeks:
        if week is None:
            continue
        for entry in week.entries:
            ids.add(entry.user_id)
            if entry.rival_user_id is not None:
                ids.add(entry.rival_user_id)
    return sorted(ids)
