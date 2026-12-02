"""End-to-end: Telegram object -> storage -> report.

This is the test that would have caught the original timezone bug: a message
sent at 23:30 local time must appear in that day's report, at 23:00.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from types import SimpleNamespace

from statisbot.domain.stats import summarize_day
from statisbot.domain.time import ChatClock
from statisbot.rendering.reports import day_report
from statisbot.services.ingest import to_message

MADRID = ChatClock("Europe/Madrid")


def telegram_message(
    message_id: int, when: datetime, *, name: str = "Pablo", username: str = "pablo"
):
    return SimpleNamespace(
        message_id=message_id,
        from_user=SimpleNamespace(
            id=42, full_name=name, first_name=name, last_name=None, username=username
        ),
        date=when,
        text=f"mensaje {message_id}",
        caption=None,
        sticker=None,
        animation=None,
        photo=None,
        video=None,
        video_note=None,
        voice=None,
        audio=None,
        document=None,
        reply_to_message=None,
    )


def message_or_fail(chat_id: int, payload, clock: ChatClock = MADRID):
    message = to_message(chat_id, payload, clock)
    assert message is not None
    return message


async def test_late_night_message_lands_on_the_right_local_day(repo) -> None:
    # 21:30 UTC = 23:30 Madrid on 1 June; 22:30 UTC = 00:30 Madrid on 2 June.
    await repo.insert_many(
        [
            message_or_fail(-100, telegram_message(1, datetime(2026, 6, 1, 21, 30, tzinfo=UTC))),
            message_or_fail(-100, telegram_message(2, datetime(2026, 6, 1, 22, 30, tzinfo=UTC))),
        ]
    )

    first = await repo.for_day(-100, date(2026, 6, 1))
    second = await repo.for_day(-100, date(2026, 6, 2))

    assert [message.message_id for message in first] == [1]
    assert [message.message_id for message in second] == [2]

    report = day_report(summarize_day(date(2026, 6, 1), first))
    assert "<code>23:00</code>" in report
    assert "Pablo" in report


async def test_duplicate_delivery_does_not_double_count(repo) -> None:
    message = message_or_fail(-100, telegram_message(1, datetime(2026, 6, 1, 10, 0, tzinfo=UTC)))

    first = await repo.insert_many([message])
    second = await repo.insert_many([message])

    assert first.inserted == 1
    assert second.inserted == 0
    assert (await repo.for_day(-100, date(2026, 6, 1)))[0].local_hour == 12


async def test_report_contains_no_unescaped_display_names(repo) -> None:
    message = message_or_fail(
        -100,
        telegram_message(
            1, datetime(2026, 6, 1, 10, 0, tzinfo=UTC), name="<b>Pablo</b>", username="pablo"
        ),
    )
    await repo.insert_many([message])

    report = day_report(summarize_day(date(2026, 6, 1), await repo.for_day(-100, date(2026, 6, 1))))
    assert "<b>Pablo</b>" not in report
    assert "&lt;b&gt;Pablo&lt;/b&gt;" in report
