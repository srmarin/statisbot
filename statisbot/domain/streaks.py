"""Consecutive-day streaks, computed from local active days.

Pure: no SQL, no clock. A streak is a run of local dates on which a member
sent at least one message. Dates come from the rollup, which is rebuilt from
``ts_utc`` with the configured zone, so a DST day (23 or 25 hours) is still
one date and a timezone change recomputes the dates instead of shifting them.

A streak stays alive until local midnight: on ``today`` a member whose last
active day was yesterday still has the streak; it is only "at risk". It is
broken once a whole local day has passed without a message.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

# Shorter runs are not worth a nudge or a line in the edition.
MIN_STREAK = 3
# The evening block names at most this many members, longest streaks first.
NUDGE_CAP = 3

ONE_DAY = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Streak:
    user_id: int
    current: int
    best: int
    last_active: date | None
    active_today: bool
    # Length of the run that ended the day before yesterday, i.e. the streak
    # that broke at yesterday's midnight. Zero for any other day, so a broken
    # streak is reported exactly once.
    broken: int = 0

    @property
    def at_risk(self) -> bool:
        """Alive, long enough to matter, and nothing said yet today."""
        return self.current >= MIN_STREAK and not self.active_today


def compute_streak(user_id: int, days: Iterable[date], today: date) -> Streak:
    """Streak state for one member as seen on local ``today``.

    Dates after ``today`` are ignored, so a late evaluation cannot be skewed by
    data that arrived in the meantime. Duplicates are harmless.
    """
    active = sorted({day for day in days if day <= today})
    if not active:
        return Streak(user_id=user_id, current=0, best=0, last_active=None, active_today=False)

    runs: list[tuple[date, int]] = []  # (last day of the run, length)
    start = previous = active[0]
    for day in active[1:]:
        if day - previous != ONE_DAY:
            runs.append((previous, (previous - start).days + 1))
            start = day
        previous = day
    runs.append((previous, (previous - start).days + 1))

    last_day, last_length = runs[-1]
    current = last_length if today - last_day <= ONE_DAY else 0

    broken = 0
    two_days_ago = today - 2 * ONE_DAY
    for end, length in reversed(runs):
        if end == two_days_ago:
            broken = length
            break
        if end < two_days_ago:
            break

    return Streak(
        user_id=user_id,
        current=current,
        best=max(length for _, length in runs),
        last_active=last_day,
        active_today=last_day == today,
        broken=broken,
    )


def rank_streaks(streaks: Iterable[Streak]) -> tuple[Streak, ...]:
    """Deterministic order: current, then best, then most recent, then id."""
    return tuple(
        sorted(
            streaks,
            key=lambda item: (
                -item.current,
                -item.best,
                -(item.last_active.toordinal() if item.last_active else 0),
                item.user_id,
            ),
        )
    )


@dataclass(frozen=True, slots=True)
class Nudge:
    user_id: int
    length: int
    broken: bool  # False: "racha en peligro"; True: "racha rota"


def evening_nudges(streaks: Sequence[Streak], *, cap: int = NUDGE_CAP) -> tuple[Nudge, ...]:
    """At-risk and just-broken streaks worth mentioning, longest first.

    One-day and two-day streaks never qualify. A member appears at most once;
    ties are broken by user id so the cap always cuts the same people.
    """
    candidates: list[Nudge] = []
    for streak in streaks:
        if streak.at_risk:
            candidates.append(Nudge(streak.user_id, streak.current, broken=False))
        elif streak.broken >= MIN_STREAK and not streak.active_today:
            candidates.append(Nudge(streak.user_id, streak.broken, broken=True))
    candidates.sort(key=lambda nudge: (-nudge.length, nudge.broken, nudge.user_id))
    return tuple(candidates[: max(0, cap)])
