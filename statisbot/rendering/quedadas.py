"""/quedada texts. Pure: data in, HTML out. Names are plain, never mentions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from statisbot.domain.quedadas import (
    Answer,
    Headcount,
    ParseError,
    Quedada,
    Status,
    countdown,
)
from statisbot.rendering.format import WEEKDAYS_ES, escape
from statisbot.rendering.titles import display_name

ANSWER_LABELS: dict[Answer, str] = {
    Answer.YES: "✅ Voy",
    Answer.MAYBE: "🤔 Quizá",
    Answer.NO: "❌ No voy",
}


def when_text(starts_at: datetime, tz: ZoneInfo) -> str:
    local = starts_at.astimezone(tz)
    return f"{WEEKDAYS_ES[local.weekday()]} {local.day}/{local.month} a las {local:%H:%M}"


def _place_line(place: str) -> str:
    return f"📍 {escape(place)}\n" if place else ""


def _names(user_ids: Sequence[int], names: Mapping[int, str]) -> str:
    return ", ".join(display_name(names.get(user_id, "")) for user_id in user_ids)


def _answer_lines(headcount: Headcount, names: Mapping[int, str]) -> str:
    lines = []
    groups = (
        (Answer.YES, headcount.going),
        (Answer.MAYBE, headcount.maybe),
        (Answer.NO, headcount.declined),
    )
    for answer, user_ids in groups:
        line = f"{ANSWER_LABELS[answer]} ({len(user_ids)})"
        if user_ids:
            line += f": {_names(user_ids, names)}"
        lines.append(line)
    return "\n".join(lines)


def poll_text(
    quedada: Quedada,
    headcount: Headcount,
    names: Mapping[int, str],
    *,
    now: datetime,
    tz: ZoneInfo,
) -> str:
    return (
        "🍻 <b>Quedada</b>\n"
        f"🗓 {when_text(quedada.starts_at, tz)} ({countdown(quedada.starts_at, now)})\n"
        f"{_place_line(quedada.place)}\n"
        f"{_answer_lines(headcount, names)}"
    )


def reminder_text(
    quedada: Quedada,
    headcount: Headcount,
    names: Mapping[int, str],
    *,
    now: datetime,
    tz: ZoneInfo,
) -> str:
    return (
        f"⏰ <b>Recordatorio</b>: la quedada es {when_text(quedada.starts_at, tz)} "
        f"({countdown(quedada.starts_at, now)}).\n"
        f"{_place_line(quedada.place)}\n"
        f"{_answer_lines(headcount, names)}"
    )


def closed_text(
    quedada: Quedada,
    headcount: Headcount | None,
    names: Mapping[int, str],
    *,
    tz: ZoneInfo,
) -> str:
    """The final headcount, or the cancellation notice.

    ``headcount`` is None when the RSVPs are already gone (a stale button on a
    closed plan); the stored counts are shown instead, without names.
    """
    when = when_text(quedada.starts_at, tz)
    if quedada.status is Status.CANCELLED:
        return f"🚫 <b>Quedada cancelada</b> ({when}).\n{_place_line(quedada.place)}".rstrip()
    header = f"🏁 <b>Quedada cerrada</b> ({when})\n{_place_line(quedada.place)}"
    if headcount is not None:
        going = len(headcount.going)
        body = f"Al final {'va' if going == 1 else 'vais'} {going}.\n\n" + _answer_lines(
            headcount, names
        )
    else:
        counts = quedada.counts or {}
        body = (
            f"{ANSWER_LABELS[Answer.YES]}: {counts.get(Answer.YES, 0)} · "
            f"{ANSWER_LABELS[Answer.MAYBE]}: {counts.get(Answer.MAYBE, 0)} · "
            f"{ANSWER_LABELS[Answer.NO]}: {counts.get(Answer.NO, 0)}"
        )
    return f"{header}\n{body}"


def usage_text() -> str:
    return (
        "🍻 <b>Cómo montar una quedada</b>\n\n"
        "<code>/quedada sábado 21:00 en el bar de Pepe</code>\n"
        "<code>/quedada mañana a las 20h en casa de Ana</code>\n"
        "<code>/quedada 24/12 22:30 cena</code>\n\n"
        "Una quedada por chat. Quien la crea (o un admin) puede usar "
        "<code>/quedada cerrar</code> o <code>/quedada cancelar</code>."
    )


_PARSE_ERRORS: dict[ParseError, str] = {
    ParseError.EMPTY: "Dime cuándo y dónde.",
    ParseError.NO_TIME: "Me falta la hora. Prueba con <code>21:00</code> o <code>a las 21</code>.",
    ParseError.BAD_DATE: "Esa fecha no existe.",
    ParseError.PAST: "Esa hora ya ha pasado. Las quedadas son para el futuro.",
    ParseError.TOO_FAR: "Eso queda muy lejos: como mucho a 60 días vista.",
}


def parse_error_text(reason: ParseError) -> str:
    return f"{_PARSE_ERRORS[reason]}\n\n{usage_text()}"


def already_open_text() -> str:
    return (
        "Ya hay una quedada en marcha en este chat. Ciérrala con "
        "<code>/quedada cerrar</code> o cancélala con <code>/quedada cancelar</code> "
        "antes de montar otra."
    )


def nothing_open_text() -> str:
    return "No hay ninguna quedada en marcha."


def not_allowed_text() -> str:
    return "Solo quien montó la quedada o un admin puede cerrarla o cancelarla."


def closed_alert_text() -> str:
    return "Esta quedada ya está cerrada."


def opted_out_alert_text() -> str:
    return "Pediste que no guarde tus datos, así que no puedo apuntar tu respuesta."


def answered_alert_text(answer: Answer) -> str:
    return f"Apuntado: {ANSWER_LABELS[answer]}"
