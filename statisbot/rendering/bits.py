"""Rendering for the small recurring bits: /mapa, palabra de la semana, modo silencio.

Pure: data in, HTML out. Every word and quote goes through ``escape``; names
are plain text, never @mentions, so nobody gets pinged.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from datetime import date

from statisbot.domain.heatmap import HeatmapWindow
from statisbot.domain.models import Message
from statisbot.rendering.format import escape, format_date, format_date_range, plural
from statisbot.rendering.moments import truncate

WEEKDAY_SHORT = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
WEEKDAY_LONG = (
    "los lunes",
    "los martes",
    "los miércoles",
    "los jueves",
    "los viernes",
    "los sábados",
    "los domingos",
)

DEAD_CHAT_LINES = (
    "¿Estáis muertos? 💀",
    "Hola, ¿hay alguien? Este grupo tiene menos vida que un cactus de plástico. 🌵",
    "Silencio absoluto. Empiezo a preocuparme. Que alguien diga algo, aunque sea «hola». 👀",
    "Aquí solo se oyen grillos. 🦗 ¿Seguís vivos?",
)


def bit_disabled_text() -> str:
    return "Esto está apagado en este bot. Pídeselo a quien lo administra. 💤"


# -- mapa de calor -------------------------------------------------------------


def heatmap_title(window: HeatmapWindow) -> str:
    return f"Mapa de calor · {window.label}"


def heatmap_caption(window: HeatmapWindow, total: int, peak: tuple[int, int, int] | None) -> str:
    lines = [
        f"🔥 Mapa de calor · {format_date_range(window.start, window.end)}",
        f"{total} {plural(total, 'mensaje')}",
    ]
    if peak is not None:
        weekday, hour, count = peak
        lines.append(f"Hora punta: {WEEKDAY_LONG[weekday]} a las {hour:02d}:00 ({count})")
    return "\n".join(lines)


def no_heat_text(window: HeatmapWindow) -> str:
    return f"Ni un mensaje en los {window.label}. El mapa sale en blanco. 🧊"


def unknown_heatmap_scope_text() -> str:
    return "Prueba con <code>/mapa semana</code> o <code>/mapa mes</code>."


# -- palabra de la semana ------------------------------------------------------


def _times(count: int) -> str:
    return f"{count} {plural(count, 'mensaje')}"


def word_of_week_section(words: Sequence[tuple[str, int]]) -> str | None:
    """The weekly report's block. ``None`` when nobody repeated anything."""
    if not words:
        return None
    word, count = words[0]
    lines = [
        "🗣️ <b>Palabra de la semana</b>",
        f"«<b>{escape(word)}</b>», en {_times(count)}",
    ]
    rest = words[1:]
    if rest:
        runners = ", ".join(f"{escape(other)} ({n})" for other, n in rest)
        lines.append(f"<i>Le siguen: {runners}</i>")
    return "\n".join(lines)


def word_of_week_text(words: Sequence[tuple[str, int]], start: date, end: date) -> str:
    """/palabra: the week so far."""
    header = f"🗣️ <b>Palabra de la semana</b> (en curso)\n📅 {format_date_range(start, end)}"
    if not words:
        return f"{header}\n\nEsta semana nadie repite nada. Originalidad máxima. 🤷"
    word, count = words[0]
    lines = [header, "", f"De momento gana «<b>{escape(word)}</b>», en {_times(count)}."]
    rest = words[1:]
    if rest:
        runners = ", ".join(f"{escape(other)} ({n})" for other, n in rest)
        lines.append(f"<i>Le siguen: {runners}</i>")
    return "\n".join(lines)


# -- modo silencio -------------------------------------------------------------


def _hours(hours: int) -> str:
    return f"{hours} {plural(hours, 'hora')}"


def silence_quote_text(message: Message, hours: int) -> str:
    # One line for the quote, so the splitter never cuts the <blockquote>.
    # Truncation happens before escaping, as in the momento del día.
    quote = escape(truncate(message.text or ""))
    who = escape(message.username or "Alguien")
    return (
        f"🦗 <b>Modo silencio</b>\n"
        f"{_hours(hours)} sin decir ni mu. Para romper el hielo, un clásico del "
        f"{format_date(message.local_date)}:\n"
        f"<blockquote>{quote}</blockquote>\n"
        f"— {who}"
    )


def silence_canned_text(hours: int, rng: random.Random) -> str:
    return (
        f"🦗 <b>Modo silencio</b>\n{_hours(hours)} sin decir ni mu.\n{rng.choice(DEAD_CHAT_LINES)}"
    )
