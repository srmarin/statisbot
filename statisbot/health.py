"""Container healthcheck.

Read-only on purpose: a health probe must not run migrations or create a
database. It answers three questions: can the bot's data be read, is the process
still ticking, and can Telegram be reached?

The heartbeat is written by the scheduler every minute to
``<db_path.parent>/heartbeat``. A readable database alone does not prove the
event loop is alive: a wedged process keeps its file open and passes every
SQLite check, so a stale heartbeat is what makes the container restart.
"""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite
import httpx

from statisbot.config import Settings, load_settings
from statisbot.domain.time import iso_utc, parse_iso_utc

HEARTBEAT_MAX_AGE = 180.0
TELEGRAM_TIMEOUT = 5.0


def write_heartbeat(path: Path, *, now: datetime | None = None) -> None:
    """Publish the current UTC instant to ``path`` atomically.

    The timestamp is written next to the target and moved into place with
    :func:`os.replace`, so a probe never reads a half-written file and a crash
    mid-write leaves the previous heartbeat intact.
    """
    instant = now or datetime.now(UTC)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(iso_utc(instant), encoding="utf-8")
    os.replace(temporary, path)  # noqa: PTH105 - atomic publish is the point


def _heartbeat_age(path: Path) -> float:
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise RuntimeError(f"heartbeat not found or unreadable: {path}") from exc
    try:
        stamp = parse_iso_utc(raw)
    except ValueError as exc:
        raise RuntimeError(f"heartbeat is unreadable: {path}") from exc
    return (datetime.now(UTC) - stamp).total_seconds()


async def check(path: Path, heartbeat: Path | None = None) -> None:
    """Prove the database is readable, and the process is alive if asked.

    ``heartbeat`` stays optional so a plain database probe (and the tests that
    existed before the heartbeat did) keeps working.
    """
    if heartbeat is not None:
        age = _heartbeat_age(heartbeat)
        if age > HEARTBEAT_MAX_AGE:
            raise RuntimeError(
                f"heartbeat is stale: {heartbeat} is {age:.0f}s old (max {HEARTBEAT_MAX_AGE:.0f}s)"
            )

    # Path checks happen in a sync helper: they are two local stat calls, but
    # keeping blocking calls out of coroutines is a cheap habit to keep.
    uri = _readonly_uri(path)
    connection = await aiosqlite.connect(uri, uri=True)
    try:
        async with connection.execute("PRAGMA quick_check") as cursor:
            row = await cursor.fetchone()
        if not row or row[0] != "ok":
            raise RuntimeError(f"integrity check failed: {row}")

        async with connection.execute("SELECT COUNT(*) FROM messages") as cursor:
            await cursor.fetchone()
    finally:
        await connection.close()


async def telegram_ok(token: str, client: httpx.AsyncClient | None = None) -> bool:
    """Whether ``getMe`` accepts ``token``.

    A supplied client lets a test drive the call through
    :class:`httpx.MockTransport`; without one, a short-lived client is created
    with a five-second timeout so a hung Telegram API cannot outlive the
    container's health timeout.
    """
    if not token:
        return False

    owned = client is None
    active = client or httpx.AsyncClient(timeout=TELEGRAM_TIMEOUT)
    try:
        response = await active.get(f"https://api.telegram.org/bot{token}/getMe")
        return response.status_code == 200
    except httpx.HTTPError:
        return False
    finally:
        if owned:
            await active.aclose()


def _readonly_uri(path: Path) -> str:
    if not path.exists():
        raise RuntimeError(f"database not found: {path}")
    return f"file:{path.resolve()}?mode=ro"


async def _check_all(settings: Settings) -> None:
    db_path = settings.app.db_path
    await check(db_path, db_path.parent / "heartbeat")

    token = settings.telegram.bot_token.get_secret_value()
    if not token:
        raise RuntimeError("telegram bot token is empty")
    async with httpx.AsyncClient(timeout=TELEGRAM_TIMEOUT) as client:
        if not await telegram_ok(token, client):
            raise RuntimeError("telegram getMe returned a non-200 response")


def main() -> int:
    settings = load_settings()
    try:
        asyncio.run(_check_all(settings))
    except Exception as exc:
        print(f"unhealthy: {exc}", file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
