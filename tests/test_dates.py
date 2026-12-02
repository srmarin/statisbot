"""Date parsing used by /stats."""

from __future__ import annotations

from datetime import date

from statisbot.services.dates import parse_local_date

TODAY = date(2026, 12, 2)


def test_relative_days() -> None:
    assert parse_local_date("hoy", TODAY) == TODAY
    assert parse_local_date("ayer", TODAY) == date(2026, 12, 1)
    assert parse_local_date("  AYER  ", TODAY) == date(2026, 12, 1)


def test_iso_date() -> None:
    assert parse_local_date("2026-06-01", TODAY) == date(2026, 6, 1)


def test_full_spanish_date() -> None:
    assert parse_local_date("01/06/2026", TODAY) == date(2026, 6, 1)


def test_day_and_month_assume_current_year() -> None:
    assert parse_local_date("01/06", TODAY) == date(2026, 6, 1)


def test_garbage_returns_none() -> None:
    for value in ("", "mañana", "32/13", "2026-13-01", "lol"):
        assert parse_local_date(value, TODAY) is None


def test_rejects_impossible_dates() -> None:
    assert parse_local_date("31/02", TODAY) is None
