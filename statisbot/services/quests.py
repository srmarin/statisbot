"""Weekly quests: Monday draw, completion, /misiones and the Monday edition note.

On Monday the task closes the week that just ended (recording every quest
that was completed) and then draws and stores three quests per active member.
Nothing is posted by the task itself: the 21:00 edition carries a short note,
so quests do not add another ping to the chat.

Completion is recorded whenever progress is looked at (/misiones) and once
more when the week is closed. Both go through the same guarded write, so a
quest is rewarded at most once however many times it is seen.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Sequence
from datetime import date, datetime, timedelta

from statisbot.db.quests import QuestRepository
from statisbot.domain.ports import UserStore
from statisbot.domain.quests import (
    ACTIVE_WINDOW_DAYS,
    QUEST_RULES_VERSION,
    QuestAssignment,
    QuestBoard,
    QuestEvent,
    QuestLine,
    draw_quests,
    evaluate,
)
from statisbot.domain.time import ChatClock
from statisbot.rendering.quests import edition_quests_block
from statisbot.services.editions import EditionContext
from statisbot.services.scheduler import CatchUp, CatchUpMode, rng_for

logger = logging.getLogger(__name__)

WEEK = timedelta(days=7)
TASK_NAME = "quests"


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


class QuestService:
    def __init__(self, repo: QuestRepository, users: UserStore, clock: ChatClock) -> None:
        self._repo = repo
        self._users = users
        self._clock = clock

    async def assign_member(
        self,
        chat_id: int,
        week_start: date,
        user_id: int,
        *,
        now: datetime,
    ) -> bool:
        """Draw and store one member's quests for the week, once.

        The seed is per member, so whether someone else got quests first never
        changes yours, and a restart redraws exactly the same three. The stored
        rows are what really pins them.
        """
        if not await self._repo.eligible(chat_id, user_id):
            return False
        rng = rng_for(TASK_NAME, str(chat_id), week_start.isoformat(), str(user_id))
        return await self._repo.assign(
            chat_id,
            week_start,
            user_id,
            draw_quests(rng),
            rules_version=QUEST_RULES_VERSION,
            now=now,
        )

    async def open_week(self, chat_id: int, week_start: date, *, now: datetime) -> int:
        """Give quests to everyone active in the previous two weeks."""
        members = await self._repo.active_members(
            chat_id,
            week_start - timedelta(days=ACTIVE_WINDOW_DAYS),
            week_start - timedelta(days=1),
        )
        assigned = 0
        for user_id in members:
            assigned += await self.assign_member(chat_id, week_start, user_id, now=now)
        return assigned

    async def close_week(self, chat_id: int, week_start: date, *, now: datetime) -> int:
        """Record every quest completed in a finished week. Returns how many were new."""
        assignments = await self._repo.for_week(chat_id, week_start)
        pending = [item for item in assignments if not item.completed]
        if not pending:
            return 0
        events = await self._repo.events(
            chat_id, week_start, week_start + timedelta(days=6), self._clock
        )
        completed = 0
        for assignment in pending:
            if not await self._repo.eligible(chat_id, assignment.user_id):
                continue
            progress = evaluate(
                assignment.quest,
                assignment.target,
                assignment.user_id,
                events,
                week_closed=True,
            )
            if progress.done:
                completed += await self._repo.complete(
                    chat_id, week_start, assignment.user_id, assignment.quest, now
                )
        return completed

    async def board(self, chat_id: int, user_id: int, today: date) -> QuestBoard:
        """A member's quests this week, with progress so far.

        A member who was quiet before Monday gets their quests here, the first
        time they ask. Quests completed so far are recorded on the way.
        """
        week_start = _monday(today)
        now = self._clock.now()
        await self.assign_member(chat_id, week_start, user_id, now=now)
        assignments = await self._repo.for_member(chat_id, week_start, user_id)
        if not assignments:
            return QuestBoard(week_start=week_start, through=today, lines=())

        events = await self._repo.events(chat_id, week_start, today, self._clock)
        lines = [await self._line(item, events, now) for item in assignments]
        return QuestBoard(week_start=week_start, through=today, lines=tuple(lines))

    async def _line(
        self,
        assignment: QuestAssignment,
        events: Sequence[QuestEvent],
        now: datetime,
    ) -> QuestLine:
        progress = evaluate(
            assignment.quest,
            assignment.target,
            assignment.user_id,
            events,
            week_closed=False,
        )
        if progress.done and not assignment.completed:
            await self._repo.complete(
                assignment.chat_id,
                assignment.week_start,
                assignment.user_id,
                assignment.quest,
                now,
            )
            stored = await self._repo.for_member(
                assignment.chat_id, assignment.week_start, assignment.user_id
            )
            assignment = next(item for item in stored if item.quest is assignment.quest)
        return QuestLine(assignment=assignment, progress=progress)

    async def week(self, chat_id: int, week_start: date) -> tuple[QuestAssignment, ...]:
        return await self._repo.for_week(chat_id, week_start)

    async def names(self, chat_id: int, user_ids: Sequence[int]) -> dict[int, str]:
        return await self._users.names(chat_id, list(user_ids))


class QuestTask:
    """Monday at 00:00:15: close last week, draw this week's quests. Posts nothing.

    A restart later in the week catches up the current week, so members still
    get their quests; closing the previous week late is harmless because its
    events no longer change.
    """

    name = TASK_NAME
    catch_up = CatchUp(mode=CatchUpMode.LATEST)

    def __init__(self, quests: QuestService, clock: ChatClock) -> None:
        self._quests = quests
        self._clock = clock

    def due_periods(
        self,
        clock: ChatClock,
        now: datetime,
        *,
        catch_up: bool,
    ) -> Sequence[date]:
        today = clock.today()
        if catch_up:
            return [_monday(today)]
        if today.weekday() != 0:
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
        now = self._clock.now()
        await self._quests.close_week(chat_id, period - WEEK, now=now)
        await self._quests.open_week(chat_id, period, now=now)

    async def render(self, chat_id: int, period: date) -> str:
        # Quiet on purpose: the Monday edition mentions the new quests.
        return ""


class QuestSection:
    """Monday evening: new quests are out, and how last week went."""

    name = "misiones"
    order = 40
    optional = True

    def __init__(self, service: QuestService) -> None:
        self._service = service

    async def build(self, context: EditionContext) -> str | None:
        if context.day.weekday() != 0:
            return None
        current = await self._service.week(context.chat_id, context.day)
        previous = await self._service.week(context.chat_id, context.day - WEEK)
        champions = _champions(previous)
        names = await self._service.names(context.chat_id, champions)
        return edition_quests_block(
            members=len({item.user_id for item in current}),
            completed_last_week=sum(1 for item in previous if item.completed),
            champions=[names[user_id] for user_id in champions if user_id in names],
        )


def _champions(assignments: Sequence[QuestAssignment]) -> list[int]:
    """Members who completed every quest they had."""
    by_user: dict[int, list[bool]] = {}
    for item in assignments:
        by_user.setdefault(item.user_id, []).append(item.completed)
    return sorted(user_id for user_id, done in by_user.items() if done and all(done))
