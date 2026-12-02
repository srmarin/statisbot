"""Date parsing for commands.

Small, pure and tested. Handlers should not be parsing strings.

``strptime("%d/%m")`` is deliberately avoided: CPython warns about the
ambiguous default year in 3.13 and plans to change the behaviour in 3.15.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

_TODAY = {"hoy", "today"}
_YESTERDAY = {"ayer", "yesterday"}


def parse_local_date(raw: str, today: date) -> date | None:
    """Parse a user-supplied date, or return None if it is not one.

    Accepted: ``hoy``, ``ayer``, ``2026-12-02``, ``02/12/2026`` and ``02/12``.
    """
    value = raw.strip().lower()
    if value in _TODAY:
        return today
    if value in _YESTERDAY:
        return today - timedelta(days=1)

    if "/" in value:
        return _parse_slashed(value, today)

    return _parse_iso(value)


def _parse_iso(value: str) -> date | None:
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()  # noqa: DTZ007 - date only
    except ValueError:
        return None


def _parse_slashed(value: str, today: date) -> date | None:
    parts = value.split("/")
    if len(parts) not in {2, 3}:
        return None
    try:
        numbers = [int(part) for part in parts]
    except ValueError:
        return None

    day, month = numbers[0], numbers[1]
    if len(numbers) == 2:
        # Two components mean the current year, as supplied by the caller.
        return _safe_date(today.year, month, day)

    return _safe_date(numbers[2], month, day)


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None
