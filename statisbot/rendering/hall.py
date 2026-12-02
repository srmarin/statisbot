"""The hall of fame. Pure functions: records in, HTML out.

Every line says who, what the number means and when it was set. Names come
from the render-time lookup and are escaped; no message text is ever shown.
"""

from __future__ import annotations

from collections.abc import Callable

from statisbot.domain.hall import (
    DEFAULT_HALL_RULES,
    HALL_ORDER,
    HallMetric,
    HallOfFame,
    HallRecord,
)
from statisbot.rendering.format import format_date, plural
from statisbot.rendering.titles import display_name


def _capped(count: int) -> str:
    return f"{count} o más" if count >= DEFAULT_HALL_RULES.daily_cap else str(count)


def _longest_message(record: HallRecord) -> str:
    return (
        f"{record.value} {plural(record.value, 'carácter', 'caracteres')} "
        f"de una sentada, el {format_date(record.local_date)}"
    )


def _most_replies(record: HallRecord) -> str:
    return (
        f"{_capped(record.value)} {plural(record.value, 'respuesta')} "
        f"{plural(record.value, 'recibida')} el {format_date(record.local_date)}"
    )


def _latest_hour(record: HallRecord) -> str:
    hours, minutes = divmod(record.value, 60)
    when = (
        "de madrugada"
        if hours < DEFAULT_HALL_RULES.night_end_hour
        else "y sin pensar en irse a dormir"
    )
    return (
        f"escribiendo a las {hours:02d}:{minutes:02d} {when}, el {format_date(record.local_date)}"
    )


def _most_stickers(record: HallRecord) -> str:
    return (
        f"{_capped(record.value)} {plural(record.value, 'sticker')} "
        f"en un solo día, el {format_date(record.local_date)}"
    )


def _longest_monologue(record: HallRecord) -> str:
    return (
        f"{record.value} mensajes seguidos sin que nadie dijera ni mu, "
        f"el {format_date(record.local_date)}"
    )


_RECORDS: dict[HallMetric, tuple[str, str, Callable[[HallRecord], str]]] = {
    HallMetric.LONGEST_MESSAGE: ("📜", "El mensaje más largo", _longest_message),
    HallMetric.MOST_REPLIES: ("💬", "Más respuestas en un día", _most_replies),
    HallMetric.LATEST_HOUR: ("🌙", "La hora más intempestiva", _latest_hour),
    HallMetric.MOST_STICKERS: ("🎨", "Más stickers en un día", _most_stickers),
    HallMetric.LONGEST_MONOLOGUE: ("🎙️", "El monólogo más largo", _longest_monologue),
}


def record_line(record: HallRecord, name: str) -> str:
    icon, label, describe = _RECORDS[record.metric]
    return f"{icon} <b>{label}</b>: {display_name(name)} — {describe(record)}"


def vacant_line(metric: HallMetric) -> str:
    icon, label, _ = _RECORDS[metric]
    return f"{icon} <b>{label}</b>: vacante. Todo tuyo."


def hall_text(hall: HallOfFame) -> str:
    if not hall.records:
        return (
            "🏛️ <b>Salón de la fama</b>\n\nTodavía no hay récords. Hablad un poco y vuelvo a mirar."
        )
    held = {record.metric: record for record in hall.records}
    lines = [
        record_line(held[metric], hall.names.get(held[metric].user_id, ""))
        if metric in held
        else vacant_line(metric)
        for metric in HALL_ORDER
    ]
    cap = DEFAULT_HALL_RULES.daily_cap
    return "\n".join(
        [
            "🏛️ <b>Salón de la fama</b>",
            "",
            *lines,
            "",
            "Los récords de actividad salen de los metadatos (sin texto) y duran "
            "lo que duran ellos. El del mensaje más largo solo mira los mensajes "
            "que aún guardo y nunca enseña el texto.",
            f"Nada de contar mensajes a lo bruto: cada día cuenta como mucho {cap}. "
            "El monólogo solo es para quien tenga /bromas on.",
        ]
    )
