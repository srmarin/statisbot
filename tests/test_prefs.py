"""Per-user preferences and their place in /forget."""

from __future__ import annotations

from datetime import UTC, datetime

from statisbot.db.privacy import PrivacyRepository
from statisbot.db.repositories import PrefsRepository

NOW = datetime(2026, 6, 1, 12, tzinfo=UTC)


async def test_prefs_round_trip_and_overwrite(db) -> None:
    prefs = PrefsRepository(db)
    assert await prefs.get(-100, 1, "progression") is None

    await prefs.set(-100, 1, "progression", "off", NOW)
    assert await prefs.get(-100, 1, "progression") == "off"

    await prefs.set(-100, 1, "progression", "on", NOW)
    assert await prefs.get(-100, 1, "progression") == "on"
    assert await prefs.all_for_user(-100, 1) == {"progression": "on"}


async def test_forget_deletes_preferences(db) -> None:
    prefs = PrefsRepository(db)
    await prefs.set(-100, 1, "progression", "off", NOW)

    deleted = await PrivacyRepository(db).forget_user([-100], 1, now=NOW)

    assert deleted["user_prefs"] == 1
    assert await prefs.get(-100, 1, "progression") is None
