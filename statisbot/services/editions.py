"""Compose one daily post from several optional sections.

When streaks, duels, quests and reminders all want to speak at 21:00, four
separate messages is the wrong shape. A section returns its block or ``None``;
the composer orders the blocks, omits empty ones, and drops optional sections
before the post exceeds the Telegram budget.
"""

from __future__ import annotations

import logging
import random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Protocol

from statisbot.domain.time import ChatClock
from statisbot.services.scheduler import CatchUp, CatchUpMode, rng_for

logger = logging.getLogger(__name__)

TELEGRAM_BUDGET = 4_096

# Local hour of the daily edition. Sections word things for the evening ("aún
# no has escrito hoy"), so a catch-up must never deliver it in the morning.
EDITION_HOUR = 21


@dataclass(frozen=True, slots=True)
class EditionContext:
    chat_id: int
    day: date
    now: datetime
    seed: str

    def for_section(self, name: str) -> random.Random:
        """A section-specific stream, so adding a section cannot change another."""
        return rng_for(self.seed, str(self.chat_id), self.day.isoformat(), name)


class EditionSection(Protocol):
    name: str
    order: int
    optional: bool

    async def build(self, context: EditionContext) -> str | None: ...


class EditionComposer:
    def __init__(
        self,
        sections: Sequence[EditionSection],
        *,
        max_chars: int = TELEGRAM_BUDGET,
    ) -> None:
        self._sections = tuple(sections)
        self._max_chars = max_chars

    async def compose(self, context: EditionContext) -> str | None:
        entries: list[tuple[EditionSection, str]] = []
        for section in sorted(self._sections, key=lambda item: item.order):
            try:
                text = await section.build(context)
            except Exception:
                # One broken game must not silence the whole edition.
                logger.exception("edition section %s failed", section.name)
                continue
            if text:
                entries.append((section, text))

        while entries and len(_join(entries)) > self._max_chars:
            index = next(
                (
                    position
                    for position in range(len(entries) - 1, -1, -1)
                    if entries[position][0].optional
                ),
                None,
            )
            if index is None:
                break
            entries.pop(index)

        return _join(entries) or None


class EditionTask:
    """Daily edition at 21:00 local, one post per chat per day.

    Catch-up only covers today and only from 21:00 on: a restart at 23:00
    still delivers tonight's edition, but a missed edition is never replayed
    the next morning, when "today" would mean a different day.
    """

    name = "edition"
    catch_up = CatchUp(mode=CatchUpMode.LATEST)

    def __init__(self, composer: EditionComposer, clock: ChatClock) -> None:
        self._composer = composer
        self._clock = clock

    def due_periods(
        self,
        clock: ChatClock,
        now: datetime,
        *,
        catch_up: bool,
    ) -> Sequence[date]:
        if catch_up and clock.local_parts(now)[1] < EDITION_HOUR:
            return []
        return [clock.today()]

    def period_end(self, period: date) -> date:
        return period

    async def compute(
        self,
        chat_id: int,
        period: date,
        rng: random.Random,
    ) -> None:
        return None

    async def render(self, chat_id: int, period: date) -> str:
        context = EditionContext(
            chat_id=chat_id,
            day=period,
            now=self._clock.now(),
            seed=self.name,
        )
        return await self._composer.compose(context) or ""


def _join(entries: Sequence[tuple[EditionSection, str]]) -> str:
    return "\n\n".join(text for _, text in entries)
