"""Rendering for the Preguntas sin responder digest."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from statisbot.domain.models import Message
from statisbot.rendering.format import escape
from statisbot.rendering.moments import truncate

SUPERGROUP_PREFIX = "-100"


def message_link(message: Message) -> str | None:
    """``t.me/c`` link for supergroups; basic groups have no message links.

    The link only opens for members of the chat, so it reveals nothing the
    quote does not already show.
    """
    raw = str(message.chat_id)
    if not raw.startswith(SUPERGROUP_PREFIX) or len(raw) == len(SUPERGROUP_PREFIX):
        return None
    return f"https://t.me/c/{raw.removeprefix(SUPERGROUP_PREFIX)}/{message.message_id}"


def waited(message: Message, now: datetime) -> str:
    hours = int((now - message.ts_utc).total_seconds() // 3600)
    if hours >= 24:
        return "hace más de un día"
    return f"hace {max(hours, 1)} h"


def questions_block(questions: Sequence[Message], now: datetime) -> str:
    # Each quote is one line so the splitter never cuts a <blockquote> in two;
    # truncation happens before escaping. Names are plain text, never
    # @mentions: the digest nudges the group, it does not ping the asker.
    lines = [
        "❓ <b>Preguntas sin responder</b>",
        "Se quedaron flotando en el chat. ¿Alguien se anima?",
    ]
    for question in questions:
        who = escape(question.username or "Alguien")
        footer = f"— {who}, {waited(question, now)}"
        link = message_link(question)
        if link is not None:
            footer += f' · <a href="{link}">ir a la pregunta</a>'
        lines.append(f"<blockquote>{escape(truncate(question.text or ''))}</blockquote>")
        lines.append(footer)
    return "\n".join(lines)


def no_questions_text() -> str:
    return "Ni una pregunta en el aire. Este grupo responde que da gusto. 🙌"
