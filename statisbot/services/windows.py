"""Time windows offered by /resumen.

Replaces the old fixed hour grid, which had two problems: its buttons were
computed with hardcoded UTC offsets, and the last button silently covered the
wrong range. These are relative to *now* and always correct.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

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


def build_window(key: str, clock: ChatClock, now: datetime | None = None) -> Window:
    if key not in WINDOW_KEYS:
        raise ValueError(f"unknown window: {key!r}")

    current = now or clock.now()

    match key:
        case "1h":
            start, end, label = current - timedelta(hours=1), current, "la última hora"
        case "3h":
            start, end, label = current - timedelta(hours=3), current, "las últimas 3 horas"
        case "today":
            today = current.astimezone(clock.tz).date()
            start, end = clock.day_bounds_utc(today)
            label = "hoy"
        case "yesterday":
            yesterday = current.astimezone(clock.tz).date() - timedelta(days=1)
            start, end = clock.day_bounds_utc(yesterday)
            label = "ayer"
        case _:  # pragma: no cover - guarded by WINDOW_KEYS
            raise ValueError(f"unknown window: {key!r}")

    return Window(key=key, label=label, start=start, end=end)
