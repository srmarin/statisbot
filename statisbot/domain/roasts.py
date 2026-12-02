"""Weekly roast: who gets it, what the LLM is told, and the canned fallback.

Pure: weekly rollup rows and names in, a target, a prompt and a cleaned
paragraph out. The prompt carries only a display name and capped weekly
numbers, never message text.

Only members who opted in with ``/bromas on`` are ever passed here, so the
functions cannot name anybody else.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from statisbot.domain.activity import MemberDayActivity

# Same per-day cap as the titles: one manic night is not a personality.
ROAST_DAILY_CAP = 50
# A member who barely spoke has nothing to roast; leave them alone.
ROAST_MIN_MESSAGES = 5
# Upper bound on what reaches the report, whatever the model returns.
ROAST_MAX_CHARS = 480


class RoastSource(StrEnum):
    LLM = "llm"
    CANNED = "canned"


@dataclass(frozen=True, slots=True)
class RoastFacts:
    """Capped weekly numbers for one opted-in member."""

    user_id: int
    name: str
    messages: int = 0
    late_night: int = 0
    replies_given: int = 0
    replies_received: int = 0
    media: int = 0
    active_days: int = 0


@dataclass(frozen=True, slots=True)
class StoredRoast:
    week_start: date
    user_id: int
    text: str
    source: RoastSource


def weekly_facts(
    days: Iterable[MemberDayActivity],
    names: Mapping[int, str],
    opted_in: frozenset[int],
    *,
    cap: int = ROAST_DAILY_CAP,
) -> tuple[RoastFacts, ...]:
    """Sum the week's rollup rows for opted-in members only, capping each day."""
    totals: dict[int, list[int]] = {}
    for row in days:
        if row.user_id not in opted_in:
            continue
        counters = totals.setdefault(row.user_id, [0, 0, 0, 0, 0, 0])
        activity = row.activity
        counters[0] += min(activity.messages, cap)
        counters[1] += min(activity.late_night, cap)
        counters[2] += min(activity.replies_given, cap)
        counters[3] += min(activity.replies_received, cap)
        counters[4] += min(activity.media, cap)
        counters[5] += 1 if activity.messages > 0 else 0
    return tuple(
        RoastFacts(
            user_id=user_id,
            name=" ".join(names.get(user_id, "").split()),
            messages=values[0],
            late_night=values[1],
            replies_given=values[2],
            replies_received=values[3],
            media=values[4],
            active_days=values[5],
        )
        for user_id, values in sorted(totals.items())
    )


def pick_target(
    candidates: Sequence[RoastFacts],
    rng: random.Random,
    *,
    previous: int | None = None,
) -> RoastFacts | None:
    """One opted-in member with enough to roast, preferring a new face."""
    eligible = sorted(
        (item for item in candidates if item.messages >= ROAST_MIN_MESSAGES and item.name),
        key=lambda item: item.user_id,
    )
    if not eligible:
        return None
    fresh = [item for item in eligible if item.user_id != previous]
    return rng.choice(fresh or eligible)


ROAST_SYSTEM = (
    "Eres el cronista con guasa de un grupo de amigos en Telegram. Escribe un "
    "único párrafo en español, de 60 palabras como máximo, tomando el pelo con "
    "cariño a la persona indicada a partir de sus números de la semana. Nada de "
    "insultos, ni comentarios sobre físico, salud, dinero, origen, género o "
    "religión. No inventes hechos que no estén en los datos. No uses markdown, "
    "ni emojis, ni menciones con @. Termina con una nota amable."
)


def roast_prompt(facts: RoastFacts) -> str:
    """The only text the provider receives: a name and numbers."""
    return "\n".join(
        [
            f"Persona: {facts.name}",
            f"Mensajes esta semana: {facts.messages}",
            f"Días con algún mensaje: {facts.active_days} de 7",
            f"Mensajes de madrugada (00:00-06:00): {facts.late_night}",
            f"Respuestas que dio: {facts.replies_given}",
            f"Respuestas que recibió: {facts.replies_received}",
            f"Fotos, vídeos, audios y stickers: {facts.media}",
        ]
    )


def _canned_lines(facts: RoastFacts) -> list[str]:
    name = facts.name
    lines = [
        f"{name} mandó {facts.messages} mensajes esta semana y aún estamos "
        "procesando la mitad. Te leemos, de verdad, aunque sea en diagonal.",
        f"{name} apareció {facts.active_days} de 7 días: constancia de "
        "funcionario con alma de tertuliano. Que no decaiga.",
    ]
    if facts.late_night:
        lines.append(
            f"{name} soltó {facts.late_night} mensajes de madrugada. El grupo "
            f"duerme, {name} no. Bebe agua y apaga la pantalla, que mañana hay más."
        )
    if facts.replies_given < facts.messages // 4:
        lines.append(
            f"{name} habla mucho y contesta poco: {facts.replies_given} "
            f"respuestas de {facts.messages} mensajes. Más que un chat, un podcast. "
            "Lo escuchamos con gusto."
        )
    if facts.media:
        lines.append(
            f"{name} compartió {facts.media} fotos, vídeos o stickers. El "
            "museo del grupo ya pide ampliación. Gracias por el material."
        )
    return lines


def canned_roast(facts: RoastFacts, rng: random.Random) -> str:
    """The fallback when the LLM is off, over budget or silent."""
    return rng.choice(_canned_lines(facts))


def clean_roast(text: str | None) -> str | None:
    """One paragraph, no @mentions, bounded length; ``None`` if nothing usable."""
    if not text:
        return None
    flat = " ".join(text.replace("@", "").split()).strip().strip('"«»“”').strip()
    if not flat:
        return None
    if len(flat) > ROAST_MAX_CHARS:
        cut = flat[:ROAST_MAX_CHARS]
        end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
        flat = cut[: end + 1] if end > ROAST_MAX_CHARS // 2 else cut.rstrip() + "…"
    return flat
