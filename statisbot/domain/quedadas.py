"""/quedada: parsing a plan and the rules around it. Pure, no I/O.

A plan is one date and time in the chat's timezone plus a free-text place:
``/quedada sábado 21:00 en el bar de Pepe``. The date may be ``hoy``,
``mañana``, ``pasado mañana``, a Spanish weekday (the next one; today's if the
time has not passed yet) or ``dd/mm[/aaaa]``. With no date the plan is today.
A past instant is rejected, and so is one beyond :data:`MAX_HORIZON`.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo

# How long before the start the reminder goes out. A plan created closer to its
# start than this gets no reminder: everyone has just seen it.
REMINDER_LEAD = timedelta(hours=2)
# One plan at a time, not a calendar. Shorter than the 90-day ledger floor, so
# retention never prunes the RSVP of a plan that is still open.
MAX_HORIZON = timedelta(days=60)
MAX_PLACE_LENGTH = 200

CLOSE_WORDS = frozenset({"cerrar", "cierra", "close"})
CANCEL_WORDS = frozenset({"cancelar", "cancela", "cancel"})

_WEEKDAYS = {
    "lunes": 0,
    "martes": 1,
    "miercoles": 2,
    "jueves": 3,
    "viernes": 4,
    "sabado": 5,
    "domingo": 6,
}
_FILLERS = frozenset({"el", "este", "esta", "a", "las", "la", "sobre"})
_TIME_RE = re.compile(r"^(?P<hour>\d{1,2})(?:[:.h](?P<minute>\d{2}))?h?$")
_DATE_RE = re.compile(r"^(?P<day>\d{1,2})/(?P<month>\d{1,2})(?:/(?P<year>\d{2}|\d{4}))?$")


class Answer(StrEnum):
    YES = "yes"
    MAYBE = "maybe"
    NO = "no"


class Status(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"


class ParseError(StrEnum):
    EMPTY = "empty"
    NO_TIME = "no_time"
    BAD_DATE = "bad_date"
    PAST = "past"
    TOO_FAR = "too_far"


class QuedadaParseError(ValueError):
    def __init__(self, reason: ParseError) -> None:
        super().__init__(reason.value)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class ParsedQuedada:
    starts_at: datetime  # aware, UTC
    place: str

    def remind_at(self, now: datetime) -> datetime | None:
        """When to remind, or None if the plan is already within the lead."""
        at = self.starts_at - REMINDER_LEAD
        return at if at > now else None


@dataclass(frozen=True, slots=True)
class Quedada:
    id: int
    chat_id: int
    creator_user_id: int | None
    place: str
    starts_at: datetime
    remind_at: datetime | None
    reminded: bool
    message_id: int | None
    status: Status
    counts: Mapping[Answer, int] | None = None  # set once closed

    @property
    def is_open(self) -> bool:
        return self.status is Status.OPEN


@dataclass(frozen=True, slots=True)
class Rsvp:
    user_id: int
    answer: Answer


@dataclass(frozen=True, slots=True)
class Headcount:
    """Who answered what, in answer order (earliest first)."""

    going: tuple[int, ...] = ()
    maybe: tuple[int, ...] = ()
    declined: tuple[int, ...] = ()

    @classmethod
    def from_rsvps(cls, rsvps: Sequence[Rsvp]) -> Headcount:
        def pick(answer: Answer) -> tuple[int, ...]:
            return tuple(rsvp.user_id for rsvp in rsvps if rsvp.answer is answer)

        return cls(pick(Answer.YES), pick(Answer.MAYBE), pick(Answer.NO))

    def counts(self) -> dict[Answer, int]:
        return {
            Answer.YES: len(self.going),
            Answer.MAYBE: len(self.maybe),
            Answer.NO: len(self.declined),
        }

    def user_ids(self) -> tuple[int, ...]:
        return (*self.going, *self.maybe, *self.declined)


def can_manage(quedada: Quedada, user_id: int, *, is_admin: bool) -> bool:
    """The creator or a bot admin may close or cancel a plan."""
    return is_admin or (quedada.creator_user_id is not None and quedada.creator_user_id == user_id)


def _fold(word: str) -> str:
    """Lowercase without accents, so ``Sábado`` and ``sabado`` match."""
    decomposed = unicodedata.normalize("NFKD", word.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _parse_time(token: str, *, allow_bare: bool) -> time | None:
    match = _TIME_RE.fullmatch(token)
    if match is None:
        return None
    hour = int(match["hour"])
    minute = int(match["minute"] or 0)
    # A bare number is only an hour after "a las" or with an "h": "21h".
    if match["minute"] is None and not token.endswith("h") and not allow_bare:
        return None
    if hour > 23 or minute > 59:
        return None
    return time(hour, minute)


def _parse_numeric_date(token: str, today: date) -> date | None:
    match = _DATE_RE.fullmatch(token)
    if match is None:
        return None
    day, month = int(match["day"]), int(match["month"])
    raw_year = match["year"]
    try:
        if raw_year is None:
            candidate = date(today.year, month, day)
            # "05/01" typed in December means next January.
            return candidate if candidate >= today else date(today.year + 1, month, day)
        year = int(raw_year)
        return date(year + 2000 if year < 100 else year, month, day)
    except ValueError:
        raise QuedadaParseError(ParseError.BAD_DATE) from None


@dataclass(slots=True)
class _Pieces:
    day: date | None = None
    weekday: int | None = None
    at: time | None = None


def _take_when(words: list[str], today: date) -> tuple[_Pieces, list[str]]:
    """Consume date and time words from the front, in either order."""
    pieces = _Pieces()
    index = 0
    while index < len(words):
        folded = _fold(words[index])
        if folded in _FILLERS:
            index += 1
            continue
        if pieces.day is None and pieces.weekday is None:
            if folded == "hoy":
                pieces.day = today
                index += 1
                continue
            if folded == "manana":
                pieces.day = today + timedelta(days=1)
                index += 1
                continue
            if (
                folded == "pasado"
                and index + 1 < len(words)
                and _fold(words[index + 1]) == "manana"
            ):
                pieces.day = today + timedelta(days=2)
                index += 2
                continue
            if folded in _WEEKDAYS:
                pieces.weekday = _WEEKDAYS[folded]
                index += 1
                continue
            numeric = _parse_numeric_date(folded, today)
            if numeric is not None:
                pieces.day = numeric
                index += 1
                continue
        if pieces.at is None:
            after_las = index > 0 and _fold(words[index - 1]) == "las"
            parsed = _parse_time(folded, allow_bare=after_las)
            if parsed is not None:
                pieces.at = parsed
                index += 1
                continue
        break
    # Fillers belong to the place when nothing after them was a date or time:
    # "en el bar" must keep its "el".
    rest = words[index:]
    while index > 0 and _fold(words[index - 1]) in _FILLERS:
        index -= 1
        rest = words[index:]
    return pieces, rest


def _clean_place(words: Sequence[str]) -> str:
    place = " ".join(" ".join(words).split())
    if _fold(place).startswith("en "):
        place = place[3:].lstrip()
    return place[:MAX_PLACE_LENGTH]


def parse_quedada(args: Sequence[str], now: datetime, tz: ZoneInfo) -> ParsedQuedada:
    """Parse ``/quedada`` arguments into a future instant and a place.

    ``now`` is an aware instant. Raises :class:`QuedadaParseError`.
    """
    words = [word for arg in args for word in arg.split()]
    if not words:
        raise QuedadaParseError(ParseError.EMPTY)

    local_now = now.astimezone(tz)
    today = local_now.date()
    pieces, rest = _take_when(words, today)
    if pieces.at is None:
        raise QuedadaParseError(ParseError.NO_TIME)

    if pieces.weekday is not None:
        day = today + timedelta(days=(pieces.weekday - today.weekday()) % 7)
        if datetime.combine(day, pieces.at, tzinfo=tz) <= local_now:
            day += timedelta(days=7)
    else:
        day = pieces.day or today

    starts_at = datetime.combine(day, pieces.at, tzinfo=tz).astimezone(UTC)
    if starts_at <= now:
        raise QuedadaParseError(ParseError.PAST)
    if starts_at - now > MAX_HORIZON:
        raise QuedadaParseError(ParseError.TOO_FAR)
    return ParsedQuedada(starts_at=starts_at, place=_clean_place(rest))


def parse_callback(data: str) -> tuple[int, Answer] | None:
    """``qd:<id>:<answer>`` -> (id, answer), or None for anything else."""
    prefix, _, rest = data.partition(":")
    raw_id, _, raw_answer = rest.partition(":")
    if prefix != "qd" or not raw_id.isdigit():
        return None
    try:
        return int(raw_id), Answer(raw_answer)
    except ValueError:
        return None


def countdown(starts_at: datetime, now: datetime) -> str:
    """Spanish, coarse: days, then hours, then minutes."""
    left = starts_at - now
    if left <= timedelta(0):
        return "ya ha empezado"
    minutes = int(left.total_seconds() // 60)
    if minutes < 60:
        minutes = max(1, minutes)
        return f"faltan {minutes} min"
    hours = minutes // 60
    if hours < 48:
        rest = minutes % 60
        return f"faltan {hours} h" + (f" {rest} min" if rest and hours < 3 else "")
    days = left.days
    return f"faltan {days} días"
