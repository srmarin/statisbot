"""A small scheduled-task runner.

Reports, editions and future games share the same delivery contract:

1. claim a stable ``(task, chat, period)`` key;
2. compute and persist state before sending;
3. render from that persisted state;
4. mark the run done only after Telegram accepts the message.

The task owns its cadence, catch-up policy and rendering. The runner owns the
claim/release/mark-done dance, so no feature has to reimplement it.
"""

from __future__ import annotations

import hashlib
import logging
import random
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from enum import StrEnum
from typing import Protocol

from statisbot.domain.ports import JobRunStore
from statisbot.domain.time import ChatClock

logger = logging.getLogger(__name__)

Sender = Callable[[int, str], Awaitable[None]]


class CatchUpMode(StrEnum):
    LATEST = "latest"  # one missed period, usually yesterday
    WINDOW = "window"  # a bounded window, e.g. Monday/Tuesday for the week
    NONE = "none"  # never replay; a duel must not be awarded late


@dataclass(frozen=True, slots=True)
class CatchUp:
    mode: CatchUpMode = CatchUpMode.LATEST
    max_age: timedelta | None = None


class ScheduledTask(Protocol):
    name: str
    catch_up: CatchUp

    def due_periods(
        self,
        clock: ChatClock,
        now: datetime,
        *,
        catch_up: bool,
    ) -> Sequence[date]: ...

    def period_end(self, period: date) -> date: ...

    async def compute(
        self,
        chat_id: int,
        period: date,
        rng: random.Random,
    ) -> None: ...

    async def render(self, chat_id: int, period: date) -> str: ...


def rng_for(*parts: str) -> random.Random:
    """Stable RNG for a task/chat/period.

    Python's ``hash()`` is salted per process, so a restart would reshuffle
    pairings. BLAKE2 is deterministic across processes and platforms. The
    persisted game state is still the real guarantee; the seed only makes a
    fresh compute reproducible.
    """
    digest = hashlib.blake2b("|".join(parts).encode(), digest_size=8).digest()
    return random.Random(int.from_bytes(digest, "big"))


class Scheduler:
    def __init__(
        self,
        jobs: JobRunStore,
        chat_ids: Sequence[int],
        clock: ChatClock,
    ) -> None:
        self._jobs = jobs
        self._chat_ids = tuple(sorted(chat_ids))
        self._clock = clock

    async def run(self, task: ScheduledTask, send: Sender) -> None:
        now = self._clock.now()
        periods = task.due_periods(self._clock, now, catch_up=False)
        await self._deliver(task, periods, send, now)

    async def catch_up(self, task: ScheduledTask, send: Sender) -> None:
        if task.catch_up.mode is CatchUpMode.NONE:
            return
        now = self._clock.now()
        today = self._clock.today()
        periods = list(task.due_periods(self._clock, now, catch_up=True))
        if task.catch_up.max_age is not None:
            # Age is measured from the end of the period: a weekly report that
            # ended yesterday is one day old, even though it started a week ago.
            periods = [
                period
                for period in periods
                if today - task.period_end(period) <= task.catch_up.max_age
            ]
        await self._deliver(task, periods, send, now)

    async def _deliver(
        self,
        task: ScheduledTask,
        periods: Sequence[date],
        send: Sender,
        now: datetime,
    ) -> None:
        for chat_id in self._chat_ids:
            for period in periods:
                key = f"{task.name}:{chat_id}"
                last = await self._jobs.last_run(key)
                if last is not None and last >= period:
                    continue
                if not await self._jobs.try_acquire(key, period, now):
                    continue

                try:
                    rng = rng_for(task.name, str(chat_id), period.isoformat())
                    await task.compute(chat_id, period, rng)
                    text = await task.render(chat_id, period)
                    if text:
                        await send(chat_id, text)
                except Exception:
                    logger.exception(
                        "%s failed for chat %s period %s; releasing the claim",
                        task.name,
                        chat_id,
                        period,
                    )
                    try:
                        await self._jobs.release(key, period)
                    except Exception:
                        logger.exception(
                            "could not release %s claim for chat %s", task.name, chat_id
                        )
                    continue

                try:
                    await self._jobs.mark_done(key, period, now)
                except Exception:
                    # The message is already out. Leaving the claim is
                    # deliberate: a retry after a restart duplicates one
                    # message, while releasing it silently marks an
                    # undelivered run as done.
                    logger.exception("%s sent to chat %s but not marked done", task.name, chat_id)
