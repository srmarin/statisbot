"""Duel rendering. Pure functions: stored weeks and scores in, HTML out."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from statisbot.domain.duels import DuelBoard, DuelEntry, DuelOutcome, DuelScore, DuelWeek
from statisbot.domain.scoring import DuelRules
from statisbot.rendering.format import escape, format_date_range, plural

HEADER = "⚔️ <b>Duelos de la semana</b>"


def _name(names: Mapping[int, str], user_id: int | None) -> str:
    if user_id is None:
        return "alguien que se fue"
    return f"<b>{escape(names.get(user_id, 'alguien'))}</b>"


def _how_it_scores(rules: DuelRules) -> str:
    return (
        "<i>Puntúa conversar: "
        f"{rules.reply_given_points} por respuesta que das, "
        f"{rules.reply_received_points} por respuesta que recibes (más si llega rápido), "
        f"{rules.active_day_points} por día activo y {rules.streak_points} por cada día "
        f"de racha, con un tope de {rules.daily_cap} puntos por día. "
        "Mandar más mensajes no suma.</i>"
    )


def _result_line(match: Sequence[DuelEntry], names: Mapping[int, str]) -> str:
    first = match[0]
    score = first.score.total if first.score is not None else 0
    if first.outcome is DuelOutcome.BYE:
        return f"🛋️ {_name(names, first.user_id)} descansó"
    if len(match) == 1:
        return f"🏳️ {_name(names, first.user_id)} se quedó sin rival ({score})"
    second = match[1]
    rival_score = second.score.total if second.score is not None else 0
    if first.outcome is DuelOutcome.TIE:
        return (
            f"🤝 {_name(names, first.user_id)} {score} - {rival_score} "
            f"{_name(names, second.user_id)} (empate)"
        )
    winner, loser = (first, second) if first.outcome is DuelOutcome.WIN else (second, first)
    winner_score = winner.score.total if winner.score is not None else 0
    loser_score = loser.score.total if loser.score is not None else 0
    return (
        f"👑 {_name(names, winner.user_id)} {winner_score} - {loser_score} "
        f"{_name(names, loser.user_id)}"
    )


def _pairing_line(
    match: Sequence[DuelEntry],
    names: Mapping[int, str],
    live: Mapping[int, DuelScore] | None = None,
) -> str:
    first = match[0]
    if first.is_bye:
        return f"🛋️ {_name(names, first.user_id)} descansa esta semana"
    rival_id = match[1].user_id if len(match) > 1 else None
    if live is None:
        return f"⚔️ {_name(names, first.user_id)} vs {_name(names, rival_id)}"
    score = live.get(first.user_id, DuelScore()).total
    rival = live.get(rival_id, DuelScore()).total if rival_id is not None else 0
    return f"⚔️ {_name(names, first.user_id)} {score} - {rival} {_name(names, rival_id)}"


def duel_announcement(
    current: DuelWeek | None,
    previous: DuelWeek | None,
    names: Mapping[int, str],
) -> str:
    """Monday post: last week's results (if settled) and this week's pairings."""
    has_results = previous is not None and bool(previous.entries)
    has_pairings = current is not None and bool(current.entries)
    if not has_results and not has_pairings:
        return ""

    lines = [HEADER]
    if current is not None:
        lines.append(f"📅 <b>{format_date_range(current.week_start, current.week_end)}</b>")

    if previous is not None and has_results:
        lines += ["", "<b>Resultados de la semana pasada</b>"]
        lines += [_result_line(match, names) for match in previous.matches()]
        if previous.crowned:
            lines.append("La corona dura hasta el lunes que viene. 👑")

    if current is not None and has_pairings:
        lines += ["", "<b>Duelos de esta semana</b>"]
        lines += [_pairing_line(match, names) for match in current.matches()]
        lines += ["", "Usa /duelo para ver el marcador y de dónde sale cada punto."]
    else:
        lines += ["", "Esta semana no hay duelos: hacen falta dos personas activas."]
    return "\n".join(lines)


def _breakdown(
    user_id: int,
    score: DuelScore,
    names: Mapping[int, str],
) -> list[str]:
    lines = [
        f"{_name(names, user_id)} — {score.total} {plural(score.total, 'punto')}",
        f"• Respuestas dadas: {score.replies_given} → +{score.given_points}",
        f"• Respuestas recibidas: {score.replies_received} → +{score.received_points}",
        f"• Rapidez de las respuestas recibidas: +{score.speed_points}",
        f"• Días activos: {score.active_days} → +{score.active_points}",
        f"• Racha: {score.streak_days} {plural(score.streak_days, 'día')} seguidos → "
        f"+{score.streak_points}",
    ]
    if score.capped_points:
        lines.append(f"• Tope diario: -{score.capped_points}")
    return lines


def duel_board_text(board: DuelBoard, viewer_id: int) -> str:
    lines = [HEADER, f"📅 <b>{format_date_range(board.week_start, board.week_end)}</b>"]

    if board.crowned:
        crowns = ", ".join(_name(board.names, user_id) for user_id in board.crowned)
        lines += ["", f"👑 Coronas vigentes: {crowns}"]

    week = board.week
    if week is None or not week.entries:
        lines += [
            "",
            "Esta semana no hay duelos. Los emparejamientos salen los lunes, entre "
            "quienes han hablado en las dos últimas semanas.",
        ]
        return "\n".join(lines)

    mine = week.entry_for(viewer_id)
    lines.append("")
    if mine is None:
        lines.append(
            "No estás en ningún duelo esta semana. Habla en el grupo y entrarás el lunes que viene."
        )
    elif mine.is_bye:
        lines.append("Esta semana descansas: éramos impares y te ha tocado el bye. 🛋️")
    else:
        rival_id = next(
            (
                entry.user_id
                for entry in week.entries
                if entry.match_no == mine.match_no and entry.user_id != viewer_id
            ),
            None,
        )
        lines.append(f"<b>Tu duelo</b>, hasta el {board.through.strftime('%d/%m')}:")
        lines += _breakdown(viewer_id, board.live.get(viewer_id, DuelScore()), board.names)
        if rival_id is None:
            lines += ["", "Tu rival ha dejado el juego, así que este duelo no da corona."]
        else:
            lines.append("")
            lines += _breakdown(rival_id, board.live.get(rival_id, DuelScore()), board.names)

    lines += ["", "<b>Todos los duelos</b>"]
    lines += [_pairing_line(match, board.names, board.live) for match in week.matches()]
    lines += ["", _how_it_scores(board.rules)]
    return "\n".join(lines)


def duel_progression_off_text() -> str:
    return (
        "Tienes el progreso desactivado en este chat, así que no entras en los duelos. "
        "Usa /progreso on si quieres volver."
    )
