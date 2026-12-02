"""Modo silencio: when has a chat been quiet for long enough, as pure functions.

Only waking hours count. A group that goes to bed at midnight is not "dead"
at 08:00; one that has not said a word from 10:00 to 18:00 might be.

A quiet period is identified by the timestamp of the last message before it.
That timestamp is part of the claim key in ``job_runs``, so the nudge fires at
most once per period, survives a restart, and resets the moment anyone writes:
nothing new to store.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from statisbot.domain.time import iso_utc

JOB_PREFIX = "silence"


def is_waking(now: datetime, tz: ZoneInfo, wake_hour: int, sleep_hour: int) -> bool:
    return wake_hour <= now.astimezone(tz).hour < sleep_hour


def _waking_bounds(day: date, tz: ZoneInfo, wake: int, sleep: int) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(wake), tzinfo=tz)
    if sleep == 24:
        end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz)
    else:
        end = datetime.combine(day, time(sleep), tzinfo=tz)
    # Compare in UTC: aware arithmetic inside one zone is wall-clock
    # arithmetic, which is off by an hour across a DST change.
    return start.astimezone(UTC), end.astimezone(UTC)


def waking_seconds(
    start: datetime,
    end: datetime,
    tz: ZoneInfo,
    wake_hour: int,
    sleep_hour: int,
) -> float:
    """Seconds between two instants that fall inside the local waking window."""
    if end <= start:
        return 0.0
    total = 0.0
    day = start.astimezone(tz).date()
    last_day = end.astimezone(tz).date()
    while day <= last_day:
        lower, upper = _waking_bounds(day, tz, wake_hour, sleep_hour)
        overlap = (min(upper, end) - max(lower, start)).total_seconds()
        if overlap > 0:
            total += overlap
        day += timedelta(days=1)
    return total


def silence_due(
    last_message: datetime,
    now: datetime,
    tz: ZoneInfo,
    *,
    hours: float,
    wake_hour: int,
    sleep_hour: int,
) -> bool:
    """Waking now, and at least ``hours`` of waking time since the last message."""
    if not is_waking(now, tz, wake_hour, sleep_hour):
        return False
    return waking_seconds(last_message, now, tz, wake_hour, sleep_hour) >= hours * 3600


def period_key(chat_id: int, last_message: datetime) -> str:
    """The claim key of the quiet period that started after ``last_message``."""
    return f"{JOB_PREFIX}:{chat_id}:{iso_utc(last_message)}"
