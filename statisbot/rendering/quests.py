"""Quest rendering. Pure functions: stored assignments and progress in, HTML out."""

from __future__ import annotations

from collections.abc import Sequence

from statisbot.domain.quests import (
    EARLY_HOURS,
    MONOLOGUE_RUN,
    QuestBoard,
    QuestKind,
    QuestLine,
)
from statisbot.rendering.format import escape, format_date_range, plural

HEADER = "🎯 <b>Tus misiones de la semana</b>"
PROGRESS_WIDTH = 6


def quest_title(kind: QuestKind) -> str:
    return {
        QuestKind.EARLY_BIRD: "🌅 Madrugador",
        QuestKind.THREE_PEOPLE: "💬 Tres personas",
        QuestKind.STICKER: "🎨 Pegatina",
        QuestKind.NO_MONOLOGUE: "🎙️ Sin monólogos",
        QuestKind.FOUR_DAYS: "📆 Cuatro días",
        QuestKind.GET_REPLIES: "📣 Que te respondan",
        QuestKind.PHOTO: "📸 Foto",
    }[kind]


def quest_description(kind: QuestKind, target: int) -> str:
    first, last = min(EARLY_HOURS), max(EARLY_HOURS) + 1
    return {
        QuestKind.EARLY_BIRD: f"escribe algo entre las {first}:00 y las {last}:00",
        QuestKind.THREE_PEOPLE: f"responde a {target} personas distintas",
        QuestKind.STICKER: "manda un sticker",
        QuestKind.NO_MONOLOGUE: (
            f"habla {target} días sin soltar un monólogo "
            f"({MONOLOGUE_RUN} mensajes seguidos sin que nadie más diga nada)"
        ),
        QuestKind.FOUR_DAYS: f"escribe {target} días distintos",
        QuestKind.GET_REPLIES: f"consigue que te respondan {target} personas distintas",
        QuestKind.PHOTO: "comparte una foto o un vídeo",
    }[kind]


def _bar(current: int, target: int) -> str:
    filled = PROGRESS_WIDTH if target <= 0 else round(current / target * PROGRESS_WIDTH)
    return "▰" * filled + "▱" * (PROGRESS_WIDTH - filled)


def _quest_lines(line: QuestLine) -> list[str]:
    assignment, progress = line.assignment, line.progress
    kind = assignment.quest
    head = f"<b>{quest_title(kind)}</b>: {quest_description(kind, assignment.target)}"
    if assignment.completed:
        return [f"✅ {head}", "   ¡Completada!"]
    if progress.failed:
        reason = (
            "se te escapó un monólogo esta semana"
            if kind is QuestKind.NO_MONOLOGUE
            else "ya no da tiempo"
        )
        return [f"❌ {head}", f"   {_bar(progress.current, progress.target)} — {reason}"]
    note = ""
    if kind is QuestKind.NO_MONOLOGUE and progress.current >= progress.target:
        note = " — se da por buena el lunes si no hay monólogo"
    return [
        f"⏳ {head}",
        f"   {_bar(progress.current, progress.target)} {progress.current}/{progress.target}{note}",
    ]


def quest_board_text(board: QuestBoard) -> str:
    lines = [HEADER, f"📅 <b>{format_date_range(board.week_start, board.week_end)}</b>"]
    if not board.lines:
        lines += ["", "Esta semana no tienes misiones."]
        return "\n".join(lines)

    for line in board.lines:
        lines += ["", *_quest_lines(line)]

    total = len(board.lines)
    lines += [
        "",
        f"Llevas <b>{board.completed} de {total}</b> {plural(total, 'misión', 'misiones')}.",
    ]
    if board.reward_earned:
        lines.append(
            f"🏅 Recompensa apuntada: {board.reward_earned} "
            f"{plural(board.reward_earned, 'punto')}. Aún no hay monedas en las que "
            "canjearla; queda guardada para cuando las haya."
        )
    lines += [
        "",
        "<i>Cuenta la variedad, no el volumen: más mensajes o más respuestas a la misma "
        "persona no suman, y responderte a ti mismo tampoco. Solo miro quién escribe, "
        "cuándo, qué tipo de mensaje y a quién responde; nunca el texto. "
        "Cada misión se premia una sola vez y el lunes salen tres nuevas.</i>",
    ]
    return "\n".join(lines)


def quests_progression_off_text() -> str:
    return (
        "Tienes el progreso desactivado en este chat, así que no tienes misiones. "
        "Usa /progreso on si quieres volver."
    )


def edition_quests_block(
    *,
    members: int,
    completed_last_week: int,
    champions: Sequence[str],
) -> str | None:
    """Monday evening note. ``None`` when there is nothing to say."""
    if not members and not completed_last_week:
        return None
    lines = ["🎯 <b>Misiones</b>"]
    if completed_last_week:
        lines.append(
            f"La semana pasada se completaron {completed_last_week} "
            f"{plural(completed_last_week, 'misión', 'misiones')}."
        )
        if champions:
            names = ", ".join(f"<b>{escape(name)}</b>" for name in champions)
            lines.append(f"Las hicieron todas: {names}. 🏅")
    if members:
        lines.append(
            f"{members} {plural(members, 'persona tiene', 'personas tienen')} "
            "tres misiones nuevas. Míralas con /misiones."
        )
    else:
        lines.append("Pide las tuyas con /misiones.")
    return "\n".join(lines)
