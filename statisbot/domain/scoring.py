"""Scoring rules, in one pure module.

A feature stores the ``rules_version`` it used with each result. Rendering an
old result calls :func:`rules_for` with that version; changing the weights
tomorrow must not silently rewrite last month's duel or title.

Nothing here reads the clock, the database or a global RNG. Callers pass the
timestamps and random streams they already own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from statisbot.domain.activity import RESPONSE_BUCKET_KEYS, response_bucket
from statisbot.domain.models import Message

RULES_VERSION = 1


@dataclass(frozen=True, slots=True)
class ScoringRules:
    version: int
    reply_points: int
    response_points: tuple[int, ...]
    daily_cap: int

    def __post_init__(self) -> None:
        if len(self.response_points) != len(RESPONSE_BUCKET_KEYS):
            raise ValueError(
                "response_points must have one entry per response bucket: "
                f"{len(RESPONSE_BUCKET_KEYS)}"
            )
        if self.reply_points < 0 or any(point < 0 for point in self.response_points):
            raise ValueError("points cannot be negative")
        if self.daily_cap < 0:
            raise ValueError("daily_cap cannot be negative")


RULES: dict[int, ScoringRules] = {
    1: ScoringRules(
        version=1,
        reply_points=1,
        # lt_1m, lt_5m, lt_15m, lt_1h, lt_6h, lt_24h, gte_24h
        response_points=(3, 2, 1, 1, 0, 0, 0),
        daily_cap=50,
    )
}


@dataclass(frozen=True, slots=True)
class ScoreEntry:
    user_id: int
    score: int
    messages: int = 0


def rules_for(version: int) -> ScoringRules:
    """Rules used when a result was awarded. Unknown versions are an error."""
    try:
        return RULES[version]
    except KeyError as exc:
        raise ValueError(f"unknown scoring rules version: {version}") from exc


def is_countable_reply(reply: Message, target: Message | None) -> bool:
    """Whether ``reply`` is a reply that can score against ``target``.

    Cross-chat quotes, deleted messages, service rows and self-replies are not
    countable. The activity ledger applies the same rule when it credits a
    target.
    """
    if target is None or reply.reply_to is None:
        return False
    if reply.chat_id != target.chat_id:
        return False
    if reply.reply_to_chat_id not in (None, reply.chat_id):
        return False
    if reply.user_id == target.user_id:
        return False
    return reply.visible and target.visible and reply.kind.storable and target.kind.storable


def response_seconds(reply: Message, target: Message | None) -> int | None:
    """Seconds between the target and the reply, or ``None`` if not countable."""
    if not is_countable_reply(reply, target):
        return None
    assert target is not None  # narrowing for type checkers
    return max(0, int((reply.ts_utc - target.ts_utc).total_seconds()))


def score_reply(
    rules: ScoringRules,
    seconds: int,
    *,
    capped: bool = False,
) -> int:
    """Points for one countable reply. A capped reply scores zero."""
    if capped:
        return 0
    bucket = response_bucket(seconds)
    index = RESPONSE_BUCKET_KEYS.index(bucket)
    return rules.reply_points + rules.response_points[index]


def apply_daily_cap(
    rules: ScoringRules,
    already_awarded: int,
    points: int,
) -> tuple[int, bool]:
    """Return ``(awarded, capped)`` for a day that already has points.

    The cap is applied at award time, so the ledger records what was actually
    given, not what a later rule change would have given.
    """
    if points <= 0:
        return 0, False
    remaining = max(0, rules.daily_cap - already_awarded)
    awarded = min(points, remaining)
    return awarded, awarded < points


def rank(entries: Sequence[ScoreEntry]) -> tuple[ScoreEntry, ...]:
    """Deterministic order: score, then messages, then user id."""
    return tuple(sorted(entries, key=lambda entry: (-entry.score, -entry.messages, entry.user_id)))
