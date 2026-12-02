"""Report builders shared by commands and scheduled deliveries.

The command handlers and the job runner used to fetch, summarise and render with
the same three lines. Keeping the sequence here means a scheduled report and
``/stats`` can never drift apart.
"""

from __future__ import annotations

from datetime import date, timedelta

from statisbot.domain.ports import MessageStore
from statisbot.domain.stats import summarize_day, summarize_range
from statisbot.rendering.reports import day_report, week_report


async def day_report_for(messages: MessageStore, chat_id: int, day: date) -> str:
    """Render the daily report for ``day`` in ``chat_id``."""
    return day_report(summarize_day(day, await messages.for_day(chat_id, day)))


async def week_report_for(messages: MessageStore, chat_id: int, start: date) -> str:
    """Render the Monday-Sunday report that starts on ``start``."""
    end = start + timedelta(days=6)
    return week_report(summarize_range(start, end, await messages.for_range(chat_id, start, end)))
