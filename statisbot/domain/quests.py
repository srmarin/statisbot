"""Weekly quests: the catalogue, the draw and how progress is measured.

Pure, like :mod:`statisbot.domain.duels`: no clock, no database, no global RNG.
Progress is computed only from text-free facts of the activity ledger (who
spoke, when, what kind of message and whom it replied to), already localised by
the caller. Nothing here can see message text.

Quests reward variety, not volume: every target counts distinct days, distinct
people or a single occurrence, so sending more messages never moves a bar
further than sending the right one. A reply to yourself never counts.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum

from statisbot.domain.models import MessageKind

QUESTS_PER_WEEK = 3

# Who gets quests on Monday: members active in the previous two weeks. Anyone
# else gets theirs the first time they ask with /misiones.
ACTIVE_WINDOW_DAYS = 14

# Bumped whenever a target, reward or rule below changes. Each assignment
# stores the version, target and reward it was drawn with.
QUEST_RULES_VERSION = 1

# What a completed quest is worth. There is no currency yet: the value is
# stored on the assignment so the coin system can credit it later.
QUEST_REWARD = 5

# Local hours that count as "early": from 06:00 to 08:59. Late-night messages
# before 06:00 belong to night owls, not early birds.
EARLY_HOURS = frozenset(range(6, 9))

# A monologue: this many consecutive chat messages from one member with nobody
# else speaking in between and no pause longer than MONOLOGUE_GAP.
MONOLOGUE_RUN = 8
MONOLOGUE_GAP = timedelta(minutes=30)


class QuestKind(StrEnum):
    EARLY_BIRD = "madrugador"
    THREE_PEOPLE = "tres_personas"
    STICKER = "sticker"
    NO_MONOLOGUE = "sin_monologo"
    FOUR_DAYS = "cuatro_dias"
    GET_REPLIES = "te_responden"
    PHOTO = "foto"


@dataclass(frozen=True, slots=True)
class QuestRule:
    kind: QuestKind
    target: int
    reward: int
    # Some quests can only be judged once the week is over ("survive a week
    # without..."); they never complete early.
    settles_at_week_end: bool = False


QUEST_RULES: dict[QuestKind, QuestRule] = {
    QuestKind.EARLY_BIRD: QuestRule(QuestKind.EARLY_BIRD, 1, QUEST_REWARD),
    QuestKind.THREE_PEOPLE: QuestRule(QuestKind.THREE_PEOPLE, 3, QUEST_REWARD),
    QuestKind.STICKER: QuestRule(QuestKind.STICKER, 1, QUEST_REWARD),
    QuestKind.NO_MONOLOGUE: QuestRule(
        QuestKind.NO_MONOLOGUE, 3, QUEST_REWARD, settles_at_week_end=True
    ),
    QuestKind.FOUR_DAYS: QuestRule(QuestKind.FOUR_DAYS, 4, QUEST_REWARD),
    QuestKind.GET_REPLIES: QuestRule(QuestKind.GET_REPLIES, 2, QUEST_REWARD),
    QuestKind.PHOTO: QuestRule(QuestKind.PHOTO, 1, QUEST_REWARD),
}


def quest_rule(kind: QuestKind, version: int = QUEST_RULES_VERSION) -> QuestRule:
    if version != QUEST_RULES_VERSION:
        raise ValueError(f"unknown quest rules v{version}")
    return QUEST_RULES[kind]


@dataclass(frozen=True, slots=True)
class QuestEvent:
    """One ledger event, localised. Deliberately has no text field."""

    user_id: int
    ts_utc: datetime
    local_date: date
    local_hour: int
    kind: MessageKind
    reply_to_user_id: int | None = None


@dataclass(frozen=True, slots=True)
class QuestAssignment:
    chat_id: int
    week_start: date
    user_id: int
    slot: int
    quest: QuestKind
    rules_version: int
    target: int
    reward: int
    completed_at: datetime | None = None

    @property
    def completed(self) -> bool:
        return self.completed_at is not None


@dataclass(frozen=True, slots=True)
class QuestProgress:
    current: int
    target: int
    done: bool
    failed: bool = False  # can no longer be completed this week


def draw_quests(rng: random.Random, count: int = QUESTS_PER_WEEK) -> tuple[QuestKind, ...]:
    """Pick ``count`` different quests. Depends only on the seed.

    The catalogue is sorted before sampling, so reordering the enum cannot
    change a stored week's replay.
    """
    catalogue = sorted(QUEST_RULES, key=lambda kind: kind.value)
    return tuple(rng.sample(catalogue, count))


def evaluate(
    kind: QuestKind,
    target: int,
    user_id: int,
    events: Sequence[QuestEvent],
    *,
    week_closed: bool,
) -> QuestProgress:
    """Progress of one member's quest from the chat's events of that week.

    ``events`` holds everyone's events (the monologue rule needs to know when
    somebody else spoke); each rule looks at the member's own ones.
    """
    mine = [event for event in events if event.user_id == user_id]
    if kind is QuestKind.EARLY_BIRD:
        current = len({e.local_date for e in mine if e.local_hour in EARLY_HOURS})
    elif kind is QuestKind.THREE_PEOPLE:
        current = len(_reply_targets(mine, user_id))
    elif kind is QuestKind.STICKER:
        current = sum(1 for e in mine if e.kind is MessageKind.STICKER)
    elif kind is QuestKind.PHOTO:
        current = sum(1 for e in mine if e.kind in {MessageKind.PHOTO, MessageKind.VIDEO})
    elif kind is QuestKind.FOUR_DAYS:
        current = len({e.local_date for e in mine})
    elif kind is QuestKind.GET_REPLIES:
        current = len(
            {e.user_id for e in events if e.reply_to_user_id == user_id and e.user_id != user_id}
        )
    elif kind is QuestKind.NO_MONOLOGUE:
        current = min(target, len({e.local_date for e in mine}))
        if longest_run(events, user_id) >= MONOLOGUE_RUN:
            return QuestProgress(current, target, done=False, failed=True)
        done = week_closed and current >= target
        return QuestProgress(current, target, done=done, failed=week_closed and not done)
    else:  # pragma: no cover - exhaustiveness guard
        raise ValueError(f"unknown quest {kind}")

    current = min(current, target)
    return QuestProgress(current, target, done=current >= target)


def longest_run(events: Iterable[QuestEvent], user_id: int) -> int:
    """Longest uninterrupted run of ``user_id`` messages in chat order."""
    longest = current = 0
    previous: QuestEvent | None = None
    for event in sorted(events, key=lambda item: item.ts_utc):
        if event.user_id != user_id:
            current = 0
        elif (
            previous is not None
            and previous.user_id == user_id
            and event.ts_utc - previous.ts_utc <= MONOLOGUE_GAP
        ):
            current += 1
        else:
            current = 1
        longest = max(longest, current)
        previous = event
    return longest


def _reply_targets(mine: Iterable[QuestEvent], user_id: int) -> set[int]:
    return {
        e.reply_to_user_id
        for e in mine
        if e.reply_to_user_id is not None and e.reply_to_user_id != user_id
    }


@dataclass(frozen=True, slots=True)
class QuestLine:
    assignment: QuestAssignment
    progress: QuestProgress


@dataclass(frozen=True, slots=True)
class QuestBoard:
    """What /misiones shows: one member's three quests and where they stand."""

    week_start: date
    through: date
    lines: tuple[QuestLine, ...]

    @property
    def week_end(self) -> date:
        return self.week_start + timedelta(days=6)

    @property
    def completed(self) -> int:
        return sum(1 for line in self.lines if line.assignment.completed)

    @property
    def reward_earned(self) -> int:
        return sum(line.assignment.reward for line in self.lines if line.assignment.completed)
