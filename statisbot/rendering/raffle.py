"""/sorteo messages: one message with the bombo, the mode and the winner."""

from __future__ import annotations

import random
from collections.abc import Mapping, Sequence

from statisbot.domain.raffle import RAFFLE_WINDOW_DAYS, Entrant, RaffleMode
from statisbot.rendering.format import escape, plural

UNKNOWN_NAME = "alguien"

_SUSPENSE = (
    "🥁 Redoble de tambores...",
    "🎰 Girando el bombo...",
    "🤞 Que no me toque, que no me toque...",
    "🫣 Nadie respira...",
)


def _name(names: Mapping[int, str], user_id: int) -> str:
    return escape(names.get(user_id) or UNKNOWN_NAME)


def _mode_line(mode: RaffleMode) -> str:
    if mode is RaffleMode.CRUEL:
        return (
            "😈 <b>Modo cruel</b>: sorteo ponderado por inactividad. Una papeleta "
            f"más por cada día sin escribir en los últimos {RAFFLE_WINDOW_DAYS} días."
        )
    return "⚖️ Modo justo: todos con la misma probabilidad."


def raffle_text(
    entrants: Sequence[Entrant],
    winner: Entrant,
    names: Mapping[int, str],
    mode: RaffleMode,
    rng: random.Random,
    *,
    skipped: int = 0,
) -> str:
    if mode is RaffleMode.CRUEL:
        pool = ", ".join(
            f"{_name(names, e.user_id)} ({e.tickets} {plural(e.tickets, 'papeleta')})"
            for e in sorted(entrants, key=lambda e: (-e.tickets, e.user_id))
        )
    else:
        pool = ", ".join(_name(names, e.user_id) for e in entrants)
    lines = [
        "🎲 <b>Sorteo</b>",
        _mode_line(mode),
        "",
        f"En el bombo ({len(entrants)}): {pool}",
    ]
    if skipped:
        lines.append(
            f"<i>{skipped} {plural(skipped, 'mención', 'menciones')} fuera: "
            "no las conozco o no juegan.</i>"
        )
    lines.append("")
    if len(entrants) == 1:
        lines.append("🙃 Solo había una papeleta, así que no hay mucho misterio.")
    else:
        lines.append(rng.choice(_SUSPENSE))
    lines.append(f"🏆 Le toca a <b>{_name(names, winner.user_id)}</b>.")
    return "\n".join(lines)


def raffle_empty_text(*, explicit: bool) -> str:
    if explicit:
        return "🎲 Nadie de esa lista puede entrar en el sorteo."
    return (
        f"🎲 No hay nadie para el sorteo: nadie ha escrito en los últimos "
        f"{RAFFLE_WINDOW_DAYS} días. Prueba con <code>/sorteo @ana @bea</code>."
    )
