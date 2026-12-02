"""Mapa de calor: messages per weekday and local hour, as pure functions.

The grid is built from activity-ledger timestamps, so it survives message
retention and follows a timezone change like the rollup does. Rows are
weekdays, Monday first; columns are the 24 local hours.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum

from statisbot.domain.time import ChatClock

HOURS = 24
WEEKDAYS = 7

Grid = tuple[tuple[int, ...], ...]


class HeatmapScope(StrEnum):
    WEEK = "semana"
    MONTH = "mes"


SCOPE_DAYS = {HeatmapScope.WEEK: 7, HeatmapScope.MONTH: 30}

_ALIASES = {
    "semana": HeatmapScope.WEEK,
    "week": HeatmapScope.WEEK,
    "mes": HeatmapScope.MONTH,
    "month": HeatmapScope.MONTH,
}


@dataclass(frozen=True, slots=True)
class HeatmapWindow:
    scope: HeatmapScope
    start: date
    end: date

    @property
    def label(self) -> str:
        return f"últimos {SCOPE_DAYS[self.scope]} días"


def parse_scope(args: Sequence[str], today: date) -> HeatmapWindow | None:
    """``[]`` or ``semana`` is the last 7 days, today included; ``mes`` is 30."""
    if len(args) > 1:
        return None
    scope = _ALIASES.get(args[0].casefold()) if args else HeatmapScope.WEEK
    if scope is None:
        return None
    return HeatmapWindow(scope, today - timedelta(days=SCOPE_DAYS[scope] - 1), today)


def heat_grid(timestamps: Iterable[datetime], clock: ChatClock) -> Grid:
    """Count each instant in its local ``[weekday][hour]`` cell."""
    cells = [[0] * HOURS for _ in range(WEEKDAYS)]
    for ts in timestamps:
        local_date, hour = clock.local_parts(ts)
        cells[local_date.weekday()][hour] += 1
    return tuple(tuple(row) for row in cells)


def grid_total(grid: Grid) -> int:
    return sum(sum(row) for row in grid)


def peak_cell(grid: Grid) -> tuple[int, int, int] | None:
    """``(weekday, hour, count)`` of the busiest cell; earliest wins a tie."""
    best: tuple[int, int, int] | None = None
    for weekday, row in enumerate(grid):
        for hour, count in enumerate(row):
            if count > 0 and (best is None or count > best[2]):
                best = (weekday, hour, count)
    return best
