"""Claim, compute, render, send and catch-up semantics."""

from __future__ import annotations

import random
from datetime import UTC, date, datetime, time, timedelta
from types import SimpleNamespace

from statisbot.db.repositories import JobRunRepository
from statisbot.services.reports import WeeklyReportTask
from statisbot.services.scheduler import (
    CatchUp,
    CatchUpMode,
    Scheduler,
    rng_for,
)

CHAT_ID = -100
PERIOD = date(2026, 6, 1)


class FixedClock:
    def __init__(self, day: date) -> None:
        self.day = day

    def now(self) -> datetime:
        return datetime.combine(self.day, time(12), tzinfo=UTC)

    def today(self) -> date:
        return self.day

    def week_start(self, day: date) -> date:
        return day - timedelta(days=day.weekday())


class RecordingTask:
    name = "test"
    catch_up = CatchUp(mode=CatchUpMode.LATEST)

    def __init__(self, periods: list[date]) -> None:
        self.periods = periods
        self.events: list[tuple[str, object]] = []

    def due_periods(
        self,
        clock: FixedClock,
        now: datetime,
        *,
        catch_up: bool,
    ) -> list[date]:
        return self.periods

    def period_end(self, period: date) -> date:
        return period

    async def compute(
        self,
        chat_id: int,
        period: date,
        rng: random.Random,
    ) -> None:
        self.events.append(("compute", (chat_id, period)))

    async def render(self, chat_id: int, period: date) -> str:
        self.events.append(("render", (chat_id, period)))
        return "hola"


async def test_compute_and_render_happen_before_send(db) -> None:
    task = RecordingTask([PERIOD])
    scheduler = Scheduler(JobRunRepository(db), [CHAT_ID], FixedClock(PERIOD))
    sent: list[tuple[int, str]] = []

    async def send(chat_id: int, text: str) -> None:
        task.events.append(("send", (chat_id, text)))
        sent.append((chat_id, text))

    await scheduler.run(task, send)

    assert [event[0] for event in task.events] == ["compute", "render", "send"]
    assert sent == [(CHAT_ID, "hola")]
    assert await JobRunRepository(db).last_run(f"test:{CHAT_ID}") == PERIOD


async def test_send_failure_releases_the_claim_for_a_retry(db) -> None:
    task = RecordingTask([PERIOD])
    jobs = JobRunRepository(db)
    scheduler = Scheduler(jobs, [CHAT_ID], FixedClock(PERIOD))

    async def fail(chat_id: int, text: str) -> None:
        raise RuntimeError("telegram is down")

    await scheduler.run(task, fail)

    assert await jobs.last_run(f"test:{CHAT_ID}") is None
    assert await db.scalar("SELECT COUNT(*) FROM job_runs") == 0

    sent: list[tuple[int, str]] = []

    async def succeed(chat_id: int, text: str) -> None:
        sent.append((chat_id, text))

    await scheduler.run(task, succeed)
    assert sent == [(CHAT_ID, "hola")]
    assert await jobs.last_run(f"test:{CHAT_ID}") == PERIOD


async def test_catch_up_none_is_never_replayed(db) -> None:
    task = RecordingTask([PERIOD])
    task.catch_up = CatchUp(mode=CatchUpMode.NONE)
    scheduler = Scheduler(JobRunRepository(db), [CHAT_ID], FixedClock(PERIOD))

    async def send(chat_id: int, text: str) -> None:
        task.events.append(("send", (chat_id, text)))

    await scheduler.catch_up(task, send)

    assert task.events == []


async def test_catch_up_drops_periods_older_than_max_age(db) -> None:
    today = date(2026, 6, 3)
    old = today - timedelta(days=5)
    task = RecordingTask([old, today])
    task.catch_up = CatchUp(mode=CatchUpMode.WINDOW, max_age=timedelta(days=1))
    scheduler = Scheduler(JobRunRepository(db), [CHAT_ID], FixedClock(today))
    sent: list[str] = []

    async def send(chat_id: int, text: str) -> None:
        sent.append(text)

    # The task returns both; the scheduler filters the old one.
    await scheduler.catch_up(task, send)

    assert sent == ["hola"]
    assert await JobRunRepository(db).last_run(f"test:{CHAT_ID}") == today


def test_rng_is_stable_across_calls() -> None:
    first = rng_for("duel", "-100", "2026-06-01").getstate()
    second = rng_for("duel", "-100", "2026-06-01").getstate()
    other = rng_for("duel", "-100", "2026-06-02").getstate()

    assert first == second
    assert first != other


def test_weekly_catch_up_on_tuesday_targets_the_completed_week() -> None:
    task = WeeklyReportTask(SimpleNamespace())
    tuesday = FixedClock(date(2026, 6, 2))

    periods = task.due_periods(tuesday, tuesday.now(), catch_up=True)

    assert periods == [date(2026, 5, 25)]


def test_weekly_live_and_catch_up_windows() -> None:
    task = WeeklyReportTask(SimpleNamespace())
    monday = FixedClock(date(2026, 6, 1))
    wednesday = FixedClock(date(2026, 6, 3))

    assert task.due_periods(monday, monday.now(), catch_up=False) == [date(2026, 5, 25)]
    assert task.due_periods(wednesday, wednesday.now(), catch_up=False) == []
    assert task.due_periods(wednesday, wednesday.now(), catch_up=True) == []
