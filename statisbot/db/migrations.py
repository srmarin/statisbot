"""Schema migrations, applied in order and tracked with ``PRAGMA user_version``."""

from __future__ import annotations

from pathlib import Path

import aiosqlite

_SCHEMA_V1 = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
_SCHEMA_V2 = Path(__file__).with_name("schema_v2.sql").read_text(encoding="utf-8")
_SCHEMA_V3 = Path(__file__).with_name("schema_v3.sql").read_text(encoding="utf-8")

MIGRATIONS: tuple[str, ...] = (_SCHEMA_V1, _SCHEMA_V2, _SCHEMA_V3)

LATEST_VERSION = len(MIGRATIONS)


async def current_version(connection: aiosqlite.Connection) -> int:
    async with connection.execute("PRAGMA user_version") as cursor:
        row = await cursor.fetchone()
    return int(row[0]) if row else 0


async def migrate(connection: aiosqlite.Connection) -> int:
    """Bring the database up to date. Returns the resulting version.

    DDL is written with ``IF NOT EXISTS``, so re-running a half-applied
    migration is harmless; ``executescript`` commits implicitly, which is why
    the schema avoids anything that needs multi-statement atomicity.
    """
    version = await current_version(connection)
    if version > LATEST_VERSION:
        raise RuntimeError(
            f"database schema v{version} is newer than this build (v{LATEST_VERSION}); "
            "upgrade statisbot or restore a backup"
        )

    for index in range(version, LATEST_VERSION):
        await connection.executescript(MIGRATIONS[index])
        await connection.execute(f"PRAGMA user_version = {index + 1}")
        await connection.commit()

    return LATEST_VERSION
