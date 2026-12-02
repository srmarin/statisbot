"""Texts for /recordatorio, /recordatorios and the delivered reminder.

The delivered reminder mentions its creator with a text mention
(``tg://user?id=``): they asked to be pinged, it reaches only them, and it
works for members without a public @username. Nobody else is ever mentioned.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from zoneinfo import ZoneInfo

from statisbot.domain.reminders import (
    MAX_PER_CHAT,
    MAX_PER_MEMBER,
    MAX_TEXT_LENGTH,
    Reminder,
    ReminderProblem,
)
from statisbot.rendering.format import escape
from statisbot.rendering.titles import display_name

_USAGE = (
    "⏰ Dime cuándo y qué. Por ejemplo:\n"
    "<code>/recordatorio 2h comprar hielo</code>\n"
    "<code>/recordatorio 30m sacar la pizza</code>\n"
    "<code>/recordatorio mañana 10:00 llamar al casero</code>\n"
    "<code>/recordatorio 24/12 18:00 cena de Navidad</code>\n\n"
    "/recordatorios muestra los pendientes."
)

_PROBLEMS: dict[ReminderProblem, str] = {
    ReminderProblem.USAGE: _USAGE,
    ReminderProblem.NO_TEXT: "¿Y qué te recuerdo? Pon el texto después de la hora.",
    ReminderProblem.TOO_LONG: (
        f"Demasiado largo: como mucho {MAX_TEXT_LENGTH} caracteres. "
        "Un recordatorio, no una carta. 📜"
    ),
    ReminderProblem.PAST: (
        "Esa hora ya ha pasado (o es dentro de menos de un minuto). "
        "Si es para otro año, escríbelo: <code>24/12/2027 10:00</code>."
    ),
    ReminderProblem.TOO_FAR: "Como mucho a un año vista. Para más, mejor un calendario. 📅",
    ReminderProblem.MEMBER_CAP: (
        f"Ya tienes {MAX_PER_MEMBER} recordatorios pendientes. Cancela alguno con /recordatorios."
    ),
    ReminderProblem.CHAT_CAP: (
        f"El grupo ya tiene {MAX_PER_CHAT} recordatorios pendientes. "
        "Esperad a que salga alguno o cancelad con /recordatorios."
    ),
    ReminderProblem.OPTED_OUT: (
        "Me pediste que te olvidara con /forget, así que no guardo nada tuyo, "
        "tampoco recordatorios."
    ),
}


def reminder_problem_text(problem: ReminderProblem) -> str:
    return _PROBLEMS[problem]


def when_text(due_at: datetime, tz: ZoneInfo, today: date) -> str:
    """``hoy a las 18:30``, ``mañana a las 10:00``, ``el 24/12 a las 18:00``."""
    local = due_at.astimezone(tz)
    clock = local.strftime("%H:%M")
    day = local.date()
    if day == today:
        return f"hoy a las {clock}"
    if (day - today).days == 1:
        return f"mañana a las {clock}"
    if day.year == today.year:
        return f"el {day:%d/%m} a las {clock}"
    return f"el {day:%d/%m/%Y} a las {clock}"


def reminder_created_text(reminder: Reminder, tz: ZoneInfo, today: date) -> str:
    return (
        f"⏰ Hecho. Te lo recuerdo {when_text(reminder.due_at, tz, today)}:\n"
        f"<i>{escape(reminder.text)}</i>"
    )


def reminder_list_text(
    reminders: Sequence[Reminder],
    names: Mapping[int, str],
    tz: ZoneInfo,
    today: date,
) -> str:
    if not reminders:
        return "⏰ No hay recordatorios pendientes en este grupo."
    lines = ["⏰ <b>Recordatorios pendientes</b>", ""]
    for index, reminder in enumerate(reminders, start=1):
        name = display_name(names.get(reminder.user_id, ""))
        lines.append(
            f"{index}. {when_text(reminder.due_at, tz, today)} — {name}: "
            f"<i>{escape(reminder.text)}</i>"
        )
    return "\n".join(lines)


def reminder_delivery_text(reminder: Reminder, name: str, *, late: bool) -> str:
    mention = f'<a href="tg://user?id={reminder.user_id}">{display_name(name)}</a>'
    suffix = " <i>(con retraso, perdón)</i>" if late else ""
    return f"⏰ {mention}, me pediste que te recordara:{suffix}\n{escape(reminder.text)}"
