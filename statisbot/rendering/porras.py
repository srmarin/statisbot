"""/porra texts. Pure: data in, HTML out. Names are plain, never mentions."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from zoneinfo import ZoneInfo

from statisbot.domain.porras import (
    VOID,
    BetResult,
    Porra,
    PorraProblem,
    PorraStatus,
    votes_needed,
)
from statisbot.rendering.coins import coins
from statisbot.rendering.format import escape
from statisbot.rendering.quedadas import when_text
from statisbot.rendering.titles import display_name

Names = Mapping[int, str]


def _sides(porra: Porra, names: Names) -> list[str]:
    lines = []
    for index, option in enumerate(porra.options):
        bets = porra.on(index)
        total = sum(bet.stake for bet in bets)
        line = f"<b>{escape(option)}</b>"
        if bets:
            who = ", ".join(
                f"{display_name(names.get(bet.user_id, ''))} ({bet.stake})" for bet in bets
            )
            line += f" · {total} 🪙 · paga x{porra.pot / total:.2f}\n   {who}"
        else:
            line += " · nadie todavía"
        lines.append(line)
    return lines


def porra_text(porra: Porra, names: Names, *, tz: ZoneInfo) -> str:
    """The card, whatever the state."""
    question = escape(porra.question)
    if porra.status is PorraStatus.OPEN:
        head = [
            f"🎰 <b>PORRA n.º {porra.id}</b>",
            question,
            f"⏳ Se apuesta hasta el {when_text(porra.closes_at, tz)}",
        ]
        return "\n".join([*head, "", *_sides(porra, names), "", f"Bote: {coins(porra.pot)}"])
    if porra.status is PorraStatus.VOTING:
        votes = Counter((porra.votes or {}).values())
        needed = votes_needed(len(porra.bets))
        tally = [f"{escape(option)}: {votes[i]}" for i, option in enumerate(porra.options)]
        return "\n".join(
            [
                f"🔒 <b>PORRA n.º {porra.id}: no va más</b>",
                question,
                "",
                *_sides(porra, names),
                "",
                f"Bote: {coins(porra.pot)}",
                "",
                f"<b>¿Qué ha pasado?</b> Votad cuando se sepa. Hacen falta {needed} votos y "
                "que al menos uno sea de alguien que no gane con ese resultado.",
                " · ".join([*tally, f"Anular: {votes[VOID]}"]),
            ]
        )
    return result_text(porra, names)


def result_text(porra: Porra, names: Names) -> str:
    head = f"<b>PORRA n.º {porra.id}</b>\n{escape(porra.question)}\n\n"
    if porra.status is PorraStatus.CANCELLED or porra.winning_option is None:
        refund = " Cada uno recupera lo suyo." if porra.bets else ""
        return f"🚫 {head}Anulada.{refund}"
    result = f"🏁 {head}Resultado: <b>{escape(porra.options[porra.winning_option])}</b>\n"
    winners = porra.on(porra.winning_option)
    if not winners:
        return f"{result}No lo ha visto venir nadie. Se devuelve todo."
    lines = [
        f"🤑 {display_name(names.get(bet.user_id, ''))}: cobra {bet.payout or 0} "
        f"(+{(bet.payout or 0) - bet.stake})"
        for bet in winners
    ]
    lines += [
        f"💸 {display_name(names.get(bet.user_id, ''))}: pierde {bet.stake}"
        for bet in porra.bets
        if bet.option_no != porra.winning_option
    ]
    return result + "\n".join(lines)


def moved_text(porra: Porra) -> str:
    """What stays on an old card when the news goes in a new message."""
    state = "no va más" if porra.active else "cerrada"
    return f"🎰 <b>PORRA n.º {porra.id}: {state}</b>\n{escape(porra.question)}\n\nSigue abajo 👇"


def usage_text() -> str:
    return (
        "🎰 <b>Cómo montar una porra</b>\n\n"
        "Escríbelo como te salga:\n"
        "<code>/porra a que Luis no acaba El Irlandés antes del domingo</code>\n"
        "O responde con /porra a la fantasmada de alguien.\n\n"
        "Con hora y opciones exactas:\n"
        "<code>/porra 2h ¿Quién gana? | Madrid | Barça | Empate</code>\n"
        "<code>/porra 24/12 22:00 ¿Llega tarde Ana a la cena?</code>\n\n"
        "/porra a secas enseña las que hay en marcha."
    )


_PROBLEMS: dict[PorraProblem, str] = {
    PorraProblem.USAGE: "No he sacado una porra de ahí.",
    PorraProblem.PAST: "Esa hora ya ha pasado. Se apuesta sobre el futuro.",
    PorraProblem.TOO_FAR: "Eso queda muy lejos: como mucho a 60 días vista.",
    PorraProblem.BAD_OPTIONS: "Necesito entre 2 y 4 opciones distintas, de 30 letras como mucho.",
    PorraProblem.TOO_LONG: "Muy largo. Resume la pregunta en 200 letras.",
    PorraProblem.NOT_A_BET: "Sobre eso no abro apuestas.",
}


def problem_text(problem: PorraProblem) -> str:
    return f"{_PROBLEMS[problem]}\n\n{usage_text()}"


def too_many_open_text() -> str:
    return "Ya hay demasiadas porras en marcha. Primero resolved alguna; /porra las enseña."


def busy_text() -> str:
    return "Espera, que estoy apuntando otra porra."


def thinking_text() -> str:
    return "🎰 Echando cuentas…"


def bet_alert(result: BetResult, riding: int, option: str = "") -> str:
    return {
        BetResult.PLACED: f"Llevas {coins(riding)} a «{option}». Suerte.",
        BetResult.CLOSED: "Ya no se admiten apuestas.",
        BetResult.OTHER_SIDE: "Ya has apostado a otra opción. No se cambia de chaqueta.",
        BetResult.BROKE: "No te llega. Cobra la paga del día con /monedas.",
        BetResult.NO_WALLET: "Pediste que no guarde tu progreso, así que no puedes apostar.",
    }[result]


def not_voting_alert() -> str:
    return "Esta porra ya está resuelta."


def voted_alert() -> str:
    return "Voto apuntado. Puedes cambiarlo."


def not_yours_alert() -> str:
    return "Solo puede quien montó la porra (o un admin)."


def cannot_cancel_alert() -> str:
    return "Quien la montó solo puede anularla si no ha apostado nadie más. Después, solo un admin."
