"""Weekly titles ("apodos semanales"), in one pure module.

Each completed Monday-Sunday week hands out a handful of rotating titles from
the group's own activity. Nothing here reads the clock or the database: the
service passes per-member weekly totals in, and gets awards back.

The rules are versioned like :mod:`statisbot.domain.scoring`. An award stores
the ``rules_version`` it was computed with, so raising a threshold tomorrow
does not change what last week's award meant.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from statisbot.domain.activity import MemberDayActivity

TITLE_RULES_VERSION = 1

# The last hour of the local day. The rollup has no per-hour counter, so this
# window is counted from the activity ledger at award time.
LAST_HOUR = frozenset({23})


class Title(StrEnum):
    BUHO = "buho"
    NOTARIO = "notario"
    RELOJERO = "relojero"
    PEGAMENTO = "pegamento"
    FANTASMA = "fantasma"


# Fixed priority: a member who wins an earlier title is not considered for the
# later ones, which is what keeps titles to one per person per week.
TITLE_PRIORITY: tuple[Title, ...] = (
    Title.BUHO,
    Title.NOTARIO,
    Title.RELOJERO,
    Title.PEGAMENTO,
    Title.FANTASMA,
)


@dataclass(frozen=True, slots=True)
class TitleRules:
    version: int
    # Per-day cap on every counter: one manic night cannot buy a title.
    daily_cap: int
    min_late_night: int
    min_messages: int
    min_last_hour: int
    min_replies_received: int
    # El Fantasma: who counts as recently active, and how far below their usual
    # weekly pace a member must fall to qualify.
    ghost_lookback_days: int
    ghost_min_recent: int
    ghost_pace_divisor: int

    def __post_init__(self) -> None:
        if self.daily_cap < 1:
            raise ValueError("daily_cap must be at least 1")
        if self.ghost_lookback_days < 7 or self.ghost_lookback_days % 7:
            raise ValueError("ghost_lookback_days must be a positive multiple of 7")
        if self.ghost_pace_divisor < 1:
            raise ValueError("ghost_pace_divisor must be at least 1")
        minimums = (
            self.min_late_night,
            self.min_messages,
            self.min_last_hour,
            self.min_replies_received,
            self.ghost_min_recent,
        )
        if any(minimum < 1 for minimum in minimums):
            raise ValueError("title minimums must be at least 1")

    @property
    def ghost_lookback_weeks(self) -> int:
        return self.ghost_lookback_days // 7


TITLE_RULES: dict[int, TitleRules] = {
    1: TitleRules(
        version=1,
        daily_cap=50,
        min_late_night=3,
        min_messages=20,
        min_last_hour=3,
        min_replies_received=3,
        ghost_lookback_days=28,
        ghost_min_recent=20,
        ghost_pace_divisor=2,
    )
}


def title_rules_for(version: int) -> TitleRules:
    """Rules an award was computed with. Unknown versions are an error."""
    try:
        return TITLE_RULES[version]
    except KeyError as exc:
        raise ValueError(f"unknown title rules version: {version}") from exc


@dataclass(frozen=True, slots=True)
class MemberWeek:
    """One member's capped counters for the week being awarded."""

    user_id: int
    messages: int = 0
    late_night: int = 0
    last_hour: int = 0
    replies_received: int = 0


@dataclass(frozen=True, slots=True)
class GhostCandidate:
    """A member who opted in to jokes, with their capped lookback activity."""

    user_id: int
    recent_messages: int


@dataclass(frozen=True, slots=True)
class TitleAward:
    title: Title
    user_id: int
    value: int


@dataclass(frozen=True, slots=True)
class StoredTitle:
    """A persisted award, with the member's name resolved at read time."""

    week_start: date
    title: Title
    user_id: int
    value: int
    rules_version: int
    # Empty for an unknown or forgotten member.
    name: str


_METRICS: dict[Title, tuple[Callable[[MemberWeek], int], Callable[[TitleRules], int]]] = {
    Title.BUHO: (lambda member: member.late_night, lambda rules: rules.min_late_night),
    Title.NOTARIO: (lambda member: member.messages, lambda rules: rules.min_messages),
    Title.RELOJERO: (lambda member: member.last_hour, lambda rules: rules.min_last_hour),
    Title.PEGAMENTO: (
        lambda member: member.replies_received,
        lambda rules: rules.min_replies_received,
    ),
}


def award_titles(
    rules: TitleRules,
    members: Sequence[MemberWeek],
    ghosts: Sequence[GhostCandidate] = (),
) -> tuple[TitleAward, ...]:
    """Award the week's titles, at most one per member.

    Ties break on the week's message count, then on the lower user id. Both are
    stable inputs, so recomputing the same week always gives the same answer.
    """
    taken: set[int] = set()
    awards: list[TitleAward] = []
    for title in TITLE_PRIORITY:
        if title is Title.FANTASMA:
            award = _ghost(rules, members, ghosts, taken)
        else:
            award = _top(rules, title, members, taken)
        if award is not None:
            awards.append(award)
            taken.add(award.user_id)
    return tuple(awards)


def _top(
    rules: TitleRules,
    title: Title,
    members: Sequence[MemberWeek],
    taken: set[int],
) -> TitleAward | None:
    metric, minimum = _METRICS[title]
    threshold = minimum(rules)
    candidates = [
        member for member in members if member.user_id not in taken and metric(member) >= threshold
    ]
    if not candidates:
        return None
    best = min(
        candidates,
        key=lambda member: (-metric(member), -member.messages, member.user_id),
    )
    return TitleAward(title=title, user_id=best.user_id, value=metric(best))


def _ghost(
    rules: TitleRules,
    members: Sequence[MemberWeek],
    ghosts: Sequence[GhostCandidate],
    taken: set[int],
) -> TitleAward | None:
    """Least active member among those who were recently active.

    ``ghosts`` must already be limited to members who opted in to jokes: this
    function never sees anybody else, so it cannot name them.
    """
    week = {member.user_id: member.messages for member in members}
    weeks = rules.ghost_lookback_weeks
    candidates = [
        ghost
        for ghost in ghosts
        if ghost.user_id not in taken
        and ghost.recent_messages >= rules.ghost_min_recent
        # At most 1/divisor of their usual weekly pace: a quiet week, not just
        # the smallest count in an active group.
        and week.get(ghost.user_id, 0) * weeks * rules.ghost_pace_divisor <= ghost.recent_messages
    ]
    if not candidates:
        return None
    best = min(
        candidates,
        key=lambda ghost: (week.get(ghost.user_id, 0), -ghost.recent_messages, ghost.user_id),
    )
    return TitleAward(title=Title.FANTASMA, user_id=best.user_id, value=week.get(best.user_id, 0))


def capped_week(
    rules: TitleRules,
    days: Iterable[MemberDayActivity],
    last_hour: Mapping[tuple[int, date], int],
) -> tuple[MemberWeek, ...]:
    """Sum daily rollup rows into weekly counters, capping each day.

    ``last_hour`` maps ``(user_id, local_date)`` to the count of messages in
    :data:`LAST_HOUR`, read from the ledger because the rollup lacks it.
    """
    cap = rules.daily_cap
    totals: dict[int, list[int]] = {}
    for row in days:
        counters = totals.setdefault(row.user_id, [0, 0, 0, 0])
        counters[0] += min(row.activity.messages, cap)
        counters[1] += min(row.activity.late_night, cap)
        counters[3] += min(row.activity.replies_received, cap)
    for (user_id, _day), count in last_hour.items():
        counters = totals.setdefault(user_id, [0, 0, 0, 0])
        counters[2] += min(count, cap)
    return tuple(
        MemberWeek(
            user_id=user_id,
            messages=values[0],
            late_night=values[1],
            last_hour=values[2],
            replies_received=values[3],
        )
        for user_id, values in sorted(totals.items())
    )


def capped_messages(
    rules: TitleRules,
    days: Iterable[MemberDayActivity],
) -> dict[int, int]:
    """Capped message totals per member, for the Fantasma lookback."""
    totals: dict[int, int] = {}
    for row in days:
        totals[row.user_id] = totals.get(row.user_id, 0) + min(
            row.activity.messages, rules.daily_cap
        )
    return totals
