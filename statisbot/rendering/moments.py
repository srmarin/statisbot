"""Rendering for the Momento del día quote."""

from __future__ import annotations

from statisbot.domain.models import Message
from statisbot.rendering.format import escape, plural

QUOTE_LIMIT = 280
ELLIPSIS = "…"


def truncate(text: str, limit: int = QUOTE_LIMIT) -> str:
    """Collapse whitespace and cut near ``limit``, preferably at a word."""
    flat = " ".join(text.split())
    if len(flat) <= limit:
        return flat
    cut = flat[:limit]
    space = cut.rfind(" ")
    # Only back off to a word boundary when it does not throw away most of it.
    if space >= limit * 3 // 4:
        cut = cut[:space]
    return cut.rstrip() + ELLIPSIS


def moment_block(message: Message, replies: int, *, title: str) -> str:
    # The quote is one line on purpose: the splitter cuts on newlines, and a
    # single line keeps the <blockquote> tag whole. Truncation happens before
    # escaping, so an entity like &amp; can never be cut in half. The display
    # name is plain text, never an @mention, so nobody gets pinged.
    quote = escape(truncate(message.text or ""))
    who = escape(message.username or "Alguien")
    return (
        f"💬 <b>{escape(title)}</b>\n"
        f"<blockquote>{quote}</blockquote>\n"
        f"— {who}, con {replies} {plural(replies, 'respuesta')}"
    )


def no_moment_text(label: str) -> str:
    return f"{label} nadie ha respondido lo bastante a nada. Sin momento. 🤷"


def unknown_moment_scope_text() -> str:
    return "Prueba con <code>/momento hoy</code> o <code>/momento ayer</code>."
