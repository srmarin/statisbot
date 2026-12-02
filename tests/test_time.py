"""Timezone correctness.

These are the tests that make the old ``+2`` hack unnecessary: if they pass, the
local date and hour are derived by the standard library, not by arithmetic.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from statisbot.domain.time import ChatClock, iso_utc, parse_iso_utc

MADRID = ChatClock("Europe/Madrid")


def test_spring_forward_day_is_23_hours() -> None:
    start, end = MADRID.day_bounds_utc(date(2026, 3, 29))
    assert start == datetime(2026, 3, 28, 23, 0, tzinfo=UTC)
    assert end == datetime(2026, 3, 29, 22, 0, tzinfo=UTC)
    assert end - start == timedelta(hours=23)


def test_autumn_day_is_25_hours() -> None:
    start, end = MADRID.day_bounds_utc(date(2026, 10, 25))
    assert start == datetime(2026, 10, 24, 22, 0, tzinfo=UTC)
    assert end == datetime(2026, 10, 25, 23, 0, tzinfo=UTC)
    assert end - start == timedelta(hours=25)


def test_normal_day_is_24_hours() -> None:
    start, end = MADRID.day_bounds_utc(date(2026, 6, 1))
    assert start == datetime(2026, 5, 31, 22, 0, tzinfo=UTC)
    assert end == datetime(2026, 6, 1, 22, 0, tzinfo=UTC)
    assert end - start == timedelta(hours=24)


def test_local_date_can_differ_from_utc_date() -> None:
    # 22:30 UTC in summer is already tomorrow in Madrid.
    instant = datetime(2026, 7, 1, 22, 30, tzinfo=UTC)
    assert MADRID.local_date(instant) == date(2026, 7, 2)
    assert MADRID.local_hour(instant) == 0


def test_hour_two_does_not_exist_on_spring_forward_day() -> None:
    hours = {MADRID.local_hour(datetime(2026, 3, 29, hour, 30, tzinfo=UTC)) for hour in range(24)}
    assert 2 not in hours


def test_hour_two_occurs_twice_on_autumn_day() -> None:
    day = date(2026, 10, 25)
    first = datetime(2026, 10, 25, 0, 30, tzinfo=UTC)  # 02:30 CEST
    second = datetime(2026, 10, 25, 1, 30, tzinfo=UTC)  # 02:30 CET
    assert MADRID.local_hour(first) == MADRID.local_hour(second) == 2
    assert MADRID.local_date(first) == MADRID.local_date(second) == day
    # Both are inside the local day, even though UTC says otherwise for one.
    start, end = MADRID.day_bounds_utc(day)
    assert start <= first < end
    assert start <= second < end


def test_week_starts_monday_and_includes_sunday() -> None:
    days = MADRID.week_dates(date(2026, 12, 2))  # a Wednesday
    assert days[0] == date(2026, 11, 30)
    assert days[-1] == date(2026, 12, 6)
    assert len(days) == 7
    assert days[-1].weekday() == 6


def test_week_start_is_idempotent_on_a_monday() -> None:
    monday = date(2026, 11, 30)
    assert MADRID.week_start(monday) == monday
    assert MADRID.week_start(monday + timedelta(days=6)) == monday


def test_range_dates_is_inclusive() -> None:
    days = MADRID.range_dates(date(2026, 6, 1), date(2026, 6, 3))
    assert days == (date(2026, 6, 1), date(2026, 6, 2), date(2026, 6, 3))


def test_range_dates_rejects_inverted_range() -> None:
    with pytest.raises(ValueError, match="end cannot be before start"):
        MADRID.range_dates(date(2026, 6, 3), date(2026, 6, 1))


def test_iso_utc_converts_to_utc_not_host_local_time() -> None:
    madrid_instant = datetime(2026, 1, 15, 13, 0, tzinfo=MADRID.tz)
    assert iso_utc(madrid_instant) == "2026-01-15T12:00:00.000Z"


def test_iso_roundtrip() -> None:
    instant = datetime(2026, 7, 1, 12, 0, 0, 123_000, tzinfo=UTC)
    assert parse_iso_utc(iso_utc(instant)) == instant


def test_iso_rejects_naive_datetimes() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        iso_utc(datetime(2026, 1, 1, 12, 0))  # noqa: DTZ001 - deliberately naive


def test_parse_assumes_utc_for_naive_storage_values() -> None:
    assert parse_iso_utc("2026-01-15T12:00:00") == datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


def test_unknown_timezone_is_rejected_by_config_not_by_clock() -> None:
    # ChatClock is a dumb value object; validation belongs to the settings model.
    clock = ChatClock("Europe/Madrid")
    assert clock.tz_name == "Europe/Madrid"
