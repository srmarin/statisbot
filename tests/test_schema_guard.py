"""The ownership registry must cover every table that holds personal data."""

from __future__ import annotations

from statisbot.db.privacy import schema_problems


async def test_every_table_is_registered(db) -> None:
    assert await schema_problems(db) == []


async def test_guard_reports_an_unregistered_user_table(db) -> None:
    await db.execute(
        """
        CREATE TABLE leak (
            chat_id INTEGER,
            user_id INTEGER,
            local_date TEXT
        )
        """
    )

    problems = await schema_problems(db)

    assert any("leak" in problem and "not registered" in problem for problem in problems)
