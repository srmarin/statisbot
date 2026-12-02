"""Healthcheck tests: a probe must read, not migrate, and must notice a wedged
process rather than only an unreadable file.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from statisbot.db.connection import Database
from statisbot.health import HEARTBEAT_MAX_AGE, check, telegram_ok, write_heartbeat


async def healthy_db(path: Path) -> None:
    db = Database(path)
    await db.connect()
    await db.close()


async def test_check_passes_on_a_migrated_database(tmp_path: Path) -> None:
    path = tmp_path / "healthy.db"
    await healthy_db(path)

    await check(path)  # must not raise


async def test_check_fails_when_the_database_is_missing(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="not found"):
        await check(tmp_path / "missing.db")


async def test_check_is_read_only(tmp_path: Path) -> None:
    path = tmp_path / "ro.db"
    await healthy_db(path)
    before = path.stat().st_mtime_ns

    await check(path)

    assert path.stat().st_mtime_ns == before


async def test_check_passes_with_a_fresh_heartbeat(tmp_path: Path) -> None:
    path = tmp_path / "healthy.db"
    await healthy_db(path)
    heartbeat = tmp_path / "heartbeat"
    write_heartbeat(heartbeat)

    await check(path, heartbeat)


async def test_check_fails_when_the_heartbeat_is_missing(tmp_path: Path) -> None:
    path = tmp_path / "healthy.db"
    await healthy_db(path)

    with pytest.raises(RuntimeError, match="heartbeat"):
        await check(path, tmp_path / "heartbeat")


async def test_check_fails_when_the_heartbeat_is_stale(tmp_path: Path) -> None:
    path = tmp_path / "healthy.db"
    await healthy_db(path)
    heartbeat = tmp_path / "heartbeat"
    write_heartbeat(
        heartbeat,
        now=datetime.now(UTC) - timedelta(seconds=HEARTBEAT_MAX_AGE + 1),
    )

    with pytest.raises(RuntimeError, match="stale"):
        await check(path, heartbeat)


async def test_telegram_ok_accepts_a_200() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/getMe")
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await telegram_ok("123:abc", client) is True


async def test_telegram_ok_rejects_a_401() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await telegram_ok("123:abc", client) is False


async def test_telegram_ok_rejects_an_empty_token() -> None:
    assert await telegram_ok("") is False
