"""Report builders shared by commands and scheduled deliveries.

The command handlers and the job runner used to fetch, summarise and render with
the same three lines. Keeping the sequence here means a scheduled report and
``/stats`` can never drift apart.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Protocol

from statisbot.domain.ports import MessageStore
from statisbot.domain.stats import summarize_day, summarize_range
from statisbot.domain.time import ChatClock
from statisbot.rendering.reports import day_report, week_report
from statisbot.rendering.roasts import roast_section
from statisbot.rendering.titles import titles_section
from statisbot.services.roasts import RoastService
from statisbot.services.scheduler import CatchUp, CatchUpMode
from statisbot.services.titles import TitleService

logger = logging.getLogger(__name__)


async def day_report_for(messages: MessageStore, chat_id: int, day: date) -> str:
    """Render the daily report for ``day`` in ``chat_id``."""
    return day_report(summarize_day(day, await messages.for_day(chat_id, day)))


async def week_report_for(
    messages: MessageStore,
    chat_id: int,
    start: date,
    *,
    sections: Sequence[str] = (),
) -> str:
    """Render the Monday-Sunday report that starts on ``start``."""
    end = start + timedelta(days=6)
    return week_report(
        summarize_range(start, end, await messages.for_range(chat_id, start, end)),
        sections=sections,
    )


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


class WeeklySection(Protocol):
    """An extra block of the weekly report, derived for one completed week.

    ``build`` returns ``None`` when there is nothing to say. It must only read
    data up to the week's Sunday, so a Tuesday catch-up renders the same block.
    """

    name: str

    async def build(self, chat_id: int, week_start: date) -> str | None: ...


class WeeklyReportTask:
    """The completed Monday-Sunday week, delivered on Monday at 00:00:05."""

    name = "weekly"
    catch_up = CatchUp(mode=CatchUpMode.WINDOW, max_age=timedelta(days=2))

    def __init__(
        self,
        messages: MessageStore,
        titles: TitleService | None = None,
        roasts: RoastService | None = None,
        *,
        sections: Sequence[WeeklySection] = (),
    ) -> None:
        self._messages = messages
        self._titles = titles
        self._roasts = roasts
        self._sections = tuple(sections)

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
        if self._titles is not None:
            try:
                await self._titles.award_week(chat_id, period)
            except Exception:
                # The titles are a garnish: a broken award must not hold back the
                # weekly report. /apodos awards the week later if it is missing.
                logger.exception("weekly titles failed for chat %s week %s", chat_id, period)
        if self._roasts is not None:
            try:
                await self._roasts.roast_week(chat_id, period, rng)
            except Exception:
                # Same for the roast: the report goes out without it.
                logger.exception("weekly roast failed for chat %s week %s", chat_id, period)

    async def render(self, chat_id: int, period: date) -> str:
        sections: list[str] = []
        if self._titles is not None:
            try:
                block = titles_section(await self._titles.for_week(chat_id, period))
            except Exception:
                logger.exception("could not read weekly titles for chat %s", chat_id)
                block = None
            if block:
                sections.append(block)
        if self._roasts is not None:
            try:
                roast = roast_section(await self._roasts.for_week(chat_id, period))
            except Exception:
                logger.exception("could not read the weekly roast for chat %s", chat_id)
                roast = None
            if roast:
                sections.append(roast)
        for section in self._sections:
            try:
                extra = await section.build(chat_id, period)
            except Exception:
                # Like the titles: a broken garnish never holds back the report.
                logger.exception("weekly section %s failed for chat %s", section.name, chat_id)
                continue
            if extra:
                sections.append(extra)
        return await week_report_for(self._messages, chat_id, period, sections=sections)
