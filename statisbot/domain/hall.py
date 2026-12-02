"""Hall of fame: a few durable group records, in one pure module.

Nothing is stored. Every record is recomputed from the data it describes, so
it follows /forget, /progreso off, retention and a timezone change with
nothing extra to delete, and a record cannot outlive its source:

* the activity records (replies in a day, latest hour, stickers in a day,
  longest monologue) come from the text-free activity ledger and its rollup,
  so they survive message-text retention;
* the longest message is the only text-length record. It is bounded by
  message retention and only ever exposes a length, never the text.

No record is a raw message count. Day counters are capped, the monologue is a
run nobody interrupted, and the latest hour is a single message's clock time.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum

from statisbot.domain.activity import LATE_NIGHT_HOURS, MemberDayActivity
from statisbot.domain.models import MessageKind
from statisbot.domain.monologues import DEFAULT_RULES, MonologueRules, monologue_runs

HALL_RULES_VERSION = 1

MINUTES_PER_DAY = 24 * 60


class HallMetric(StrEnum):
    LONGEST_MESSAGE = "longest_message"
    MOST_REPLIES = "most_replies"
    LATEST_HOUR = "latest_hour"
    MOST_STICKERS = "most_stickers"
    LONGEST_MONOLOGUE = "longest_monologue"


HALL_ORDER: tuple[HallMetric, ...] = (
    HallMetric.LONGEST_MESSAGE,
    HallMetric.MOST_REPLIES,
    HallMetric.LATEST_HOUR,
    HallMetric.MOST_STICKERS,
    HallMetric.LONGEST_MONOLOGUE,
)

# Records read from message text, so they only see what retention keeps.
TEXT_METRICS = frozenset({HallMetric.LONGEST_MESSAGE})


@dataclass(frozen=True, slots=True)
class HallRules:
    version: int = HALL_RULES_VERSION
    # Per-day cap on day counters: a sticker flood cannot buy a record.
    daily_cap: int = 100
    # The "night" ends here: 05:59 is the latest hour, 06:00 the earliest.
    night_end_hour: int = max(LATE_NIGHT_HOURS) + 1
    monologue: MonologueRules = field(default=DEFAULT_RULES)

    def __post_init__(self) -> None:
        if self.daily_cap < 1:
            raise ValueError("daily_cap must be at least 1")
        if not 0 <= self.night_end_hour <= 23:
            raise ValueError("night_end_hour must be an hour of the day")


DEFAULT_HALL_RULES = HallRules()


@dataclass(frozen=True, slots=True)
class HallRecord:
    """Who holds a record, with what value, since when.

    ``value`` is characters, replies, stickers or messages in a row, except for
    :attr:`HallMetric.LATEST_HOUR`, where it is the local minute of the day.
    """

    metric: HallMetric
    user_id: int
    value: int
    local_date: date
    message_id: int | None = None

    @property
    def durable(self) -> bool:
        """Whether the record survives message-text retention."""
        return self.metric not in TEXT_METRICS


@dataclass(frozen=True, slots=True)
class LocalEvent:
    """A ledger event localised in the chat's timezone. Never any text."""

    user_id: int
    message_id: int
    ts_utc: datetime
    local_date: date
    minute_of_day: int
    kind: MessageKind = MessageKind.TEXT


@dataclass(frozen=True, slots=True)
class HallOfFame:
    records: tuple[HallRecord, ...]
    # Resolved at read time; a forgotten member is simply missing.
    names: dict[int, str]


Eligible = Callable[[int], bool]


def night_rank(minute_of_day: int, rules: HallRules = DEFAULT_HALL_RULES) -> int:
    """How late a clock time is, counting the night as running until dawn."""
    return (minute_of_day - rules.night_end_hour * 60) % MINUTES_PER_DAY


def most_replies(
    days: Iterable[MemberDayActivity],
    eligible: Eligible,
    rules: HallRules = DEFAULT_HALL_RULES,
) -> HallRecord | None:
    """Most replies *received* in one local day, capped.

    Received, not sent: other people have to answer, so talking more does not
    raise it. Ties go to whoever set it first.
    """
    best: tuple[int, date, int] | None = None
    for row in days:
        value = min(row.activity.replies_received, rules.daily_cap)
        if value <= 0 or not eligible(row.user_id):
            continue
        key = (value, row.local_date, row.user_id)
        if best is None or _better(key, best):
            best = key
    if best is None:
        return None
    value, day, user_id = best
    return HallRecord(HallMetric.MOST_REPLIES, user_id, value, day)


def most_stickers(
    events: Iterable[LocalEvent],
    eligible: Eligible,
    rules: HallRules = DEFAULT_HALL_RULES,
) -> HallRecord | None:
    """Most stickers sent in one local day, capped."""
    counts: dict[tuple[int, date], int] = {}
    for event in events:
        if event.kind is MessageKind.STICKER and eligible(event.user_id):
            day_key = (event.user_id, event.local_date)
            counts[day_key] = counts.get(day_key, 0) + 1
    best: tuple[int, date, int] | None = None
    for (user_id, day), count in counts.items():
        key = (min(count, rules.daily_cap), day, user_id)
        if best is None or _better(key, best):
            best = key
    if best is None:
        return None
    value, day, user_id = best
    return HallRecord(HallMetric.MOST_STICKERS, user_id, value, day)


def latest_hour(
    events: Iterable[LocalEvent],
    eligible: Eligible,
    rules: HallRules = DEFAULT_HALL_RULES,
) -> HallRecord | None:
    """The latest clock time anyone wrote at, the night running until dawn.

    ``events`` must be chronological: on a tie the first one keeps the record.
    """
    best: LocalEvent | None = None
    for event in events:
        if not eligible(event.user_id):
            continue
        if best is None or night_rank(event.minute_of_day, rules) > night_rank(
            best.minute_of_day, rules
        ):
            best = event
    if best is None:
        return None
    return HallRecord(
        HallMetric.LATEST_HOUR,
        best.user_id,
        best.minute_of_day,
        best.local_date,
        best.message_id,
    )


def longest_monologue(
    events: Sequence[LocalEvent],
    eligible: Eligible,
    rules: HallRules = DEFAULT_HALL_RULES,
) -> HallRecord | None:
    """The longest monologue, with the detector's own definition.

    Every member's messages split runs, but only ``eligible`` members (the
    service passes those with /bromas on) can hold the record. Runs shorter
    than the detector's threshold are not monologues.
    """
    best: tuple[int, date, int, int] | None = None
    for run in monologue_runs(((e.user_id, e.ts_utc) for e in events), rules.monologue):
        if run.count < rules.monologue.threshold or not eligible(run.user_id):
            continue
        first = events[run.first]
        key = (run.count, first.local_date, run.user_id, first.message_id)
        # Strictly longer only: the first run to reach a length keeps it.
        if best is None or key[0] > best[0]:
            best = key
    if best is None:
        return None
    count, day, user_id, message_id = best
    return HallRecord(HallMetric.LONGEST_MONOLOGUE, user_id, count, day, message_id)


def _better(candidate: tuple[int, date, int], current: tuple[int, date, int]) -> bool:
    """Higher value wins; on a tie, the earlier day, then the lower user id."""
    return (-candidate[0], candidate[1], candidate[2]) < (-current[0], current[1], current[2])


def ordered(records: Iterable[HallRecord | None]) -> tuple[HallRecord, ...]:
    found = [record for record in records if record is not None]
    return tuple(sorted(found, key=lambda record: HALL_ORDER.index(record.metric)))
