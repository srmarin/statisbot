"""Rendering for /wrapped. Pure: a :class:`Wrapped` in, HTML out.

One self-contained element per line, so ``split_message`` can cut a long
recap safely. Names are plain text, never @mentions.
"""

from __future__ import annotations

from collections.abc import Mapping

from statisbot.domain.models import MessageKind
from statisbot.domain.stats import rank_icon
from statisbot.domain.wrapped import DAILY_CAP, Wrapped
from statisbot.rendering.format import (
    escape,
    format_date,
    format_date_range,
    format_weekday,
    plural,
)
from statisbot.rendering.moments import moment_block
from statisbot.rendering.titles import display_name

UNKNOWN_NAME = "alguien"

_MEDIA_LABELS: dict[MessageKind, tuple[str, str]] = {
    MessageKind.STICKER: ("sticker", "stickers"),
    MessageKind.GIF: ("gif", "gifs"),
    MessageKind.PHOTO: ("foto", "fotos"),
    MessageKind.VIDEO: ("vídeo", "vídeos"),
    MessageKind.VOICE: ("audio", "audios"),
    MessageKind.DOCUMENT: ("documento", "documentos"),
}


def number(count: int) -> str:
    """Spanish thousands separator: 12.345."""
    return f"{count:,}".replace(",", ".")


def _name(names: Mapping[int, str], user_id: int) -> str:
    return display_name(names.get(user_id) or UNKNOWN_NAME)


def _messages(count: int) -> str:
    return f"{number(count)} {plural(count, 'mensaje')}"


def _title(wrapped: Wrapped) -> str:
    suffix = " (en curso)" if wrapped.period.in_progress else ""
    return f"🎁 <b>Statisbot Wrapped · {escape(wrapped.period.label)}</b>{suffix}"


def wrapped_text(wrapped: Wrapped) -> str:
    period = wrapped.period
    lines = [_title(wrapped), f"📅 {format_date_range(period.start, period.end)}", ""]

    if wrapped.empty:
        lines.append("Nada que contar: no hay actividad registrada en este periodo. 🦗")
        lines += ["", *_coverage(wrapped)]
        return "\n".join(lines)

    lines += _numbers(wrapped)
    lines += _members(wrapped)
    lines += _hours(wrapped)
    lines += _couple(wrapped)
    lines += _words(wrapped)
    lines += _thread(wrapped)
    lines += _most_replied(wrapped)
    lines += _coverage(wrapped)
    return "\n".join(lines)


def _numbers(wrapped: Wrapped) -> list[str]:
    members = wrapped.active_members
    days = wrapped.active_days
    lines = [
        "📊 <b>En números</b>",
        f"💬 {_messages(wrapped.total_messages)} de {members} {plural(members, 'persona')} "
        f"en {days} {plural(days, 'día activo', 'días activos')}",
    ]
    if wrapped.media:
        parts = ", ".join(
            f"{number(count)} {_MEDIA_LABELS[kind][0 if count == 1 else 1]}"
            for kind, count in wrapped.media
        )
        lines.append(f"📸 {number(wrapped.media_total)} multimedia: {parts}")
    if wrapped.busiest_day is not None:
        day, count = wrapped.busiest_day
        lines.append(
            f"📆 Día más movido: {format_weekday(day)} {format_date(day)} ({_messages(count)})"
        )
    lines.append("")
    return lines


def _members(wrapped: Wrapped) -> list[str]:
    if not wrapped.members:
        return []
    lines = [f"🏆 <b>Quién más ha hablado</b> (máximo {DAILY_CAP} mensajes por día)"]
    for rank, line in enumerate(wrapped.members, start=1):
        lines.append(
            f"{rank_icon(rank)} {_name(wrapped.names, line.user_id)} — "
            f"{_messages(line.messages)} en {line.days} {plural(line.days, 'día')}"
        )
    lines.append("")
    return lines


def _hours(wrapped: Wrapped) -> list[str]:
    if not wrapped.hours:
        return []
    lines = ["⏰ <b>Horas punta</b>"]
    for hour, count in wrapped.hours:
        lines.append(f"🕐 {hour:02d}:00–{(hour + 1) % 24:02d}:00 — {_messages(count)}")  # noqa: RUF001
    lines.append("")
    return lines


def _couple(wrapped: Wrapped) -> list[str]:
    couple = wrapped.couple
    if couple is None:
        return [
            "💞 <b>Pareja del chat</b>",
            "Desierta: nadie se ha respondido lo bastante en los dos sentidos.",
            "",
        ]
    first = _name(wrapped.names, couple.first)
    second = _name(wrapped.names, couple.second)
    return [
        "💞 <b>Pareja del chat</b>",
        f"{first} y {second} — {couple.first_to_second} "
        f"{plural(couple.first_to_second, 'respuesta')} de ida y "
        f"{couple.second_to_first} de vuelta",
        "",
    ]


def _words(wrapped: Wrapped) -> list[str]:
    if not wrapped.words:
        return []
    parts = " · ".join(f"«{escape(word)}» ({number(count)})" for word, count in wrapped.words)
    return ["🗣️ <b>Palabras más usadas</b>", parts, ""]


def _thread(wrapped: Wrapped) -> list[str]:
    thread = wrapped.thread
    if thread is None:
        return []
    starter = _name(wrapped.names, thread.root.user_id)
    people = thread.participants
    return [
        "🧵 <b>Hilo más largo</b>",
        f"{_messages(thread.size)} entre {people} {plural(people, 'persona')} "
        f"el {format_date(thread.root.local_date)}; lo empezó {starter}",
        "",
    ]


def _most_replied(wrapped: Wrapped) -> list[str]:
    message = wrapped.most_replied
    if message is None:
        return []
    return [
        moment_block(message, wrapped.most_replied_count, title="Mensaje más respondido"),
        f"📅 {format_date(message.local_date)}",
        "",
    ]


def _coverage(wrapped: Wrapped) -> list[str]:
    """Say which window each part covers: text is bounded by retention."""
    lines = []
    if wrapped.stats_window is None:
        lines.append("📝 El registro de actividad de este periodo ya se borró.")
    else:
        start, end = wrapped.stats_window
        lines.append(f"📝 Recuentos del {format_date(start)} al {format_date(end)}.")
    days = wrapped.retention_days
    kept = (
        f"los mensajes se guardan {days} {plural(days, 'día')}"
        if days
        else "los mensajes se borran cada día"
    )
    if wrapped.text_window is None:
        lines.append(f"Palabras, hilo y mensaje citado: sin datos, {kept}.")
    else:
        start, end = wrapped.text_window
        lines.append(
            f"Palabras, hilo y mensaje citado: del {format_date(start)} al "
            f"{format_date(end)} ({kept})."
        )
    return lines


def unknown_wrapped_scope_text() -> str:
    return (
        "Prueba con <code>/wrapped mes</code>, <code>/wrapped año</code> "
        "o añade <code>pasado</code>: <code>/wrapped mes pasado</code>."
    )
