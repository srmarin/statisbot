"""Reading what a model answered. Its text is untrusted, like a user's."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping


def extract_json(raw: str | None) -> dict[str, object] | None:
    """The first JSON object in a model's answer, fenced or wrapped in prose."""
    if not raw:
        return None
    decoder = json.JSONDecoder()
    start = raw.find("{")
    while start != -1:
        try:
            value, _ = decoder.raw_decode(raw, start)
        except ValueError:
            start = raw.find("{", start + 1)
            continue
        return value if isinstance(value, dict) else None
    return None


def pick_participant(
    value: object, labels: Mapping[str, int], names: Mapping[int, str]
) -> int | None:
    """A participant from ``P1`` or ``J1``, ``P1 (Ana)`` or, failing that, their exact name.

    Models drift from the label they were asked for. A name two people share is
    no answer.
    """
    text = str(value or "").strip()
    if match := re.match(r"[PJ]\d+\b", text, re.IGNORECASE):
        return labels.get(match[0].upper())
    matches = [uid for uid in labels.values() if names.get(uid, "").casefold() == text.casefold()]
    return matches[0] if text and len(matches) == 1 else None


def flat(text: str, limit: int) -> str:
    """One line, no pings, bounded."""
    flat = " ".join(text.replace("@", "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"
