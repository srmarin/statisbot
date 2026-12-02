"""Time windows offered by /resumen.

Relative to *now*, so they cannot drift with DST. The local date fields are
computed here, once, rather than by the handler.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from statisbot.domain.time import ChatClock

WINDOW_KEYS = ("1h", "3h", "today", "yesterday")

BUTTON_LABELS = {
    "1h": "Última hora",
    "3h": "Últimas 3 horas",
    "today": "Hoy",
    "yesterday": "Ayer",
}


@dataclass(frozen=True, slots=True)
class Window:
    key: str
    label: str
    start: datetime
    end: datetime
    local_start: date
    local_end: date


def build_window(key: str, clock: ChatClock, now: datetime | None = None) -> Window:
    if key not in WINDOW_KEYS:
        raise ValueError(f"unknown window: {key!r}")

    current = now or clock.now()
    today = current.astimezone(clock.tz).date()

    match key:
        case "1h":
            start, end, label = current - timedelta(hours=1), current, "la última hora"
        case "3h":
            start, end, label = current - timedelta(hours=3), current, "las últimas 3 horas"
        case "today":
            start, end = clock.day_bounds_utc(today)
            label = "hoy"
        case "yesterday":
            start, end = clock.day_bounds_utc(today - timedelta(days=1))
            label = "ayer"
        case _:  # pragma: no cover - unreachable, guarded above
            raise ValueError(f"unknown window: {key!r}")

    local_start = clock.local_date(start)
    # The end bound is exclusive, so step back an instant before taking its date.
    local_end = clock.local_date(end - timedelta(microseconds=1))

    return Window(
        key=key,
        label=label,
        start=start,
        end=end,
        local_start=local_start,
        local_end=local_end,
    )
