"""Weekly titles and the jokes opt-in. Pure functions: stored titles in, HTML out."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import timedelta

from statisbot.domain.titles import StoredTitle, Title
from statisbot.rendering.format import escape, format_date_range, plural

UNKNOWN_NAME = "alguien"


def _messages(count: int) -> str:
    return f"{count} {plural(count, 'mensaje')}"


def _ghost(count: int) -> str:
    return "ni un mensaje" if count == 0 else f"solo {_messages(count)}"


_TITLES: dict[Title, tuple[str, str, Callable[[int], str]]] = {
    Title.BUHO: ("🦉", "El Búho", lambda n: f"{_messages(n)} de madrugada"),
    Title.NOTARIO: ("📜", "El Notario", _messages),
    Title.RELOJERO: ("🕰️", "El Relojero", lambda n: f"{_messages(n)} pasadas las 23:00"),
    Title.PEGAMENTO: (
        "🧲",
        "El Pegamento",
        lambda n: f"{n} {plural(n, 'respuesta')} {plural(n, 'recibida')}",
    ),
    Title.FANTASMA: ("👻", "El Fantasma", _ghost),
}


def display_name(name: str) -> str:
    """Escaped, single-line name, with a fallback for a forgotten member.

    Collapsing whitespace keeps the report one element per line, which is what
    lets ``split_message`` cut it safely.
    """
    flat = " ".join(name.split())
    return escape(flat) if flat else UNKNOWN_NAME


def title_line(title: StoredTitle) -> str:
    icon, label, describe = _TITLES[title.title]
    return f"{icon} <b>{label}</b>: {display_name(title.name)} — {describe(title.value)}"


def titles_section(titles: Sequence[StoredTitle]) -> str | None:
    """The block the weekly report appends, or ``None`` with nothing to award."""
    if not titles:
        return None
    return "\n".join(["🏷️ <b>Apodos de la semana</b>", *(title_line(item) for item in titles)])


def titles_report(titles: Sequence[StoredTitle]) -> str:
    if not titles:
        return (
            "🏷️ <b>Apodos</b>\n\n"
            "Todavía no hay apodos. Se reparten cada lunes con el resumen semanal."
        )
    start = titles[0].week_start
    return "\n".join(
        [
            "🏷️ <b>Apodos de la semana</b>",
            f"📅 <b>{format_date_range(start, start + timedelta(days=6))}</b>",
            "",
            *(title_line(item) for item in titles),
            "",
            "Se renuevan cada lunes. Nadie repite apodo en la misma semana.",
        ]
    )


def jokes_text(enabled: bool) -> str:
    state = "activadas" if enabled else "desactivadas"
    action = "Usa /bromas off para quedarte fuera." if enabled else "Usa /bromas on si te apuntas."
    return (
        "🃏 <b>Bromas</b>\n\n"
        f"Ahora mismo las tienes {state}.\n\n"
        "Con las bromas activadas puedo nombrarte en apodos con guasa, como "
        "El Fantasma cuando desapareces una semana, avisar con cariño si llevas "
        "un monólogo (cinco mensajes seguidos sin que nadie conteste) y sacarte "
        "en el roast del informe semanal. Siempre en el grupo, nunca por privado, "
        "y con tu nombre, sin mencionarte.\n\n"
        "Los juicios (/juicio) son aparte: te pueden juzgar mientras no uses "
        "/bromas off.\n\n"
        f"{action}"
    )


def jokes_on_text() -> str:
    return "🃏 Bromas activadas. Desaparecer una semana ya tiene consecuencias. 👻"


def jokes_off_text() -> str:
    return (
        "🃏 Bromas desactivadas. No volveré a nombrarte en un apodo de broma, "
        "ni en un aviso de monólogo, ni en el roast, y no te podrán llevar a juicio."
    )


def jokes_forgotten_text() -> str:
    return "Has pedido que no guarde nada tuyo con /forget. Las bromas también están desactivadas."
