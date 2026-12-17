"""Schema migrations, applied in order and tracked with ``PRAGMA user_version``.

Every step must be safe to re-run. A crash between the DDL and the
``user_version`` bump leaves the database at the previous version, so the next
startup replays that step. ``ALTER TABLE ... ADD COLUMN`` is not idempotent in
SQLite; replaying a raw one fails with "duplicate column name" and the bot can
never start again. Column changes therefore go through
:func:`add_column_if_missing` and :func:`drop_column_if_present`, which inspect
``PRAGMA table_info`` first.

The DDL lives in the ``schema*.sql`` files so the schema stays readable as SQL.
v1 and v2 consist only of ``IF NOT EXISTS`` statements and run through
``executescript``. v3 and v4 are executed statement by statement so the column
guards can be applied to their ``ALTER TABLE`` statements. v5 is pure
``IF NOT EXISTS`` DDL and runs through the guarded statement runner as well.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Awaitable, Callable
from pathlib import Path

import aiosqlite

_SCHEMA_V1 = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
_SCHEMA_V2 = Path(__file__).with_name("schema_v2.sql").read_text(encoding="utf-8")
_SCHEMA_V3 = Path(__file__).with_name("schema_v3.sql").read_text(encoding="utf-8")
_SCHEMA_V4 = Path(__file__).with_name("schema_v4.sql").read_text(encoding="utf-8")
_SCHEMA_V5 = Path(__file__).with_name("schema_v5.sql").read_text(encoding="utf-8")
_SCHEMA_V6 = Path(__file__).with_name("schema_v6.sql").read_text(encoding="utf-8")
_SCHEMA_V7 = Path(__file__).with_name("schema_v7.sql").read_text(encoding="utf-8")
_SCHEMA_V8 = Path(__file__).with_name("schema_v8.sql").read_text(encoding="utf-8")
_SCHEMA_V9 = Path(__file__).with_name("schema_v9.sql").read_text(encoding="utf-8")
_SCHEMA_V10 = Path(__file__).with_name("schema_v10.sql").read_text(encoding="utf-8")
_SCHEMA_V11 = Path(__file__).with_name("schema_v11.sql").read_text(encoding="utf-8")
_SCHEMA_V12 = Path(__file__).with_name("schema_v12.sql").read_text(encoding="utf-8")
_SCHEMA_V13 = Path(__file__).with_name("schema_v13.sql").read_text(encoding="utf-8")
_SCHEMA_V14 = Path(__file__).with_name("schema_v14.sql").read_text(encoding="utf-8")
_SCHEMA_V15 = Path(__file__).with_name("schema_v15.sql").read_text(encoding="utf-8")

MigrationStep = Callable[[aiosqlite.Connection], Awaitable[None]]

_IDENTIFIER = r"[A-Za-z_][A-Za-z0-9_]*"
_IDENTIFIER_RE = re.compile(rf"^{_IDENTIFIER}$")
_ADD_COLUMN_RE = re.compile(
    rf"ALTER\s+TABLE\s+(?P<table>{_IDENTIFIER})\s+"
    rf"ADD\s+COLUMN\s+(?P<column>{_IDENTIFIER})\s+(?P<definition>.+)",
    re.IGNORECASE | re.DOTALL,
)
_DROP_COLUMN_RE = re.compile(
    rf"ALTER\s+TABLE\s+(?P<table>{_IDENTIFIER})\s+"
    rf"DROP\s+COLUMN\s+(?P<column>{_IDENTIFIER})\s*",
    re.IGNORECASE | re.DOTALL,
)


def _validate_identifier(name: str) -> None:
    if not _IDENTIFIER_RE.fullmatch(name):
        raise ValueError(f"invalid SQL identifier: {name!r}")


async def table_columns(connection: aiosqlite.Connection, table: str) -> set[str]:
    """Return the column names of ``table``.

    Positional access (``row[1]``) is deliberate: migrations run before
    ``row_factory`` is guaranteed to be configured.
    """
    _validate_identifier(table)
    async with connection.execute(f"PRAGMA table_info({table})") as cursor:
        rows = await cursor.fetchall()
    return {str(row[1]) for row in rows}


async def add_column_if_missing(
    connection: aiosqlite.Connection,
    table: str,
    column: str,
    definition: str,
) -> bool:
    """Add ``column`` unless it already exists. Returns whether it was added."""
    _validate_identifier(table)
    _validate_identifier(column)
    if column in await table_columns(connection, table):
        return False
    await connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
    return True


async def drop_column_if_present(
    connection: aiosqlite.Connection,
    table: str,
    column: str,
) -> bool:
    """Drop ``column`` if it exists. Returns whether it was dropped."""
    _validate_identifier(table)
    _validate_identifier(column)
    if column not in await table_columns(connection, table):
        return False
    await connection.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
    return True


def _split_statements(script: str) -> list[str]:
    """Split a SQL script into statements, ignoring trailing comments.

    ``sqlite3.complete_statement`` understands quoting and comments, so this
    does not break on semicolons inside string literals the way ``str.split``
    would.
    """
    statements: list[str] = []
    buffer = ""
    for line in script.splitlines(keepends=True):
        buffer += line
        if sqlite3.complete_statement(buffer):
            statements.append(buffer.strip())
            buffer = ""
    leftover = buffer.strip()
    if leftover and not leftover.startswith("--"):
        statements.append(leftover)
    return statements


def _statement_body(statement: str) -> str:
    """Drop leading comment and blank lines so classification sees the SQL."""
    lines = statement.splitlines()
    while lines and (not lines[0].strip() or lines[0].lstrip().startswith("--")):
        lines.pop(0)
    return "\n".join(lines).strip().rstrip().removesuffix(";")


async def _apply_schema(connection: aiosqlite.Connection, script: str) -> None:
    for statement in _split_statements(script):
        sql = _statement_body(statement)
        if match := _ADD_COLUMN_RE.fullmatch(sql):
            definition = " ".join(match["definition"].split())
            await add_column_if_missing(connection, match["table"], match["column"], definition)
        elif match := _DROP_COLUMN_RE.fullmatch(sql):
            await drop_column_if_present(connection, match["table"], match["column"])
        else:
            await connection.execute(sql)


async def _migrate_v1(connection: aiosqlite.Connection) -> None:
    await connection.executescript(_SCHEMA_V1)


async def _migrate_v2(connection: aiosqlite.Connection) -> None:
    await connection.executescript(_SCHEMA_V2)


async def _migrate_v3(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V3)


async def _migrate_v4(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V4)


async def _migrate_v5(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V5)


async def _migrate_v6(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V6)


async def _migrate_v7(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V7)


async def _migrate_v8(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V8)


async def _migrate_v9(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V9)


async def _migrate_v10(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V10)


async def _migrate_v11(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V11)


async def _migrate_v12(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V12)


async def _migrate_v13(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V13)


async def _migrate_v14(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V14)


async def _migrate_v15(connection: aiosqlite.Connection) -> None:
    await _apply_schema(connection, _SCHEMA_V15)


MIGRATIONS: tuple[MigrationStep, ...] = (
    _migrate_v1,
    _migrate_v2,
    _migrate_v3,
    _migrate_v4,
    _migrate_v5,
    _migrate_v6,
    _migrate_v7,
    _migrate_v8,
    _migrate_v9,
    _migrate_v10,
    _migrate_v11,
    _migrate_v12,
    _migrate_v13,
    _migrate_v14,
    _migrate_v15,
)

LATEST_VERSION = len(MIGRATIONS)


async def current_version(connection: aiosqlite.Connection) -> int:
    async with connection.execute("PRAGMA user_version") as cursor:
        row = await cursor.fetchone()
    return int(row[0]) if row else 0


async def migrate(connection: aiosqlite.Connection, target: int | None = None) -> int:
    """Bring the database up to date. Returns the resulting version.

    ``target`` exists for tests and maintenance: it stops after the given
    version, which is how a half-applied schema can be simulated. The default
    is to apply every known migration.

    ``user_version`` is written only after a step succeeds, and each step is
    committed before the next one starts, so the version always describes what
    is actually on disk.
    """
    version = await current_version(connection)
    if version > LATEST_VERSION:
        raise RuntimeError(
            f"database schema v{version} is newer than this build (v{LATEST_VERSION}); "
            "upgrade statisbot or restore a backup"
        )

    stop = LATEST_VERSION if target is None else target
    if not 0 <= stop <= LATEST_VERSION:
        raise ValueError(
            f"target schema v{stop} is outside the supported range 0..{LATEST_VERSION}"
        )

    for index in range(version, stop):
        await MIGRATIONS[index](connection)
        await connection.execute(f"PRAGMA user_version = {index + 1}")
        await connection.commit()

    return await current_version(connection)
