"""Scoring is pure, deterministic and versioned."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from statisbot.domain.duels import duel_rules
from statisbot.domain.models import MessageKind
from statisbot.domain.scoring import (
    RULES,
    RULES_VERSION,
    DuelRules,
    ScoreEntry,
    ScoringRules,
    apply_daily_cap,
    is_countable_reply,
    rank,
    response_seconds,
    rules_for,
    score_reply,
)

NOW = datetime(2026, 6, 1, 10, tzinfo=UTC)


def test_rules_are_versioned_and_unknown_versions_fail() -> None:
    assert RULES_VERSION == 2
    assert rules_for(1) is RULES[1]
    assert rules_for(2) is RULES[2]
    with pytest.raises(ValueError, match="unknown scoring rules version"):
        rules_for(99)


def test_rules_require_one_point_value_per_bucket() -> None:
    with pytest.raises(ValueError, match="one entry per response bucket"):
        ScoringRules(
            version=99,
            reply_points=1,
            response_points=(1,),
            daily_cap=10,
        )


def test_countable_reply_rules(make_message) -> None:
    target = make_message(message_id=1, user_id=1, ts_utc=NOW)
    reply = make_message(message_id=2, user_id=2, ts_utc=NOW, reply_to=1)

    assert is_countable_reply(reply, target)
    assert not is_countable_reply(reply, None)
    assert not is_countable_reply(reply, make_message(message_id=1, user_id=2, ts_utc=NOW))
    assert not is_countable_reply(
        make_message(message_id=2, user_id=2, ts_utc=NOW, reply_to=1, reply_to_chat_id=-200),
        target,
    )
    assert not is_countable_reply(
        make_message(message_id=2, user_id=2, ts_utc=NOW, reply_to=1, deleted_at=NOW),
        target,
    )
    assert not is_countable_reply(
        make_message(
            message_id=2,
            user_id=2,
            ts_utc=NOW,
            reply_to=1,
            kind=MessageKind.OTHER,
        ),
        target,
    )


def test_response_seconds_is_clamped_and_none_when_not_countable(make_message) -> None:
    target = make_message(message_id=1, user_id=1, ts_utc=NOW)
    later = make_message(
        message_id=2,
        user_id=2,
        ts_utc=datetime(2026, 6, 1, 10, 2, tzinfo=UTC),
        reply_to=1,
    )
    earlier = make_message(
        message_id=3,
        user_id=2,
        ts_utc=datetime(2026, 6, 1, 9, 59, tzinfo=UTC),
        reply_to=1,
    )

    assert response_seconds(later, target) == 120
    assert response_seconds(earlier, target) == 0
    assert response_seconds(later, None) is None


def test_reply_points_follow_the_response_bucket() -> None:
    rules = rules_for(1)

    assert score_reply(rules, 30) == 4  # 1 reply + 3 fast
    assert score_reply(rules, 120) == 3
    assert score_reply(rules, 600) == 2
    assert score_reply(rules, 7_200) == 1
    assert score_reply(rules, 172_800) == 1
    assert score_reply(rules, 30, capped=True) == 0


def test_daily_cap_awards_only_the_remainder() -> None:
    rules = rules_for(1)

    assert apply_daily_cap(rules, 10, 4) == (4, False)
    assert apply_daily_cap(rules, 48, 4) == (2, True)
    assert apply_daily_cap(rules, 50, 4) == (0, True)
    assert apply_daily_cap(rules, 50, 0) == (0, False)


def test_rank_breaks_ties_deterministically() -> None:
    entries = [
        ScoreEntry(user_id=3, score=10, messages=5),
        ScoreEntry(user_id=2, score=10, messages=5),
        ScoreEntry(user_id=1, score=10, messages=7),
        ScoreEntry(user_id=4, score=12, messages=1),
    ]

    ranked = rank(entries)

    assert [entry.user_id for entry in ranked] == [4, 1, 2, 3]


def test_duel_score_is_added_without_rewriting_older_rules() -> None:
    v1, v2 = rules_for(1), rules_for(2)

    assert v1.duel is None
    assert v2.duel is not None
    assert (v2.reply_points, v2.response_points, v2.daily_cap) == (
        v1.reply_points,
        v1.response_points,
        v1.daily_cap,
    )
    with pytest.raises(ValueError, match="no duel score"):
        duel_rules(1)


def test_duel_rules_are_validated() -> None:
    with pytest.raises(ValueError, match="one entry per response bucket"):
        DuelRules(
            reply_given_points=1,
            reply_received_points=1,
            response_points=(1,),
            active_day_points=1,
            streak_points=1,
            daily_cap=10,
        )
    with pytest.raises(ValueError, match="cannot be negative"):
        DuelRules(
            reply_given_points=-1,
            reply_received_points=1,
            response_points=(0,) * 7,
            active_day_points=1,
            streak_points=1,
            daily_cap=10,
        )
