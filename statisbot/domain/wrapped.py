"""Statisbot Wrapped: a monthly or yearly recap, as pure functions.

Two sources with different lifetimes feed it:

- durable counts (messages, members, hours, media, the reply graph) come from
  the text-free activity ledger and its daily rollup, so they cover the whole
  period unless ``stats_retention_days`` pruned it;
- text-based metrics (words, longest thread, most-replied message) read stored
  messages, so they only cover what ``retention_days`` still keeps.

The recap says which window each part covers. Nothing here reads the clock,
the database or an LLM.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import StrEnum

from statisbot.domain.activity import MemberDayActivity
from statisbot.domain.models import Message, MessageKind

# Per-member daily cap for the ranking: one manic night cannot buy the podium.
DAILY_CAP = 100
TOP_MEMBERS = 3
TOP_HOURS = 3
TOP_WORDS = 5
# Each member of the pair must have replied to the other at least this often.
MIN_MUTUAL_REPLIES = 2
MIN_THREAD = 3
MIN_WORD_LENGTH = 3
MIN_WORD_COUNT = 2

MONTHS_ES = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)


class PeriodKind(StrEnum):
    MONTH = "mes"
    YEAR = "año"


@dataclass(frozen=True, slots=True)
class Period:
    kind: PeriodKind
    start: date
    end: date
    # True while the period is still running: the recap is "so far".
    in_progress: bool

    @property
    def label(self) -> str:
        if self.kind is PeriodKind.MONTH:
            return f"{MONTHS_ES[self.start.month - 1]} de {self.start.year}"
        return str(self.start.year)


def month_period(today: date, *, previous: bool = False) -> Period:
    first = today.replace(day=1)
    if previous:
        end = first - timedelta(days=1)
        return Period(PeriodKind.MONTH, end.replace(day=1), end, in_progress=False)
    return Period(PeriodKind.MONTH, first, today, in_progress=True)


def year_period(today: date, *, previous: bool = False) -> Period:
    if previous:
        year = today.year - 1
        return Period(PeriodKind.YEAR, date(year, 1, 1), date(year, 12, 31), in_progress=False)
    return Period(PeriodKind.YEAR, date(today.year, 1, 1), today, in_progress=True)


_MONTH_WORDS = frozenset({"mes", "month", "mensual"})
_YEAR_WORDS = frozenset({"año", "ano", "anio", "year", "anual"})
_PREVIOUS_WORDS = frozenset({"pasado", "anterior", "last", "previous"})


def parse_period(args: Sequence[str], today: date) -> Period | None:
    """``[]``, ``mes``, ``año``, optionally followed by ``pasado``."""
    words = [arg.casefold() for arg in args]
    if not words:
        return month_period(today)
    if len(words) > 2:
        return None
    previous = len(words) == 2
    if previous and words[1] not in _PREVIOUS_WORDS:
        return None
    if words[0] in _MONTH_WORDS:
        return month_period(today, previous=previous)
    if words[0] in _YEAR_WORDS:
        return year_period(today, previous=previous)
    return None


def retained_window(
    period: Period,
    today: date,
    retention_days: int | None,
) -> tuple[date, date] | None:
    """The part of ``period`` a store with this retention still holds.

    Retention deletes rows dated before ``today - retention_days``; ``None``
    keeps everything.
    """
    start = period.start
    if retention_days is not None:
        start = max(start, today - timedelta(days=retention_days))
    end = min(period.end, today)
    return None if start > end else (start, end)


# -- durable counts ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class MemberLine:
    user_id: int
    messages: int
    days: int
    replies_received: int


def rank_members(
    days: Iterable[MemberDayActivity],
    *,
    cap: int = DAILY_CAP,
) -> tuple[MemberLine, ...]:
    """Capped messages, then active days. Raw volume alone never decides."""
    messages: dict[int, int] = defaultdict(int)
    active: dict[int, int] = defaultdict(int)
    received: dict[int, int] = defaultdict(int)
    for row in days:
        received[row.user_id] += min(row.activity.replies_received, cap)
        if row.activity.messages > 0:
            messages[row.user_id] += min(row.activity.messages, cap)
            active[row.user_id] += 1
    ordered = sorted(messages, key=lambda uid: (-messages[uid], -active[uid], uid))
    return tuple(
        MemberLine(
            user_id=uid,
            messages=messages[uid],
            days=active[uid],
            replies_received=received[uid],
        )
        for uid in ordered
    )


def busiest_day(days: Iterable[MemberDayActivity]) -> tuple[date, int] | None:
    totals: dict[date, int] = defaultdict(int)
    for row in days:
        totals[row.local_date] += row.activity.messages
    candidates = [(day, count) for day, count in totals.items() if count > 0]
    if not candidates:
        return None
    return min(candidates, key=lambda item: (-item[1], item[0]))


def top_hours(hours: Iterable[int], limit: int = TOP_HOURS) -> tuple[tuple[int, int], ...]:
    counts = Counter(hours)
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    return tuple(ranked[:limit])


def media_breakdown(kinds: Iterable[MessageKind]) -> tuple[tuple[MessageKind, int], ...]:
    counts = Counter(kind for kind in kinds if kind.is_media)
    return tuple(sorted(counts.items(), key=lambda item: (-item[1], item[0].value)))


@dataclass(frozen=True, slots=True)
class Couple:
    """Two members who answer each other. ``first`` is the lower user id."""

    first: int
    second: int
    first_to_second: int
    second_to_first: int

    @property
    def mutual(self) -> int:
        return min(self.first_to_second, self.second_to_first)

    @property
    def total(self) -> int:
        return self.first_to_second + self.second_to_first


def find_couple(
    replies: Iterable[tuple[int, int]],
    *,
    min_each: int = MIN_MUTUAL_REPLIES,
) -> Couple | None:
    """ "Pareja del chat" from ``(replier, replied_to)`` pairs.

    Only replies count, never who happens to talk next to whom, and both
    directions must reach ``min_each``: a one-sided fan is not a couple. The
    weaker direction ranks first so a balanced pair beats a lopsided one.
    """
    directed: Counter[tuple[int, int]] = Counter(
        (replier, target) for replier, target in replies if replier != target
    )
    couples = []
    for (a, b), forward in directed.items():
        if a >= b:
            continue
        backward = directed.get((b, a), 0)
        if forward >= min_each and backward >= min_each:
            couples.append(Couple(a, b, forward, backward))
    if not couples:
        return None
    return min(couples, key=lambda c: (-c.mutual, -c.total, c.first, c.second))


# -- text-based metrics --------------------------------------------------------

_NOISE_RE = re.compile(r"https?://\S+|www\.\S+|[@/#]\w+")
_WORD_RE = re.compile(r"[^\W\d_]+")
_LAUGH_RE = re.compile(r"^(?:(?:j+[aeiou]+){2,}j*|(?:h+a+){2,}h*)$")
LAUGH = "jajaja"

_STOPWORDS_TEXT = """
    a al algo algun alguna algunas alguno algunos ahi ahí alli allí ante antes
    aqui aquí asi así aun aún aunque bien cada casi como cómo con contra cual
    cuál cuales cuando cuándo cuanto de del desde donde dónde dos el él ella
    ellas ellos en entre era eran eres es esa esas ese eso esos esta está
    estaba estado estamos estan están estar estas estás este esto estos estoy
    fue fueron ha había habia han has hasta hay haya he hemos hoy la las le les
    lo los luego mas más me mi mis mismo mucho muy nada ni no nos nosotros o
    os otra otro para pero poco por porque pues que qué quien quién se sea ser
    si sí sido sin sobre solo sólo son su sus tal también tambien te tenemos
    tener tengo ti tiene tienen todo todos tu tú tus un una uno unos unas usted
    va vamos van voy vos ya yo
    xd jeje jiji ok vale bueno sea tmb
    the and you that this for are with
"""
STOPWORDS = frozenset(_STOPWORDS_TEXT.split())


def words_of(text: str) -> set[str]:
    """Distinct countable words in one message, casefolded, laughs folded."""
    cleaned = _NOISE_RE.sub(" ", text)
    found: set[str] = set()
    for raw in _WORD_RE.findall(cleaned):
        word = raw.casefold()
        if _LAUGH_RE.match(word):
            found.add(LAUGH)
            continue
        if len(word) < MIN_WORD_LENGTH or word in STOPWORDS:
            continue
        found.add(word)
    return found


def top_words(texts: Iterable[str], limit: int = TOP_WORDS) -> tuple[tuple[str, int], ...]:
    """Most used words, counted once per message so a flood cannot win."""
    counts: Counter[str] = Counter()
    for text in texts:
        counts.update(words_of(text))
    ranked = sorted(
        ((word, count) for word, count in counts.items() if count >= MIN_WORD_COUNT),
        key=lambda item: (-item[1], item[0]),
    )
    return tuple(ranked[:limit])


@dataclass(frozen=True, slots=True)
class Thread:
    root: Message
    size: int
    participants: int
    last_ts: datetime


def longest_thread(
    messages: Sequence[Message],
    chat_id: int,
    *,
    minimum: int = MIN_THREAD,
) -> Thread | None:
    """The biggest reply tree: a root plus every reply that leads back to it.

    A reply whose target is not stored (pruned, deleted, another chat) starts
    its own tree, so the recap never depends on a message it cannot see.
    """
    usable = [m for m in messages if m.visible and m.kind.storable]
    by_id = {m.message_id: m for m in usable}

    def parent(message: Message) -> Message | None:
        if message.reply_to is None or message.reply_to_chat_id != chat_id:
            return None
        target = by_id.get(message.reply_to)
        return None if target is None or target is message else target

    roots: dict[int, int] = {}

    def root_of(message: Message) -> int:
        path: list[int] = []
        current = message
        while True:
            if current.message_id in roots:
                top = roots[current.message_id]
                break
            if current.message_id in path:  # a corrupted cycle: cut it here
                top = current.message_id
                break
            path.append(current.message_id)
            target = parent(current)
            if target is None:
                top = current.message_id
                break
            current = target
        for message_id in path:
            roots[message_id] = top
        return top

    sizes: dict[int, int] = defaultdict(int)
    people: dict[int, set[int]] = defaultdict(set)
    last: dict[int, datetime] = {}
    for message in usable:
        root = root_of(message)
        sizes[root] += 1
        people[root].add(message.user_id)
        if root not in last or message.ts_utc > last[root]:
            last[root] = message.ts_utc

    threads = [
        Thread(by_id[root], size, len(people[root]), last[root])
        for root, size in sizes.items()
        if size >= minimum
    ]
    if not threads:
        return None
    return min(threads, key=lambda t: (-t.size, -t.participants, t.root.ts_utc))


# -- the recap -----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Wrapped:
    period: Period
    # Where the durable counts come from; None when even the ledger was pruned.
    stats_window: tuple[date, date] | None
    # Where text-based metrics come from; None when every message was pruned.
    text_window: tuple[date, date] | None
    retention_days: int
    total_messages: int = 0
    active_members: int = 0
    active_days: int = 0
    media: tuple[tuple[MessageKind, int], ...] = ()
    members: tuple[MemberLine, ...] = ()
    busiest_day: tuple[date, int] | None = None
    hours: tuple[tuple[int, int], ...] = ()
    couple: Couple | None = None
    words: tuple[tuple[str, int], ...] = ()
    thread: Thread | None = None
    most_replied: Message | None = None
    most_replied_count: int = 0
    names: Mapping[int, str] = field(default_factory=dict)

    @property
    def media_total(self) -> int:
        return sum(count for _, count in self.media)

    @property
    def empty(self) -> bool:
        return self.total_messages == 0
