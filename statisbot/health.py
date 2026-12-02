"""Container healthcheck.

Read-only on purpose: a health probe must not run migrations or create a
database. It answers one question: can the bot's data be read and is it sane?
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import aiosqlite

from statisbot.config import load_settings


async def check(path: Path) -> None:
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


def _readonly_uri(path: Path) -> str:
    if not path.exists():
        raise RuntimeError(f"database not found: {path}")
    return f"file:{path.resolve()}?mode=ro"


def main() -> int:
    settings = load_settings()
    try:
        asyncio.run(check(settings.app.db_path))
    except Exception as exc:
        print(f"unhealthy: {exc}", file=sys.stderr)
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
