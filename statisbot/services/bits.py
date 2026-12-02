"""Small recurring bits: mapa de calor, palabra de la semana, modo silencio.

All three read data the bot already keeps and add no table:

- the heatmap counts activity-ledger events (text-free, outlives retention);
- the palabra de la semana tokenises stored messages with the same rules as
  Wrapped (:mod:`statisbot.domain.words`);
- modo silencio derives the quiet period from the last message timestamp and
  claims it in ``job_runs``, so it fires at most once per period even across
  restarts, and quotes only what the momento del día could quote.

Each one is switched off on its own in ``[bits]``.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Awaitable, Callable, Sequence
from datetime import date, datetime, timedelta

from statisbot.config import BitsConfig
from statisbot.db.silence import LastMessageRepository
from statisbot.domain.heatmap import Grid, heat_grid
from statisbot.domain.models import Message
from statisbot.domain.ports import ActivityStore, JobRunStore, MessageStore, UserStore
from statisbot.domain.silence import period_key, silence_due
from statisbot.domain.time import ChatClock
from statisbot.domain.words import LAUGH, top_words
from statisbot.rendering.bits import (
    silence_canned_text,
    silence_quote_text,
    word_of_week_section,
)
from statisbot.services.moments import Moment, first_quotable
from statisbot.services.scheduler import rng_for

logger = logging.getLogger(__name__)

# The winner plus two runners-up.
WORDS_SHOWN = 3
# The folded laugh would win every week; it is not news.
WORD_EXCLUDE = frozenset({LAUGH})

# How far back the last message is looked for. A chat quiet for longer has
# already had its nudge for that period.
SILENCE_LOOKBACK = timedelta(days=7)
# "Old" quotes: at least a week old, at most a year.
QUOTE_MIN_AGE_DAYS = 7
QUOTE_MAX_AGE_DAYS = 365
# Too short to be a memorable quote ("ok", "jajaja").
QUOTE_MIN_CHARS = 12

Sender = Callable[[int, str], Awaitable[None]]


# -- mapa de calor -------------------------------------------------------------


class HeatmapService:
    def __init__(self, activity: ActivityStore, clock: ChatClock) -> None:
        self._activity = activity
        self._clock = clock

    async def grid(self, chat_id: int, start: date, end: date) -> Grid:
        events = await self._activity.events_for_range(chat_id, start, end, self._clock)
        return heat_grid((event.ts_utc for event in events), self._clock)


# -- palabra de la semana ------------------------------------------------------


class WordOfWeekService:
    def __init__(self, messages: MessageStore, users: UserStore) -> None:
        self._messages = messages
        self._users = users

    async def words(self, chat_id: int, start: date, end: date) -> tuple[tuple[str, int], ...]:
        """Most repeated words between ``start`` and ``end``, winner first.

        Like Wrapped: visible messages only, never from someone who opted out.
        Nothing after ``end`` is read, so a late render gives the same word.
        """
        stored = await self._messages.for_range(chat_id, start, end)
        opted_out: dict[int, bool] = {}
        texts: list[str] = []
        for message in stored:
            if not message.visible or not message.text:
                continue
            if message.user_id not in opted_out:
                opted_out[message.user_id] = await self._users.is_opted_out(
                    chat_id, message.user_id
                )
            if not opted_out[message.user_id]:
                texts.append(message.text)
        return top_words(texts, WORDS_SHOWN, exclude=WORD_EXCLUDE)


class WordOfWeekSection:
    """The weekly report's "palabra de la semana" block."""

    name = "palabra"

    def __init__(self, service: WordOfWeekService) -> None:
        self._service = service

    async def build(self, chat_id: int, week_start: date) -> str | None:
        words = await self._service.words(chat_id, week_start, week_start + timedelta(days=6))
        return word_of_week_section(words)


# -- modo silencio -------------------------------------------------------------


class SilenceService:
    def __init__(
        self,
        last_seen: LastMessageRepository,
        messages: MessageStore,
        users: UserStore,
        jobs: JobRunStore,
        clock: ChatClock,
        config: BitsConfig,
        *,
        chat_ids: Sequence[int],
        retention_days: int,
    ) -> None:
        self._last_seen = last_seen
        self._messages = messages
        self._users = users
        self._jobs = jobs
        self._clock = clock
        self._config = config
        self._chat_ids = tuple(sorted(chat_ids))
        self._retention_days = retention_days

    async def check(self, send: Sender, now: datetime | None = None) -> int:
        """Nudge every opted-in chat whose quiet period is due. Returns how many."""
        moment = now or self._clock.now()
        sent = 0
        for chat_id in self._chat_ids:
            try:
                if await self._check_chat(chat_id, moment, send):
                    sent += 1
            except Exception:
                logger.exception("silence check failed for chat %s", chat_id)
        return sent

    async def _check_chat(self, chat_id: int, now: datetime, send: Sender) -> bool:
        last = await self._last_seen.last_message_at(chat_id, now - SILENCE_LOOKBACK)
        if last is None:
            return False
        config = self._config
        if not silence_due(
            last,
            now,
            self._clock.tz,
            hours=config.silence_hours,
            wake_hour=config.silence_wake_hour,
            sleep_hour=config.silence_sleep_hour,
        ):
            return False

        # The quiet period is named after the message that started it, so a
        # new message opens a new period and nothing else does.
        key = period_key(chat_id, last)
        run_date = self._clock.local_date(last)
        if not await self._jobs.try_acquire(key, run_date, now):
            return False
        try:
            rng = rng_for(key)
            text = await self.render(chat_id, last, now, rng)
            await send(chat_id, text)
        except Exception:
            # Release so the next tick retries the same period.
            await self._jobs.release(key, run_date)
            raise
        await self._jobs.mark_done(key, run_date, now)
        return True

    async def render(self, chat_id: int, last: datetime, now: datetime, rng: random.Random) -> str:
        hours = int((now - last).total_seconds() // 3600)
        quote = await self.old_quote(chat_id, self._clock.local_date(now), rng)
        if quote is not None:
            return silence_quote_text(quote, hours)
        return silence_canned_text(hours, rng)

    async def old_quote(self, chat_id: int, today: date, rng: random.Random) -> Message | None:
        """A random quotable message from a week to a year ago, if retention kept one.

        Quotable means what the momento del día would quote: visible, never
        edited, with text, from someone who has not opted out. /forget already
        deleted the rest.
        """
        max_age = min(QUOTE_MAX_AGE_DAYS, self._retention_days)
        start = today - timedelta(days=max_age)
        end = today - timedelta(days=QUOTE_MIN_AGE_DAYS)
        if start > end:
            return None
        stored = await self._messages.for_range(chat_id, start, end)
        candidates = [
            Moment(message=message, replies=0, repliers=0)
            for message in stored
            if message.text and len(message.text.strip()) >= QUOTE_MIN_CHARS
        ]
        rng.shuffle(candidates)
        found = await first_quotable(candidates, self._users, start, end)
        return None if found is None else found.message
