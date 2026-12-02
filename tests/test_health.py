"""Healthcheck tests: a probe must read, not migrate, and must notice a wedged
process rather than only an unreadable file.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from statisbot.config import Settings
from statisbot.db.connection import Database
from statisbot.health import (
    HEARTBEAT_MAX_AGE,
    _check_all,
    check,
    main,
    telegram_ok,
    write_heartbeat,
)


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


async def test_unreadable_heartbeat_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "healthy.db"
    await healthy_db(path)
    heartbeat = tmp_path / "heartbeat"
    heartbeat.write_text("not a timestamp", encoding="utf-8")

    with pytest.raises(RuntimeError, match="unreadable"):
        await check(path, heartbeat)


async def test_telegram_ok_turns_a_network_error_into_unhealthy() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await telegram_ok("123:abc", client) is False


def health_settings(tmp_path: Path, token: str = "123:abc") -> Settings:
    return Settings(
        telegram={"bot_token": token, "allowed_chat_ids": {-100}},
        app={"db_path": tmp_path / "healthy.db"},
    )


async def test_check_all_requires_a_token(tmp_path: Path) -> None:
    path = tmp_path / "healthy.db"
    await healthy_db(path)
    write_heartbeat(tmp_path / "heartbeat")

    with pytest.raises(RuntimeError, match="token is empty"):
        await _check_all(health_settings(tmp_path, token=""))


def test_main_returns_one_when_the_database_is_missing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("statisbot.health.load_settings", lambda: health_settings(tmp_path))

    assert main() == 1


def test_main_returns_zero_when_the_probe_passes(tmp_path: Path, monkeypatch) -> None:
    async def healthy(settings: Settings) -> None:
        return None

    monkeypatch.setattr("statisbot.health.load_settings", lambda: health_settings(tmp_path))
    monkeypatch.setattr("statisbot.health._check_all", healthy)

    assert main() == 0
