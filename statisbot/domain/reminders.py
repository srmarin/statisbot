"""One-off group reminders: parsing, limits and the delivery policy.

Pure: no database, no Telegram. ``/recordatorio`` hands the raw arguments and
the current instant to :func:`parse_reminder` and gets back a due instant and a
text, or a :class:`ReminderError` that names what was wrong.

Accepted forms, all in the chat's configured timezone:

* ``2h``, ``30m``, ``1d``, ``1h30m``, ``2d4h``: a delay from now;
* ``18:30``, ``hoy 18:30``: today at that time;
* ``mañana 10:00`` (or ``manana``): tomorrow at that time;
* ``24/12 10:00``: that day this year; ``24/12/2027 10:00`` for another year.

``dd/mm`` never rolls over to next year: a date that already passed this year
is rejected as past, and the error suggests writing the year. Guessing would
turn a typo into a reminder eleven months from now.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

# A reminder further out than this is a calendar entry, not a reminder.
MAX_HORIZON = timedelta(days=365)
# The due job ticks once a minute; anything shorter would be a lie.
MIN_DELAY = timedelta(minutes=1)
# One message, comfortably below Telegram's limit even after escaping, so a
# delivery is a single send and a retry can never duplicate a first chunk.
MAX_TEXT_LENGTH = 300
# Pending reminders allowed at once.
MAX_PER_MEMBER = 5
MAX_PER_CHAT = 20

# Delivery policy, see services/reminders.py.
MAX_ATTEMPTS = 3
CLAIM_TIMEOUT = timedelta(minutes=5)
LATE_LIMIT = timedelta(hours=12)
LATE_NOTICE = timedelta(minutes=5)

_RELATIVE_RE = re.compile(r"^(?:(\d{1,6})d)?(?:(\d{1,6})h)?(?:(\d{1,6})(?:m|min))?$")
_TIME_RE = re.compile(r"^([01]?\d|2[0-3])[:.]([0-5]\d)$")
_DATE_RE = re.compile(r"^(\d{1,2})/(\d{1,2})(?:/(\d{4}))?$")
_TODAY = {"hoy"}
_TOMORROW = {"mañana", "manana"}


class ReminderProblem(StrEnum):
    USAGE = "usage"  # no recognisable time
    NO_TEXT = "no_text"
    TOO_LONG = "too_long"
    PAST = "past"
    TOO_FAR = "too_far"
    MEMBER_CAP = "member_cap"
    CHAT_CAP = "chat_cap"
    OPTED_OUT = "opted_out"


class ReminderError(Exception):
    def __init__(self, problem: ReminderProblem) -> None:
        super().__init__(problem.value)
        self.problem = problem


@dataclass(frozen=True, slots=True)
class ReminderRequest:
    due_at: datetime  # aware, UTC
    text: str


@dataclass(frozen=True, slots=True)
class Reminder:
    id: int
    chat_id: int
    user_id: int
    text: str
    due_at: datetime
    attempts: int = 0


def parse_reminder(raw: str, now: datetime, tz: ZoneInfo) -> ReminderRequest:
    """Turn ``/recordatorio`` arguments into a due instant and a text.

    ``now`` must be aware. Raises :class:`ReminderError` for anything that is
    not a reminder in the future and within :data:`MAX_HORIZON`.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")

    tokens = raw.split()
    if not tokens:
        raise ReminderError(ReminderProblem.USAGE)

    due, consumed = _parse_when(tokens, now, tz)
    text = " ".join(tokens[consumed:]).strip()

    if not text:
        raise ReminderError(ReminderProblem.NO_TEXT)
    if len(text) > MAX_TEXT_LENGTH:
        raise ReminderError(ReminderProblem.TOO_LONG)
    if due - now < MIN_DELAY:
        raise ReminderError(ReminderProblem.PAST)
    if due - now > MAX_HORIZON:
        raise ReminderError(ReminderProblem.TOO_FAR)
    return ReminderRequest(due_at=due.astimezone(UTC), text=text)


def _parse_when(tokens: list[str], now: datetime, tz: ZoneInfo) -> tuple[datetime, int]:
    first = tokens[0].lower()

    if match := _RELATIVE_RE.fullmatch(first):
        days, hours, minutes = (int(group) if group else 0 for group in match.groups())
        delay = timedelta(days=days, hours=hours, minutes=minutes)
        if not delay:
            raise ReminderError(ReminderProblem.USAGE)
        return now + delay, 1

    today = now.astimezone(tz).date()
    if (clock := _parse_time(first)) is not None:
        return _local(today, clock, tz), 1

    if first in _TODAY or first in _TOMORROW:
        day = today if first in _TODAY else today + timedelta(days=1)
        return _local(day, _require_time(tokens), tz), 2

    if match := _DATE_RE.fullmatch(first):
        day_of_month, month = int(match[1]), int(match[2])
        year = int(match[3]) if match[3] else today.year
        try:
            day = date(year, month, day_of_month)
        except ValueError as exc:
            raise ReminderError(ReminderProblem.USAGE) from exc
        return _local(day, _require_time(tokens), tz), 2

    raise ReminderError(ReminderProblem.USAGE)


def _parse_time(token: str) -> time | None:
    match = _TIME_RE.fullmatch(token)
    if match is None:
        return None
    return time(int(match[1]), int(match[2]))


def _require_time(tokens: list[str]) -> time:
    clock = _parse_time(tokens[1]) if len(tokens) > 1 else None
    if clock is None:
        raise ReminderError(ReminderProblem.USAGE)
    return clock


def _local(day: date, clock: time, tz: ZoneInfo) -> datetime:
    # zoneinfo resolves a wall time that does not exist (the spring-forward
    # gap) to a real instant, so a DST day needs no special case here.
    return datetime.combine(day, clock, tzinfo=tz)
