"""Weekly 1v1 duels: pairing, scoring and outcomes.

Pure, like :mod:`statisbot.domain.scoring`: no clock, no database, no global
RNG. The scheduler hands in a seeded stream and the repository hands in the
daily rollup rows, so a week can be recomputed and explained from stored data.
"""

from __future__ import annotations

import random
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from enum import StrEnum

from statisbot.domain.activity import RESPONSE_BUCKET_KEYS, Activity
from statisbot.domain.scoring import DuelRules, rules_for

# Who can be paired on Monday: members active in the previous two weeks.
ACTIVE_WINDOW_DAYS = 14


class DuelOutcome(StrEnum):
    WIN = "win"
    LOSS = "loss"
    TIE = "tie"
    BYE = "bye"  # odd count: this member sat the week out
    NO_RIVAL = "no_rival"  # the rival left progression mid-week


@dataclass(frozen=True, slots=True)
class DuelScore:
    """A week's score and every number it is made of."""

    replies_given: int = 0
    replies_received: int = 0
    active_days: int = 0
    streak_days: int = 0
    given_points: int = 0
    received_points: int = 0
    speed_points: int = 0
    active_points: int = 0
    streak_points: int = 0
    capped_points: int = 0

    @property
    def total(self) -> int:
        return (
            self.given_points
            + self.received_points
            + self.speed_points
            + self.active_points
            + self.streak_points
            - self.capped_points
        )


@dataclass(frozen=True, slots=True)
class Pairing:
    match_no: int
    user_id: int
    rival_user_id: int | None  # None is a bye


@dataclass(frozen=True, slots=True)
class DuelEntry:
    user_id: int
    match_no: int
    rival_user_id: int | None
    is_bye: bool
    outcome: DuelOutcome | None = None
    score: DuelScore | None = None


@dataclass(frozen=True, slots=True)
class DuelWeek:
    chat_id: int
    week_start: date
    rules_version: int
    settled: bool
    entries: tuple[DuelEntry, ...]

    @property
    def week_end(self) -> date:
        return self.week_start + timedelta(days=6)

    def entry_for(self, user_id: int) -> DuelEntry | None:
        return next((entry for entry in self.entries if entry.user_id == user_id), None)

    def matches(self) -> tuple[tuple[DuelEntry, ...], ...]:
        """Entries grouped by match, in match order."""
        grouped: dict[int, list[DuelEntry]] = {}
        for entry in sorted(self.entries, key=lambda item: (item.match_no, item.user_id)):
            grouped.setdefault(entry.match_no, []).append(entry)
        return tuple(tuple(group) for _, group in sorted(grouped.items()))

    @property
    def crowned(self) -> tuple[int, ...]:
        if not self.settled:
            return ()
        return tuple(entry.user_id for entry in self.entries if entry.outcome is DuelOutcome.WIN)


def duel_rules(version: int) -> DuelRules:
    rules = rules_for(version).duel
    if rules is None:
        raise ValueError(f"scoring rules v{version} have no duel score")
    return rules


def pair_members(user_ids: Iterable[int], rng: random.Random) -> tuple[Pairing, ...]:
    """Random 1v1 pairings, one per member; an odd count leaves one bye.

    The input is sorted before shuffling, so the result depends only on the
    member set and the seed, never on the order a query returned rows in.
    Fewer than two members means no duel at all, not a lone bye.
    """
    members = sorted(set(user_ids))
    if len(members) < 2:
        return ()
    rng.shuffle(members)
    pairings: list[Pairing] = []
    match_no = 0
    for index in range(0, len(members) - 1, 2):
        match_no += 1
        first, second = members[index], members[index + 1]
        pairings.append(Pairing(match_no, first, second))
        pairings.append(Pairing(match_no, second, first))
    if len(members) % 2:
        pairings.append(Pairing(match_no + 1, members[-1], None))
    return tuple(pairings)


def score_week(rules: DuelRules, days: Sequence[tuple[date, Activity]]) -> DuelScore:
    """Score one member's week from their daily rollup rows.

    Message count never scores by itself. A day is active if the member sent
    at least one message; the cap applies to each day's points, not to the
    week total.
    """
    replies_given = replies_received = 0
    given = received = speed = active = capped = 0
    active_dates: list[date] = []

    for day, activity in sorted(days, key=lambda item: item[0]):
        day_given = activity.replies_given * rules.reply_given_points
        day_received = activity.replies_received * rules.reply_received_points
        day_speed = sum(
            activity.bucket_counts[key] * points
            for key, points in zip(RESPONSE_BUCKET_KEYS, rules.response_points, strict=True)
        )
        is_active = activity.messages > 0
        day_active = rules.active_day_points if is_active else 0
        if is_active:
            active_dates.append(day)

        raw = day_given + day_received + day_speed + day_active
        replies_given += activity.replies_given
        replies_received += activity.replies_received
        given += day_given
        received += day_received
        speed += day_speed
        active += day_active
        capped += max(0, raw - rules.daily_cap)

    streak = _longest_run(active_dates)
    return DuelScore(
        replies_given=replies_given,
        replies_received=replies_received,
        active_days=len(active_dates),
        streak_days=streak,
        given_points=given,
        received_points=received,
        speed_points=speed,
        active_points=active,
        streak_points=rules.streak_points * max(0, streak - 1),
        capped_points=capped,
    )


def decide(score: DuelScore, rival: DuelScore) -> DuelOutcome:
    if score.total > rival.total:
        return DuelOutcome.WIN
    if score.total < rival.total:
        return DuelOutcome.LOSS
    return DuelOutcome.TIE


def _longest_run(days: Sequence[date]) -> int:
    longest = current = 0
    previous: date | None = None
    for day in sorted(set(days)):
        current = current + 1 if previous is not None and day - previous == timedelta(1) else 1
        longest = max(longest, current)
        previous = day
    return longest


@dataclass(frozen=True, slots=True)
class DuelBoard:
    """What /duelo shows: this week's pairings with live scores, and the crowns."""

    week_start: date
    through: date
    week: DuelWeek | None
    live: dict[int, DuelScore]
    crowned: tuple[int, ...]
    names: dict[int, str]
    rules: DuelRules

    @property
    def week_end(self) -> date:
        return self.week_start + timedelta(days=6)
