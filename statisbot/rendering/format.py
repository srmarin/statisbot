"""Low-level formatting helpers.

Everything user-provided goes through :func:`escape` before it reaches a
message. We send ``parse_mode=HTML``, so only three characters matter and there
is no Markdown dialect to get lost in.
"""

from __future__ import annotations

import html
from datetime import date

TELEGRAM_LIMIT = 4096
BAR_WIDTH = 12
BAR_CHAR = "█"
WEEKDAYS_ES = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")


def escape(value: object) -> str:
    """Escape text for Telegram's HTML parse mode."""
    return html.escape(str(value), quote=False)


def format_date(day: date) -> str:
    return day.strftime("%d/%m/%Y")


def format_weekday(day: date) -> str:
    return WEEKDAYS_ES[day.weekday()]


def format_date_range(start: date, end: date) -> str:
    return f"{format_date(start)} – {format_date(end)}"  # noqa: RUF001 - en dash is intentional


def bar(count: int, maximum: int, width: int = BAR_WIDTH) -> str:
    """Proportional bar. Any non-zero value gets at least one block."""
    if count <= 0 or maximum <= 0:
        return ""
    blocks = max(1, round(count / maximum * width))
    return BAR_CHAR * blocks


def plural(count: int, singular: str, plural_form: str | None = None) -> str:
    if count == 1:
        return singular
    return plural_form if plural_form is not None else f"{singular}s"


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split on line boundaries so tags are never cut in half.

    Our reports put one self-contained line per element, which is what makes
    this safe: no chunk ever contains half a tag.
    """
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    size = 0

    for line in text.split("\n"):
        while len(line) > limit:
            # Pathological single line: hard split, but only where it is needed.
            if current:
                chunks.append("\n".join(current))
                current, size = [], 0
            chunks.append(line[:limit])
            line = line[limit:]

        added = len(line) + (1 if current else 0)
        if size + added > limit and current:
            chunks.append("\n".join(current))
            current, size = [], 0
            added = len(line)

        current.append(line)
        size += added

    if current:
        chunks.append("\n".join(current))

    return chunks
