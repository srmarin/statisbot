"""Report builders shared by commands and scheduled deliveries.

The command handlers and the job runner used to fetch, summarise and render with
the same three lines. Keeping the sequence here means a scheduled report and
``/stats`` can never drift apart.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import date, datetime, timedelta

from statisbot.domain.ports import MessageStore
from statisbot.domain.stats import summarize_day, summarize_range
from statisbot.domain.time import ChatClock
from statisbot.rendering.reports import day_report, week_report
from statisbot.services.scheduler import CatchUp, CatchUpMode


async def day_report_for(messages: MessageStore, chat_id: int, day: date) -> str:
    """Render the daily report for ``day`` in ``chat_id``."""
    return day_report(summarize_day(day, await messages.for_day(chat_id, day)))


async def week_report_for(messages: MessageStore, chat_id: int, start: date) -> str:
    """Render the Monday-Sunday report that starts on ``start``."""
    end = start + timedelta(days=6)
    return week_report(summarize_range(start, end, await messages.for_range(chat_id, start, end)))


class DailyReportTask:
    """The completed local day, delivered at 00:00:05."""

    name = "daily"
    catch_up = CatchUp(mode=CatchUpMode.LATEST)

    def __init__(self, messages: MessageStore) -> None:
        self._messages = messages

    def due_periods(
        self,
        clock: ChatClock,
        now: datetime,
        *,
        catch_up: bool,
    ) -> Sequence[date]:
        # At 00:00:05 the previous day is complete, including 23:59.
        return [clock.today() - timedelta(days=1)]

    def period_end(self, period: date) -> date:
        return period

    async def compute(
        self,
        chat_id: int,
        period: date,
        rng: random.Random,
    ) -> None:
        return None

    async def render(self, chat_id: int, period: date) -> str:
        return await day_report_for(self._messages, chat_id, period)


class WeeklyReportTask:
    """The completed Monday-Sunday week, delivered on Monday at 00:00:05."""

    name = "weekly"
    catch_up = CatchUp(mode=CatchUpMode.WINDOW, max_age=timedelta(days=2))

    def __init__(self, messages: MessageStore) -> None:
        self._messages = messages

    def due_periods(
        self,
        clock: ChatClock,
        now: datetime,
        *,
        catch_up: bool,
    ) -> Sequence[date]:
        today = clock.today()
        if catch_up:
            # Monday or Tuesday only. On Tuesday the completed week is the one
            # that ended two days ago, not the current week's Monday.
            if today.weekday() > 1:
                return []
        elif today.weekday() != 0:
            return []
        last_sunday = today - timedelta(days=today.weekday() + 1)
        return [clock.week_start(last_sunday)]

    def period_end(self, period: date) -> date:
        return period + timedelta(days=6)

    async def compute(
        self,
        chat_id: int,
        period: date,
        rng: random.Random,
    ) -> None:
        return None

    async def render(self, chat_id: int, period: date) -> str:
        return await week_report_for(self._messages, chat_id, period)
