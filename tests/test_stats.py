"""Pure statistics: no database, no Telegram, no clock."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from statisbot.domain.models import MessageKind
from statisbot.domain.stats import (
    hour_histogram,
    rank_icon,
    rank_users,
    summarize_day,
    summarize_range,
)

DAY = date(2026, 6, 1)
# Local midnight on 1 June 2026 in Madrid, expressed in UTC (CEST is UTC+2).
LOCAL_MIDNIGHT_UTC = datetime(2026, 5, 31, 22, 0, tzinfo=UTC)


def at(hour: int, minute: int = 0) -> datetime:
    return LOCAL_MIDNIGHT_UTC + timedelta(hours=hour, minutes=minute)


def test_empty_day_is_all_zeros(make_message) -> None:
    stats = summarize_day(DAY, [])
    assert stats.total == 0
    assert stats.per_hour == (0,) * 24
    assert stats.per_user == ()
    assert stats.unique_users == 0
    assert stats.top_user is None
    assert stats.busiest_hour is None
    assert stats.busiest_hour_count == 0
    assert stats.messages_per_hour == 0.0


def test_counts_users_and_hours(make_message) -> None:
    messages = [
        make_message(message_id=1, user_id=1, username="ana", ts_utc=at(9)),
        make_message(message_id=2, user_id=1, username="ana", ts_utc=at(9, 30)),
        make_message(message_id=3, user_id=2, username="bea", ts_utc=at(10)),
        make_message(message_id=4, user_id=2, username="bea", ts_utc=at(10, 15)),
        make_message(message_id=5, user_id=2, username="bea", ts_utc=at(18)),
    ]
    stats = summarize_day(DAY, messages)

    assert stats.total == 5
    assert stats.unique_users == 2
    assert stats.per_hour[9] == 2
    assert stats.per_hour[10] == 2
    assert stats.per_hour[18] == 1
    assert stats.busiest_hour == 9  # tie with 10, earlier hour wins
    assert stats.busiest_hour_count == 2
    assert [user.username for user in stats.per_user] == ["bea", "ana"]
    assert [user.count for user in stats.per_user] == [3, 2]
    assert stats.messages_per_hour == 5 / 3


def test_deleted_messages_are_excluded(make_message) -> None:
    messages = [
        make_message(message_id=1, ts_utc=at(9)),
        make_message(message_id=2, ts_utc=at(10), deleted_at=at(11)),
    ]
    stats = summarize_day(DAY, messages)
    assert stats.total == 1


def test_messages_from_other_days_are_excluded(make_message) -> None:
    messages = [
        make_message(message_id=1, ts_utc=at(9)),
        make_message(message_id=2, ts_utc=datetime(2026, 5, 31, 9, 0, tzinfo=UTC)),
    ]
    assert summarize_day(DAY, messages).total == 1


def test_media_is_counted_separately(make_message) -> None:
    messages = [
        make_message(message_id=1, ts_utc=at(9)),
        make_message(message_id=2, ts_utc=at(10), kind=MessageKind.STICKER, text=None),
        make_message(message_id=3, ts_utc=at(11), kind=MessageKind.VOICE, text=None),
    ]
    stats = summarize_day(DAY, messages)
    assert stats.total == 3
    assert stats.media == 2


def test_renamed_user_shows_latest_username(make_message) -> None:
    messages = [
        make_message(message_id=1, user_id=7, username="old_name", ts_utc=at(9)),
        make_message(message_id=2, user_id=7, username="new_name", ts_utc=at(12)),
        make_message(message_id=3, user_id=7, username="new_name", ts_utc=at(13)),
    ]
    stats = summarize_day(DAY, messages)
    assert stats.per_user[0].username == "new_name"
    assert stats.per_user[0].count == 3


def test_ranking_is_deterministic_on_ties(make_message) -> None:
    messages = [
        make_message(message_id=1, user_id=2, username="Bea", ts_utc=at(9)),
        make_message(message_id=2, user_id=1, username="ana", ts_utc=at(10)),
        make_message(message_id=3, user_id=3, username="Carlos", ts_utc=at(11)),
    ]
    users = rank_users(messages)
    assert [user.username for user in users] == ["ana", "Bea", "Carlos"]


def test_hour_histogram_is_zero_filled(make_message) -> None:
    histogram = hour_histogram([make_message(message_id=1, ts_utc=at(23))])
    assert len(histogram) == 24
    assert histogram[23] == 1
    assert sum(histogram) == 1


def test_icons_never_index_out_of_range_for_many_users() -> None:
    assert rank_icon(1) == "🥇"
    assert rank_icon(2) == "🥈"
    assert rank_icon(3) == "🥉"
    assert rank_icon(4) == "👥"
    assert rank_icon(12) == "👥"
    assert rank_icon(0) == "👥"


def test_week_aggregate_includes_sunday(make_message) -> None:
    start, end = date(2026, 6, 1), date(2026, 6, 7)  # Mon..Sun
    messages = [
        make_message(message_id=1, ts_utc=at(9)),
        make_message(message_id=2, ts_utc=datetime(2026, 6, 7, 20, 0, tzinfo=UTC)),  # Sunday
    ]
    stats = summarize_range(start, end, messages)

    assert stats.total == 2
    assert stats.per_day[0] == (start, 1)
    assert stats.per_day[-1] == (end, 1)  # Sunday is present and counted
    assert len(stats.per_day) == 7
    assert stats.busiest_day is not None
    assert stats.busiest_day[1] == 1


def test_range_aggregate_zero_fills_quiet_days(make_message) -> None:
    stats = summarize_range(DAY, DAY + timedelta(days=2), [make_message(ts_utc=at(9))])
    assert [count for _, count in stats.per_day] == [1, 0, 0]


def test_other_is_not_media_and_not_storable() -> None:
    assert MessageKind.OTHER.is_media is False
    assert MessageKind.OTHER.storable is False
    assert MessageKind.STICKER.is_media is True
    assert MessageKind.STICKER.storable is True
    assert MessageKind.TEXT.is_media is False
    assert MessageKind.TEXT.storable is True


def test_media_does_not_count_service_messages(make_message) -> None:
    joined = make_message(message_id=1, kind=MessageKind.OTHER, text=None)
    sticker = make_message(message_id=2, kind=MessageKind.STICKER, text=None)
    stats = summarize_day(DAY, [joined, sticker])
    # The service message is excluded even if a legacy row reaches the domain.
    assert stats.total == 1
    assert stats.media == 1


def test_range_rejects_inverted_bounds(make_message) -> None:
    with pytest.raises(ValueError, match="end cannot be before start"):
        summarize_range(DAY, DAY - timedelta(days=1), [])
