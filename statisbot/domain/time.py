"""Time handling, in one place.

The rule that fixes the historical ``+2`` hack: every stored message carries a
``local_date`` and ``local_hour`` computed here at ingest. Reports and
aggregations query those columns, so no call site ever converts a timezone.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def iso_utc(ts: datetime) -> str:
    """Canonical storage format: ISO 8601, UTC, millisecond precision.

    Always converts to UTC first. Never call ``astimezone()`` without a target:
    that silently uses the host's local timezone.
    """
    if ts.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return ts.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_iso_utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ChatClock:
    tz_name: str

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.tz_name)

    def now(self) -> datetime:
        return datetime.now(UTC)

    def local_parts(self, ts_utc: datetime) -> tuple[date, int]:
        """Return the local date and hour for an aware UTC instant."""
        if ts_utc.tzinfo is None:
            raise ValueError("ts_utc must be timezone-aware")
        local = ts_utc.astimezone(self.tz)
        return local.date(), local.hour

    def local_date(self, ts_utc: datetime) -> date:
        return self.local_parts(ts_utc)[0]

    def local_hour(self, ts_utc: datetime) -> int:
        return self.local_parts(ts_utc)[1]

    def today(self) -> date:
        return self.now().astimezone(self.tz).date()

    def day_bounds_utc(self, day: date) -> tuple[datetime, datetime]:
        """Half-open UTC bounds of a local day.

        Correct on DST days: the local day is 23 or 25 hours long, and taking
        midnight-to-midnight through the zone handles it without arithmetic.
        """
        start_local = datetime.combine(day, time.min, tzinfo=self.tz)
        end_local = datetime.combine(day + timedelta(days=1), time.min, tzinfo=self.tz)
        return start_local.astimezone(UTC), end_local.astimezone(UTC)

    def iso_utc(self, ts_utc: datetime) -> str:
        """Canonical storage format: ISO 8601, UTC, millisecond precision."""
        return iso_utc(ts_utc)

    def parse_iso_utc(self, value: str) -> datetime:
        return parse_iso_utc(value)

    def week_start(self, day: date) -> date:
        """Monday of the week containing ``day``."""
        return day - timedelta(days=day.weekday())

    def week_dates(self, day: date) -> tuple[date, ...]:
        """The seven local dates of the week, Monday first, Sunday included."""
        start = self.week_start(day)
        return tuple(start + timedelta(days=offset) for offset in range(7))

    def range_dates(self, start: date, end: date) -> tuple[date, ...]:
        if end < start:
            raise ValueError("end cannot be before start")
        return tuple(start + timedelta(days=offset) for offset in range((end - start).days + 1))
