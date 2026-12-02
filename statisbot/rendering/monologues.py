"""Monologue callouts. Display names, never @mentions; always gentle."""

from __future__ import annotations

import random

from statisbot.rendering.titles import display_name

_CALLOUTS: tuple[str, ...] = (
    "🎙️ {name} lleva {count} mensajes seguidos sin que nadie conteste. ¿Alguien le echa un cable?",
    "📻 Aquí {name}, retransmitiendo en solitario ({count} mensajes y contando). ¿Alguien sintoniza?",
    "🎤 Monólogo en curso: {name} va por {count} mensajes. El público, en silencio. 👀",
    "🫖 {name} ha servido {count} mensajes y nadie se ha sentado a la mesa. ¿Quién se apunta?",
)


def monologue_callout(name: str, count: int, rng: random.Random) -> str:
    template = rng.choice(_CALLOUTS)
    return template.format(name=display_name(name), count=count)
