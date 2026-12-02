"""Streak messages: the /rachas table and the 21:00 edition block."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, timedelta

from statisbot.domain.streaks import MIN_STREAK, Nudge, Streak
from statisbot.rendering.format import escape, format_date, plural

UNKNOWN_NAME = "alguien"


def _name(names: Mapping[int, str], user_id: int) -> str:
    return escape(names.get(user_id) or UNKNOWN_NAME)


def _days(count: int) -> str:
    return f"{count} {plural(count, 'día')}"


def _last_day(day: date | None, today: date) -> str:
    if day is None:
        return "nunca"
    if day == today:
        return "hoy"
    if day == today - timedelta(days=1):
        return "ayer"
    return format_date(day)


def streaks_text(
    streaks: Sequence[Streak],
    names: Mapping[int, str],
    today: date,
    *,
    caller_opted_out: bool = False,
) -> str:
    """The /rachas table: current streak with a flame, best and last day."""
    lines = ["🔥 <b>Rachas</b>", ""]
    if not streaks:
        lines.append("Todavía no hay rachas. Escribid unos días seguidos y ya veremos.")
    for streak in streaks:
        marker = f"🔥 <b>{streak.current}</b>" if streak.current else "💤 0"
        risk = " ⏳" if streak.current and not streak.active_today else ""
        lines.append(
            f"{marker}{risk} {_name(names, streak.user_id)} · récord {streak.best} · "
            f"último día: {_last_day(streak.last_active, today)}"
        )
    if streaks:
        lines += [
            "",
            "<i>Una racha sigue viva hasta medianoche: ⏳ es que hoy aún no ha escrito.</i>",
        ]
    if caller_opted_out:
        lines += ["", "Tienes el progreso desactivado en este chat. Actívalo con /progreso on."]
    return "\n".join(lines)


def edition_streaks_block(
    leaders: Sequence[Streak],
    nudges: Sequence[Nudge],
    names: Mapping[int, str],
) -> str | None:
    """Short evening block: the longest live streaks plus one gentle nudge."""
    lines: list[str] = []
    alive = [streak for streak in leaders if streak.current >= MIN_STREAK]
    if alive:
        ranking = ", ".join(f"{_name(names, streak.user_id)} {streak.current}" for streak in alive)
        lines.append(f"🔥 <b>Rachas:</b> {ranking}")

    at_risk = [nudge for nudge in nudges if not nudge.broken]
    broken = [nudge for nudge in nudges if nudge.broken]
    if at_risk:
        who = _join_names([_name(names, nudge.user_id) for nudge in at_risk])
        if len(at_risk) == 1:
            lines.append(
                f"⏳ {who}, llevas {_days(at_risk[0].length)} de racha y hoy aún no has "
                "dicho nada. Tienes hasta medianoche."
            )
        else:
            lines.append(
                f"⏳ {who}: hoy aún no habéis dicho nada y vuestras rachas se acaban a medianoche."
            )
    for nudge in broken:
        lines.append(
            f"💔 Se acabó la racha de {_days(nudge.length)} de "
            f"{_name(names, nudge.user_id)}. Hoy mismo se puede empezar otra."
        )
    return "\n".join(lines) or None


def _join_names(names: Sequence[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} y {names[-1]}"
