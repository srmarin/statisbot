"""Shared report builders used by /stats and the scheduled jobs."""

from __future__ import annotations

from datetime import UTC, date, datetime

from statisbot.db.repositories import MessageRepository
from statisbot.services.reports import day_report_for, week_report_for

CHAT_ID = -100
MONDAY = date(2026, 6, 1)


async def test_day_report_for_renders_the_day(db, make_message) -> None:
    repo = MessageRepository(db)
    await repo.insert_many(
        [
            make_message(
                message_id=1,
                user_id=1,
                username="Pablo",
                ts_utc=datetime(2026, 6, 1, 10, tzinfo=UTC),
            ),
            make_message(
                message_id=2,
                user_id=2,
                username="Ana",
                ts_utc=datetime(2026, 6, 1, 11, tzinfo=UTC),
            ),
            # Another day must not leak into the report.
            make_message(
                message_id=3,
                user_id=1,
                username="Pablo",
                ts_utc=datetime(2026, 6, 2, 10, tzinfo=UTC),
            ),
        ]
    )

    report = await day_report_for(repo, CHAT_ID, MONDAY)

    assert "Resumen del chat diario" in report
    assert "01/06/2026" in report
    assert "<b>Total:</b> 2 mensajes" in report
    assert "Personas activas:</b> 2" in report
    assert "Pablo" in report and "Ana" in report


async def test_week_report_for_covers_start_plus_six_days(db, make_message) -> None:
    repo = MessageRepository(db)
    await repo.insert_many(
        [
            make_message(
                message_id=1,
                user_id=1,
                username="Pablo",
                ts_utc=datetime(2026, 6, 1, 10, tzinfo=UTC),
            ),
            make_message(
                message_id=2,
                user_id=2,
                username="Ana",
                ts_utc=datetime(2026, 6, 3, 10, tzinfo=UTC),
            ),
            # The next Monday belongs to the following week.
            make_message(
                message_id=3,
                user_id=2,
                username="Ana",
                ts_utc=datetime(2026, 6, 8, 10, tzinfo=UTC),
            ),
        ]
    )

    report = await week_report_for(repo, CHAT_ID, MONDAY)

    assert "Resumen del chat semanal" in report
    assert "01/06/2026 – 07/06/2026" in report  # noqa: RUF001 - en dash is intentional
    assert "<b>Total:</b> 2 mensajes" in report
    assert "Pablo" in report and "Ana" in report
    # Monday and Wednesday have one message each; Tuesday is silent.
    assert "<code>lunes" in report
    assert "<code>miércoles" in report
