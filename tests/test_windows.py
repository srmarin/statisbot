"""Summary windows are relative to now, so they cannot drift with DST."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from statisbot.domain.time import ChatClock
from statisbot.services.windows import WINDOW_KEYS, build_window

MADRID = ChatClock("Europe/Madrid")


def test_last_hour_ends_now() -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    window = build_window("1h", MADRID, now)
    assert window.start == now - timedelta(hours=1)
    assert window.end == now


def test_last_three_hours() -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    window = build_window("3h", MADRID, now)
    assert window.end - window.start == timedelta(hours=3)


def test_today_is_the_local_day_not_the_utc_day() -> None:
    # 23:00 UTC on 1 June is already 01:00 on 2 June in Madrid.
    now = datetime(2026, 6, 1, 23, 0, tzinfo=UTC)
    window = build_window("today", MADRID, now)
    assert window.start == datetime(2026, 6, 1, 22, 0, tzinfo=UTC)
    assert window.end == datetime(2026, 6, 2, 22, 0, tzinfo=UTC)


def test_yesterday_follows_today() -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    today = build_window("today", MADRID, now)
    yesterday = build_window("yesterday", MADRID, now)
    assert yesterday.end == today.start
    assert yesterday.end - yesterday.start == timedelta(hours=24)


def test_window_on_a_dst_day_is_23_hours() -> None:
    now = datetime(2026, 3, 29, 12, 0, tzinfo=UTC)
    window = build_window("today", MADRID, now)
    assert window.end - window.start == timedelta(hours=23)


def test_unknown_window_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown window"):
        build_window("last-month", MADRID)


def test_all_advertised_windows_build() -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    for key in WINDOW_KEYS:
        window = build_window(key, MADRID, now)
        assert window.start < window.end
        assert window.label
        assert window.local_start <= window.local_end


def test_window_carries_local_dates() -> None:
    # 23:30 UTC on 1 June is 01:30 on 2 June in Madrid.
    now = datetime(2026, 6, 1, 23, 30, tzinfo=UTC)
    window = build_window("1h", MADRID, now)
    assert window.local_start == date(2026, 6, 2)
    assert window.local_end == date(2026, 6, 2)


def test_today_window_local_end_is_same_day() -> None:
    now = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)
    window = build_window("today", MADRID, now)
    assert window.local_start == date(2026, 6, 1)
    # The end bound is exclusive midnight; stepping back keeps it on the 1st.
    assert window.local_end == date(2026, 6, 1)
