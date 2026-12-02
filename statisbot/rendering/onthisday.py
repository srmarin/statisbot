"""Rendering for Tal día como hoy."""

from __future__ import annotations

from datetime import date

from statisbot.domain.models import Message
from statisbot.rendering.format import escape, format_date, plural
from statisbot.rendering.moments import truncate


def on_this_day_block(message: Message, day: date, replies: int) -> str:
    # Same shape as the Momento del día: one-line quote truncated before
    # escaping, and a plain display name so nobody gets pinged a year later.
    quote = escape(truncate(message.text or ""))
    who = escape(message.username or "Alguien")
    tail = f", con {replies} {plural(replies, 'respuesta')}" if replies else ""
    return (
        "📜 <b>Tal día como hoy, hace un año</b>\n"
        f"<blockquote>{quote}</blockquote>\n"
        f"— {who}, el {format_date(day)}{tail}"
    )


def no_on_this_day_text() -> str:
    return (
        "📜 Hace un año, este día, no tengo nada que rescatar: o el grupo aún no "
        "existía, o estaba en silencio, o ya lo he olvidado. Vuelve mañana. 🕰️"
    )
