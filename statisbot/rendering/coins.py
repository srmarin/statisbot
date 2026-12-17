"""Monedas texts. Pure: data in, HTML out."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from statisbot.domain.coins import DAILY_ALLOWANCE, DUEL_REWARD, Reason, Wallet
from statisbot.rendering.format import plural
from statisbot.rendering.titles import display_name

_REASONS: dict[Reason, str] = {
    Reason.WELCOME: "saldo de bienvenida",
    Reason.DAILY: "paga del día",
    Reason.QUEST: "misión completada",
    Reason.DUEL: "duelo ganado",
    Reason.TRIAL: "costas de un juicio",
    Reason.CONTEMPT: "desacato al tribunal",
    Reason.APPEAL: "apelación",
    Reason.BET: "apuesta",
    Reason.PAYOUT: "porra ganada",
    Reason.REFUND: "devolución",
    Reason.ANTE: "entrada a /sobrevive",
    Reason.SURVIVAL: "salir vivo de /sobrevive",
}
_MEDALS = ("🥇", "🥈", "🥉")


def coins(amount: int) -> str:
    return f"{amount} {plural(amount, 'moneda')}"


def wallet_text(
    wallet: Wallet,
    ranking: Sequence[tuple[int, int]],
    names: Mapping[int, str],
) -> str:
    lines = [f"🪙 Tienes <b>{coins(wallet.balance)}</b>."]
    if wallet.claimed_today:
        lines.append(f"Has fichado: +{DAILY_ALLOWANCE} de la paga de hoy. Vuelve mañana.")
    else:
        lines.append("La paga de hoy ya la has cobrado.")
    if wallet.movements:
        lines += ["", "<b>Últimos movimientos</b>"]
        lines += [f"{item.amount:+d} · {_REASONS[item.reason]}" for item in wallet.movements]
    lines += ["", "<b>Los ricos del grupo</b>"]
    for place, (user_id, balance) in enumerate(ranking):
        badge = _MEDALS[place] if place < len(_MEDALS) else f"{place + 1}."
        lines.append(f"{badge} {display_name(names.get(user_id, ''))}: {balance}")
    lines += [
        "",
        f"<i>Se ganan con /misiones, ganando el /duelo ({DUEL_REWARD}), los /juicio y las "
        "/porra. No valen para nada. Como las cripto.</i>",
    ]
    return "\n".join(lines)


def no_wallet_text() -> str:
    return (
        "No tienes cartera: pediste que no guarde tu progreso. "
        "Con /progreso on vuelves a jugar, salvo que usaras /forget."
    )
