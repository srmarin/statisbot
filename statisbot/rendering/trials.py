"""/juicio texts. Pure: data in, HTML out. The ruling is escaped like any input."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from statisbot.domain.trials import (
    APPEAL_VOTE,
    APPEAL_VOTES_TO_CLOSE,
    ClosedAppeal,
    CourtRecord,
    JudgedTrial,
    Refusal,
    Tally,
    Trial,
    TrialStatus,
)
from statisbot.rendering.coins import coins
from statisbot.rendering.format import escape, plural
from statisbot.rendering.titles import display_name

Names = Mapping[int, str]


def _name(names: Names, user_id: int) -> str:
    return f"<b>{display_name(names.get(user_id, ''))}</b>"


def deliberating_text() -> str:
    return "⚖️ El tribunal se retira a deliberar…"


def verdict_text(trial: Trial, names: Names, judged: JudgedTrial | None = None) -> str:
    """``judged`` adds the fines, which only the fresh ruling announces."""
    lines = [
        f"⚖️ <b>SENTENCIA n.º {trial.id}</b>",
        f"📂 {escape(trial.topic)}",
        "",
        f"🏆 Gana: {_name(names, trial.winner_user_id)}",
        f"🤡 Pierde: {_name(names, trial.loser_user_id)}",
        "",
        f"📜 {escape(trial.ruling)}",
    ]
    if trial.fallacy:
        lines += ["", f"🧠 <b>Cuñadez del día:</b> {escape(trial.fallacy)}"]
    if trial.sentence:
        lines += ["", f"🔨 <b>Condena:</b> {escape(trial.sentence)}"]
    if judged is not None:
        if trial.stake:
            lines += [
                "",
                f"💰 Costas: {_name(names, trial.loser_user_id)} paga {coins(trial.stake)} a "
                f"{_name(names, trial.winner_user_id)}.",
            ]
        if judged.contempt_user_id is not None:
            fine = f", multa de {coins(judged.contempt_fine)}" if judged.contempt_fine else ""
            lines.append(
                f"🚨 Desacato: {_name(names, judged.contempt_user_id)} ha intentado "
                f"manipular al tribunal{fine}."
            )
    return "\n".join(lines)


def appeal_text(trial: Trial, names: Names, tally: Tally) -> str:
    minutes = int(APPEAL_VOTE.total_seconds() // 60)
    return (
        f"{verdict_text(trial, names)}\n\n"
        f"📣 <b>{display_name(names.get(trial.loser_user_id, ''))} apela.</b> Vota el jurado "
        f"popular: {minutes} minutos o {APPEAL_VOTES_TO_CLOSE} votos iguales. "
        "Las partes no votan y el empate confirma la sentencia.\n"
        f"👨‍⚖️ Confirmar: {tally.uphold} · 🔄 Anular: {tally.overturn}"
    )


def closed_appeal_text(closed: ClosedAppeal, names: Names) -> str:
    trial, tally = closed.trial, closed.tally
    score = f"({tally.uphold} a favor de confirmar, {tally.overturn} de anular)"
    winner, loser = _name(names, trial.winner_user_id), _name(names, trial.loser_user_id)
    if trial.status is TrialStatus.OVERTURNED:
        text = (
            f"🔄 <b>Sentencia n.º {trial.id} ANULADA</b> {score}\n\n"
            f"El pueblo ha hablado: gana {winner} y pierde {loser}."
        )
        if closed.moved:
            text += f" {loser} devuelve las costas y paga las suyas: {coins(closed.moved)}."
        return text
    text = (
        f"👨‍⚖️ <b>Sentencia n.º {trial.id} CONFIRMADA</b> {score}\n\n"
        f"{loser} pierde dos veces el mismo juicio."
    )
    if closed.moved:
        text += f" Por hacernos perder el tiempo, {coins(closed.moved)} más para {winner}."
    return text


def settled_text(trial: Trial, names: Names) -> str:
    """The original message once nothing can be pressed any more."""
    if trial.status is TrialStatus.OVERTURNED:
        # The ruling argues for who won at first, so it must not be reprinted
        # under the swapped names.
        return (
            f"⚖️ <s>SENTENCIA n.º {trial.id}</s>\n📂 {escape(trial.topic)}\n\n"
            f"🔄 Anulada en apelación. Gana {_name(names, trial.winner_user_id)}."
        )
    note = "\n\n👨‍⚖️ Confirmada en apelación." if trial.status is TrialStatus.UPHELD else ""
    return verdict_text(trial, names) + note


_REFUSALS: dict[Refusal, str] = {
    Refusal.NO_JUDGE: "⚖️ El juzgado está cerrado: no hay IA configurada.",
    Refusal.NO_QUARREL: (
        "⚖️ Aquí no hay bronca que juzgar. Necesito al menos a dos personas discutiendo en las "
        "últimas dos horas, o que respondas con /juicio a un mensaje de la discusión."
    ),
    Refusal.PARTY_ABSENT: (
        "⚖️ No puedo juzgar a quien no ha abierto la boca en esta discusión (o tiene /bromas off)."
    ),
    Refusal.NO_CASE: "⚖️ No ha lugar. Esto no llega ni a discusión. Esforzaos más.",
    Refusal.JUDGE_FAILED: (
        "⚖️ El juez ha vuelto del bar y no ha dicho nada coherente. Probad otra vez."
    ),
    Refusal.NO_BUDGET: (
        "⚖️ Se acabó el presupuesto de juicios de este mes. La justicia gratuita era mentira."
    ),
    Refusal.JUDGE_DOWN: (
        "⚖️ El juez no contesta: ha fallado la IA. Un admin puede ver por qué con /logs."
    ),
}


def refusal_text(refusal: Refusal) -> str:
    return _REFUSALS[refusal]


def too_many_parties_text() -> str:
    return "⚖️ Los juicios son de dos en dos. Nombra como mucho a dos personas."


def court_busy_text() -> str:
    return "⚖️ Un juicio cada vez. Dale un minuto al tribunal."


def unknown_party_text() -> str:
    return "⚖️ No sé quién es ese. Prueba con su @usuario."


def opted_out_text() -> str:
    return "Pediste que no guarde tus datos, así que no puedes participar."


def records_text(records: Sequence[CourtRecord], names: Names) -> str:
    if not records:
        return "⚖️ Todavía no hay juicios. En la próxima bronca, usa /juicio."
    lines = ["⚖️ <b>Historial judicial</b>", ""]
    for record in records:
        total = record.wins + record.losses
        lines.append(
            f"{_name(names, record.user_id)}: {record.wins} "
            f"{plural(record.wins, 'ganado')}, {record.losses} "
            f"{plural(record.losses, 'perdido')} ({round(100 * record.wins / total)} %)"
        )
    return "\n".join(lines)
