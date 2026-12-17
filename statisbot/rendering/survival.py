"""/sobrevive texts. Pure: data in, HTML out. Names are plain, never mentions."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum

from statisbot.domain.survival import (
    ANTE,
    MAX_PLAN,
    MAX_PLAYERS,
    MIN_PLAYERS,
    OPEN_FOR,
    Entry,
    Game,
    SurvivalProblem,
    SurvivalRecord,
)
from statisbot.rendering.coins import coins
from statisbot.rendering.format import escape, plural, utf16_length
from statisbot.rendering.titles import UNKNOWN_NAME

Names = Mapping[int, str]

# Room for each piece once escaped, in Telegram's units. A card is edited in
# place and cannot be split, so a full one must fit whatever people are called.
_NAME_ROOM = 60
_TITLE_ROOM = 200
_TEXT_ROOM = 2_400

_OPEN_MINUTES = int(OPEN_FOR.total_seconds() // 60)


class CancelReason(StrEnum):
    TOO_FEW = "too_few"
    LLM_FAILED = "llm_failed"
    STUCK = "stuck"


USAGE = (
    "🆘 <b>Cómo se juega a /sobrevive</b>\n\n"
    "<code>/sobrevive</code> y me invento un marrón mortal.\n"
    "<code>/sobrevive la cena de Navidad</code> si queréis elegir el tema.\n\n"
    f"Tenéis {_OPEN_MINUTES} minutos para responder a mi mensaje, aquí en el grupo, con vuestro "
    "plan. Luego cuento quién vive y quién no. "
    f"Entrar cuesta {coins(ANTE)} y los vivos se reparten el bote.\n\n"
    "<code>/sobrevive ranking</code>: quién sabe salir vivo.\n"
    "<code>/perfil</code>: a qué te dedicas, para que el marrón sea personal."
)


def _fit(text: str, room: int) -> str:
    """Escaped, on one line, and cut so it takes at most ``room``."""
    text = " ".join(text.split())
    if utf16_length(escape(text)) <= room:
        return escape(text)
    while text and utf16_length(escape(text)) >= room:
        text = text[:-1]
    return escape(text.rstrip()) + "…"


def _name(names: Names, user_id: int) -> str:
    return _fit(names.get(user_id, ""), _NAME_ROOM) or UNKNOWN_NAME


def _who(entries: Sequence[Entry], names: Names) -> str:
    return ", ".join(_name(names, entry.user_id) for entry in entries)


def _title(game: Game) -> str:
    return _fit(game.scenario.title, _TITLE_ROOM)


def _time_left(closes_at: datetime, now: datetime) -> str:
    seconds = (closes_at - now).total_seconds()
    if seconds <= 0:
        return "Se acabó el tiempo"
    if seconds < 60:
        return "Queda menos de un minuto"
    minutes = math.ceil(seconds / 60)
    return f"{plural(minutes, 'Queda', 'Quedan')} {minutes} min"


def game_card(game: Game, names: Names, *, now: datetime) -> str:
    """The open card. Edited whenever somebody joins."""
    count = len(game.entries)
    if not count:
        inside = f"👥 Nadie todavía. Hacen falta {MIN_PLAYERS}."
    else:
        note = ""
        if count >= MAX_PLAYERS:
            note = ", lleno"
        elif count < MIN_PLAYERS:
            note = f", hacen falta {MIN_PLAYERS}"
        inside = f"👥 Dentro ({count}{note}): {_who(game.entries, names)}"
    return "\n".join(
        [
            f"🆘 <b>{_title(game)}</b>",
            "",
            _fit(game.scenario.text, _TEXT_ROOM),
            "",
            "👉 <b>Responde a este mensaje</b>, aquí en el grupo, con tu plan para salir vivo "
            f"(máximo {MAX_PLAN} letras). Si respondes otra vez, cuenta lo último.",
            f"🎟 Entrar cuesta {coins(ANTE)}; si no te llega, juegas gratis. "
            "Los vivos se reparten el bote.",
            "",
            f"⏳ {_time_left(game.closes_at, now)} · 💰 Bote: {coins(game.pot)}",
            inside,
        ]
    )


def judging_card(game: Game, names: Names) -> str:
    return "\n".join(
        [
            f"🔒 <b>{_title(game)}</b>",
            "",
            _fit(game.scenario.text, _TEXT_ROOM),
            "",
            "🎲 No se admiten más planes. Contando cadáveres…",
            f"👥 Dentro ({len(game.entries)}): {_who(game.entries, names)}",
            f"💰 Bote: {coins(game.pot)}",
        ]
    )


def result_text(game: Game, names: Names) -> str:
    """May exceed one message. Each person takes one line, so a split never
    parts a name from its story."""
    alive = [entry for entry in game.entries if entry.survived]
    lines = [f"🎬 <b>{_title(game)}: el desenlace</b>"]
    for entry in game.entries:
        icon = "🟢" if entry.survived else "☠️"
        line = f"{icon} <b>{_name(names, entry.user_id)}</b>"
        if entry.fate:
            line += f": {escape(entry.fate)}"
        lines += ["", line]

    lines.append("")
    if game.epilogue:
        lines += [f"<i>{escape(game.epilogue)}</i>", ""]
    lines.append(_tally(len(alive), len(game.entries)))
    for entry in game.entries:
        if entry.best:
            irony = "" if entry.survived else ". Para lo que le ha servido…"
            lines.append(f"🧠 Mejor plan: <b>{_name(names, entry.user_id)}</b>{irony}")
    lines.append(_money(game, alive, names))
    return "\n".join(lines)


def _tally(alive: int, total: int) -> str:
    if not alive:
        return "⚰️ <b>No queda nadie vivo.</b>"
    if alive == total:
        return "🍾 <b>Os habéis salvado todos.</b> Me estaré ablandando."
    return f"📋 <b>{plural(alive, 'Sobrevive', 'Sobreviven')} {alive} de {total}.</b>"


def _money(game: Game, alive: Sequence[Entry], names: Names) -> str:
    if not game.pot:
        return "💰 Sin bote: nadie ha puesto una moneda. Se jugaba por el honor."
    paid = [entry for entry in alive if entry.payout]
    if not paid:
        why = "Los vivos jugaban gratis" if alive else "Los muertos no cobran"
        return f"💰 {why}: la casa se queda {coins(game.pot)}."
    shares = " · ".join(f"{_name(names, entry.user_id)} +{entry.payout}" for entry in paid)
    line = f"💰 Bote de {coins(game.pot)}: {shares}"
    if free := [entry for entry in alive if not entry.payout]:
        line += f"\n🎟 Gratis se vive, pero no se cobra: {_who(free, names)}"
    return line


_CANCELLED: dict[CancelReason, str] = {
    CancelReason.TOO_FEW: (
        f"Hacían falta {MIN_PLAYERS} valientes y no los ha habido. El marrón se queda sin resolver, "
        "como todos."
    ),
    CancelReason.LLM_FAILED: (
        "La IA ha fallado y no hay quien cuente el final. Un admin puede ver por qué con /logs."
    ),
    CancelReason.STUCK: "Me quedé colgado a mitad del recuento y no hay final que contar.",
}


def cancelled_text(game: Game, reason: CancelReason) -> str:
    text = f"🚫 <b>{_title(game)}: cancelado</b>\n\n{_CANCELLED[reason]}"
    if game.entries:
        text += "\n💰 Quien pagó la entrada recupera sus monedas."
    return text


_PROBLEMS: dict[SurvivalProblem, str] = {
    SurvivalProblem.NO_LLM: "🆘 Sin IA configurada no hay marrones. Disfrutad de la calma.",
    SurvivalProblem.NO_BUDGET: (
        "🆘 Se acabó el presupuesto de juegos de este mes. Habéis sobrevivido todos, de momento."
    ),
    SurvivalProblem.LLM_DOWN: (
        "🆘 Hoy no me sale ningún marrón: ha fallado la IA. Probad otra vez; si sigue igual, un "
        "admin puede ver por qué con /logs."
    ),
}


def problem_text(problem: SurvivalProblem) -> str:
    return _PROBLEMS[problem]


def records_text(records: Sequence[SurvivalRecord], names: Names) -> str:
    if not records:
        return "🆘 Todavía no ha muerto nadie. Arregladlo con /sobrevive."
    lines = ["🆘 <b>Supervivientes</b>", "🟢 vivo · ☠️ muerto · 🧠 mejor plan", ""]
    lines += [
        f"<b>{_name(names, record.user_id)}</b>: 🟢 {record.survived} · ☠️ {record.died} · "
        f"🧠 {record.best}"
        for record in records
    ]
    return "\n".join(lines)
