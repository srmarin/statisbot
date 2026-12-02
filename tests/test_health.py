"""Healthcheck tests: a probe must read, not migrate."""

from __future__ import annotations

from pathlib import Path

import pytest

from statisbot.db.connection import Database
from statisbot.health import check


async def test_check_passes_on_a_migrated_database(tmp_path: Path) -> None:
    path = tmp_path / "healthy.db"
    db = Database(path)
    await db.connect()
    await db.close()

    await check(path)  # must not raise


async def test_check_fails_when_the_database_is_missing(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="not found"):
        await check(tmp_path / "missing.db")


async def test_check_is_read_only(tmp_path: Path) -> None:
    path = tmp_path / "ro.db"
    db = Database(path)
    await db.connect()
    await db.close()
    before = path.stat().st_mtime_ns

    await check(path)

    assert path.stat().st_mtime_ns == before
