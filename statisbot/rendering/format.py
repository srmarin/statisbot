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


def utf16_length(text: str) -> int:
    """Telegram measures its 4096 limit in UTF-16 code units, not code points.

    An emoji outside the BMP (most of them) counts as two, so a chunk of 4096
    "characters" can be rejected if it contains many of them.
    """
    return len(text.encode("utf-16-le")) // 2


def _plain_cut(text: str, limit: int) -> int:
    """Longest prefix that fits in ``limit`` UTF-16 units. Always advances."""
    used = 0
    index = 0
    for char in text:
        width = 2 if ord(char) > 0xFFFF else 1
        if used + width > limit:
            break
        used += width
        index += 1
    return max(index, 1)


def _last_safe_boundary(text: str, cut: int) -> int:
    """Pull ``cut`` back to the start of a tag or entity it landed inside."""
    prefix = text[:cut]
    lt = prefix.rfind("<")
    if lt != -1 and ">" not in text[lt:cut]:
        cut = lt
    prefix = text[:cut]
    amp = prefix.rfind("&")
    if amp != -1 and ";" not in text[amp:cut]:
        cut = amp
    return cut


def _hard_cut(text: str, limit: int) -> int:
    plain = _plain_cut(text, limit)
    safe = _last_safe_boundary(text, plain)
    # A tag/entity at the very start can push the safe point to zero; splitting
    # it is bad, but an empty chunk would loop forever.
    return safe if safe > 0 else plain


def split_message(text: str, limit: int = TELEGRAM_LIMIT) -> list[str]:
    """Split on line boundaries so tags are never cut in half.

    Our reports put one self-contained line per element, which is what makes
    this safe: no chunk ever contains half a tag. ``limit`` is in UTF-16 code
    units, the same unit Telegram enforces.
    """
    if utf16_length(text) <= limit:
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    size = 0

    for line in text.split("\n"):
        while utf16_length(line) > limit:
            # Pathological single line: hard split at a safe boundary.
            if current:
                chunks.append("\n".join(current))
                current, size = [], 0
            cut = _hard_cut(line, limit)
            chunks.append(line[:cut])
            line = line[cut:]

        width = utf16_length(line)
        added = width + (1 if current else 0)
        if size + added > limit and current:
            chunks.append("\n".join(current))
            current, size = [], 0
            added = width

        current.append(line)
        size += added

    if current:
        chunks.append("\n".join(current))

    return chunks
