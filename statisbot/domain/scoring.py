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

RULES_VERSION = 2


@dataclass(frozen=True, slots=True)
class DuelRules:
    """Weekly 1v1 duel weights. Conversation scores; raw volume does not.

    Every component comes from ``member_daily_activity``. Points are summed per
    local day and capped per day, so one frantic day cannot buy the week. The
    streak bonus sits outside the daily cap because it is already bounded by
    the length of the week.
    """

    reply_given_points: int
    reply_received_points: int
    # Points per reply *received*, by how fast it came: lt_1m ... gte_24h.
    response_points: tuple[int, ...]
    active_day_points: int
    streak_points: int
    daily_cap: int

    def __post_init__(self) -> None:
        if len(self.response_points) != len(RESPONSE_BUCKET_KEYS):
            raise ValueError(
                "response_points must have one entry per response bucket: "
                f"{len(RESPONSE_BUCKET_KEYS)}"
            )
        values = (
            self.reply_given_points,
            self.reply_received_points,
            self.active_day_points,
            self.streak_points,
            *self.response_points,
        )
        if any(value < 0 for value in values):
            raise ValueError("points cannot be negative")
        if self.daily_cap < 0:
            raise ValueError("daily_cap cannot be negative")


@dataclass(frozen=True, slots=True)
class ScoringRules:
    version: int
    reply_points: int
    response_points: tuple[int, ...]
    daily_cap: int
    # Added in v2. Older versions have no duel score and must not grow one.
    duel: DuelRules | None = None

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
    ),
    # v2 keeps every v1 weight and adds the weekly duel score.
    2: ScoringRules(
        version=2,
        reply_points=1,
        response_points=(3, 2, 1, 1, 0, 0, 0),
        daily_cap=50,
        duel=DuelRules(
            reply_given_points=2,
            reply_received_points=2,
            # lt_1m, lt_5m, lt_15m, lt_1h, lt_6h, lt_24h, gte_24h
            response_points=(3, 2, 1, 1, 0, 0, 0),
            active_day_points=3,
            streak_points=2,
            daily_cap=40,
        ),
    ),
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
