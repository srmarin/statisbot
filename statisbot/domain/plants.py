"""La planta: a per-member plant grown from local active days.

Pure: no SQL, no clock. A plant has no state of its own; it is a function of
the member's active days, the same dates streaks are computed from. That keeps
it consistent with the rollup: a timezone change, retention, /progreso off or
/forget change the dates and the plant follows.

Growth is gentle on purpose:

* every active day adds one point, and a day that is part of a live streak of
  at least :data:`~statisbot.domain.streaks.MIN_STREAK` days adds one more;
* growth never goes down while there is data: a silent day adds nothing and
  takes nothing away;
* after ``wilt_after_days`` silent days the plant is shown as wilted, and the
  first active day afterwards revives it. The only cost of a gap is the streak
  bonus that has to be rebuilt.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta

from statisbot.domain.streaks import MIN_STREAK, compute_streak

DEFAULT_WILT_AFTER_DAYS = 4
# /jardin names at most this many plants, biggest first.
GARDEN_CAP = 12

ONE_DAY = timedelta(days=1)


@dataclass(frozen=True, slots=True)
class Stage:
    min_growth: int
    name: str
    icon: str


# Ascending thresholds. The first one is the empty pot of a member who has
# never written; anyone with an active day is at least a sprout.
STAGES: tuple[Stage, ...] = (
    Stage(0, "Semilla", "🌰"),
    Stage(1, "Brote", "🌱"),
    Stage(5, "Plantita", "🌿"),
    Stage(15, "Arbusto", "🪴"),
    Stage(35, "Arbolito", "🌲"),
    Stage(70, "Árbol", "🌳"),
    Stage(150, "Árbol centenario", "🌳"),
)


@dataclass(frozen=True, slots=True)
class PlantRules:
    wilt_after_days: int = DEFAULT_WILT_AFTER_DAYS

    def __post_init__(self) -> None:
        if self.wilt_after_days < 1:
            raise ValueError("wilt_after_days must be at least 1")


@dataclass(frozen=True, slots=True)
class Plant:
    user_id: int
    growth: int
    stage: Stage
    active_days: int
    streak: int
    last_active: date | None
    idle_days: int  # whole local days since the last active day; 0 if active today
    wilted: bool

    @property
    def stage_index(self) -> int:
        return STAGES.index(self.stage)


def stage_for(growth: int) -> Stage:
    current = STAGES[0]
    for stage in STAGES:
        if growth >= stage.min_growth:
            current = stage
    return current


def _active(days: Iterable[date], until: date) -> list[date]:
    return sorted({day for day in days if day <= until})


def _growth(active: list[date]) -> int:
    """Points for a sorted, de-duplicated list of active days.

    The streak bonus asks :func:`compute_streak` what the streak was on each
    day. Only the last ``MIN_STREAK`` days can decide whether it reached
    ``MIN_STREAK``, so each call gets that short window and the whole thing
    stays linear in the number of active days.
    """
    total = 0
    for index, day in enumerate(active):
        window = active[max(0, index - MIN_STREAK + 1) : index + 1]
        streak = compute_streak(0, window, day)
        total += 2 if streak.current >= MIN_STREAK else 1
    return total


def growth_on(days: Iterable[date], until: date) -> int:
    """Growth points accumulated up to and including local ``until``."""
    return _growth(_active(days, until))


def compute_plant(
    user_id: int,
    days: Iterable[date],
    today: date,
    rules: PlantRules | None = None,
) -> Plant:
    """The plant as seen on local ``today``. Later dates are ignored."""
    rules = rules or PlantRules()
    active = _active(days, today)
    growth = _growth(active)
    streak = compute_streak(user_id, active, today)
    last = streak.last_active
    idle = (today - last).days if last is not None else 0
    return Plant(
        user_id=user_id,
        growth=growth,
        stage=stage_for(growth),
        active_days=len(active),
        streak=streak.current,
        last_active=last,
        idle_days=idle,
        wilted=last is not None and idle >= rules.wilt_after_days,
    )


def rank_plants(plants: Iterable[Plant]) -> tuple[Plant, ...]:
    """Biggest first; healthy before wilted; then most recent, then id."""
    return tuple(
        sorted(
            plants,
            key=lambda plant: (
                -plant.growth,
                plant.wilted,
                -(plant.last_active.toordinal() if plant.last_active else 0),
                plant.user_id,
            ),
        )
    )


def week_growth(days: Iterable[date], week_start: date) -> int:
    """Growth gained during the Monday-Sunday week starting ``week_start``.

    A delta, not a total: an old tree that idled all week gains nothing, and a
    newcomer who wrote every day can win.
    """
    active = list(days)
    end = week_start + timedelta(days=6)
    return growth_on(active, end) - growth_on(active, week_start - ONE_DAY)


@dataclass(frozen=True, slots=True)
class Gardener:
    user_id: int
    gained: int


def best_gardeners(gains: Mapping[int, int]) -> tuple[Gardener, ...]:
    """Everyone tied on the largest positive weekly gain, by user id.

    A tie shares the crown instead of being broken by something arbitrary.
    Nobody is crowned for a week in which no plant grew.
    """
    best = max((gain for gain in gains.values() if gain > 0), default=0)
    if best == 0:
        return ()
    return tuple(Gardener(user_id, gain) for user_id, gain in sorted(gains.items()) if gain == best)
