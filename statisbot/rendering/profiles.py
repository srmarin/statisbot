"""/perfil texts. Pure: data in, HTML out."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from statisbot.rendering.format import escape
from statisbot.rendering.titles import display_name

USAGE = (
    "<code>/perfil backend, sufre con los lunes</code>: cuenta a qué te dedicas.\n"
    "<code>/perfil borrar</code>: lo quita.\n"
    "/perfiles: los de todo el grupo.\n\n"
    "Lo ve todo el grupo y se lo paso a la IA para personalizar /sobrevive."
)


def own_profile_text(profile: str | None) -> str:
    if not profile:
        return f"🪪 No tienes perfil: para mí eres un NPC.\n\n{USAGE}"
    return f"🪪 <b>Tu perfil</b>\n{escape(profile)}\n\n{USAGE}"


def profiles_text(profiles: Mapping[int, str], names: Mapping[int, str]) -> str:
    if not profiles:
        return f"🪪 Aquí nadie ha dicho a qué se dedica. Sospechoso.\n\n{USAGE}"
    ordered = sorted(profiles.items(), key=lambda item: names.get(item[0], "").casefold())
    lines = [
        f"<b>{display_name(names.get(user_id, ''))}</b>: {escape(profile)}"
        for user_id, profile in ordered
    ]
    return "\n".join(["🪪 <b>Quién es quién</b>", "", *lines])


def saved_text(saved: Sequence[str], unknown: Sequence[str]) -> str:
    """The answer to an admin's bulk update."""
    lines = []
    if saved:
        lines.append(f"🪪 Guardados ({len(saved)}): {_listed(saved)}")
    if unknown:
        lines.append(
            f"🤷 Sin guardar ({len(unknown)}): {_listed(unknown)}. No sé quiénes son o hay "
            "varios que se llaman así; prueba con su @usuario."
        )
    return "\n".join(lines) or (
        "🪪 No he guardado nada. Pon uno por línea: <code>Ana: backend, odia los lunes</code>"
    )


def _listed(names: Sequence[str]) -> str:
    return ", ".join(display_name(name) for name in names)
