"""La planta: /planta, /jardin and the weekly gardener block. Pure: data in, HTML out."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from statisbot.domain.plants import GARDEN_CAP, STAGES, Gardener, Plant
from statisbot.rendering.format import escape, plural
from statisbot.rendering.titles import display_name

# One small drawing per stage, same order as STAGES. Plain ASCII inside <pre>
# so it lines up in every client; no <, > or & to escape.
_ART: tuple[tuple[str, ...], ...] = (
    ("        ", "    .   ", "  [___] "),
    ("    ,   ", "   \\|   ", "  [___] "),
    ("   \\ /  ", "   \\|/  ", "  [___] "),
    ("  \\\\|// ", "  \\\\|// ", "   \\|/  ", "  [___] "),
    ("    /\\    ", "   /  \\   ", "  /    \\  ", " /______\\ ", "    ||    "),
    ("   .@@@.  ", "  @@@@@@@ ", "   '@@@'  ", "     |    ", "    _|_   "),
    (" .@@@@@@@. ", "@@@@@@@@@@@", " '@@@@@@@' ", "    |||    ", "  __|||__  "),
)


def _name(names: Mapping[int, str], user_id: int) -> str:
    return display_name(names.get(user_id, ""))


def _points(count: int) -> str:
    return f"{count} {plural(count, 'punto')}"


def _days(count: int) -> str:
    return f"{count} {plural(count, 'día')}"


def _icon(plant: Plant) -> str:
    return "🥀" if plant.wilted else plant.stage.icon


def plant_art(plant: Plant) -> str:
    return "<pre>" + escape("\n".join(_ART[plant.stage_index])) + "</pre>"


def plant_text(
    plant: Plant | None,
    name: str,
    *,
    gained_this_week: int = 0,
) -> str:
    """/planta: the caller's plant, its stage and how far the next one is."""
    if plant is None:
        return (
            "🪴 <b>Tu planta</b>\n\n"
            "Tienes el progreso desactivado en este chat, así que no hay planta que "
            "cuidar. Actívalo con /progreso on y empezará a crecer."
        )

    lines = [f"{_icon(plant)} <b>La planta de {display_name(name)}</b>", plant_art(plant)]
    if plant.active_days == 0:
        lines.append("Todavía es una semilla. Escribe algo en el grupo y brotará.")
        return "\n".join(lines)

    lines.append(f"<b>{escape(plant.stage.name)}</b> · {_points(plant.growth)} de crecimiento")
    detail = f"📅 {_days(plant.active_days)} {plural(plant.active_days, 'activo')}"
    if plant.streak:
        detail += f" · 🔥 racha de {_days(plant.streak)}"
    lines.append(detail)
    lines.append(f"🌱 Esta semana: +{gained_this_week}")

    following = [stage for stage in STAGES if stage.min_growth > plant.growth]
    if following:
        nxt = following[0]
        missing = nxt.min_growth - plant.growth
        lines.append(f"Le {plural(missing, 'falta', 'faltan')} {_points(missing)} para {nxt.name}.")
    else:
        lines.append("Ya no puede crecer más. Respeto.")

    if plant.wilted:
        lines += [
            "",
            f"🥀 Está mustia: lleva {_days(plant.idle_days)} sin agua. "
            "No pierde lo crecido; con un mensaje vuelve a levantarse.",
        ]
    lines += [
        "",
        "<i>Cada día que escribes crece un punto; con racha de 3 días o más, dos.</i>",
    ]
    return "\n".join(lines)


def _crown(gardeners: Sequence[Gardener], names: Mapping[int, str]) -> str:
    who = _join([_name(names, item.user_id) for item in gardeners])
    each = " cada uno" if len(gardeners) > 1 else ""
    return f"{who} (+{_points(gardeners[0].gained)}{each})"


def garden_text(
    plants: Sequence[Plant],
    names: Mapping[int, str],
    *,
    last_week: Sequence[Gardener] = (),
    cap: int = GARDEN_CAP,
) -> str:
    """/jardin: one line per plant, capped so a big group does not flood the chat."""
    lines = ["🏡 <b>El jardín</b>", ""]
    if not plants:
        lines.append("El jardín está vacío. Escribid unos días y empezará a brotar algo.")
        return "\n".join(lines)

    shown = plants[: max(0, cap)]
    for plant in shown:
        state = " · mustia" if plant.wilted else ""
        lines.append(
            f"{_icon(plant)} {_name(names, plant.user_id)} · {escape(plant.stage.name)} · "
            f"{plant.growth}{state}"
        )
    hidden = len(plants) - len(shown)
    if hidden > 0:
        lines.append(f"…y {hidden} {plural(hidden, 'planta')} más.")

    if last_week:
        lines += ["", f"👑 Mejor jardinero de la semana pasada: {_crown(last_week, names)}"]
    lines += ["", "<i>/planta para ver la tuya de cerca.</i>"]
    return "\n".join(lines)


def gardener_section(gardeners: Sequence[Gardener], names: Mapping[int, str]) -> str | None:
    """Weekly report block, or ``None`` when no plant grew this week."""
    if not gardeners:
        return None
    title = "Mejores jardineros" if len(gardeners) > 1 else "Mejor jardinero"
    return f"👑 <b>{title} de la semana</b>: {_crown(gardeners, names)}"


def _join(names: Sequence[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} y {names[-1]}"
