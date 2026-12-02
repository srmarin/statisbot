"""Tal día como hoy: a message from the same local date one year ago.

It reads stored messages only: no new table, no LLM. The most-replied message
of that day wins, through the same filters as the Momento del día (visible,
never edited, has text, author not opted out). When nobody replied enough,
a quotable message of that day is picked with a seed made of the chat and the
date, so ``/taldia`` and the 21:00 edition agree all day long.

It only sees what retention still keeps: a day older than ``retention_days``
is treated as gone even if the nightly prune has not run yet.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, timedelta

from statisbot.domain.models import Message, MessageKind
from statisbot.domain.ports import MessageStore, UserStore
from statisbot.rendering.onthisday import on_this_day_block
from statisbot.services.editions import EditionContext
from statisbot.services.moments import Moment, find_most_replied, first_quotable


@dataclass(frozen=True, slots=True)
class OnThisDay:
    message: Message
    day: date
    # Zero when it is the seeded fallback rather than the most-replied one.
    replies: int


def year_ago(today: date) -> date:
    """The same local date one year earlier; 29 February falls back to the 28th."""
    try:
        return today.replace(year=today.year - 1)
    except ValueError:
        return today.replace(year=today.year - 1, day=28)


def within_retention(today: date, day: date, retention_days: int) -> bool:
    """Whether retention still keeps ``day`` (it prunes before ``today - N``)."""
    return day >= today - timedelta(days=retention_days)


def _seeded_key(chat_id: int, day: date, message: Message) -> bytes:
    # A per-message hash, not a shuffled list: a deletion or /forget removes
    # one candidate without reshuffling which of the rest comes first.
    raw = f"taldia|{chat_id}|{day.isoformat()}|{message.message_id}".encode()
    return hashlib.blake2b(raw, digest_size=8).digest()


async def find_on_this_day(
    messages: MessageStore,
    users: UserStore,
    chat_id: int,
    today: date,
    *,
    retention_days: int,
) -> OnThisDay | None:
    day = year_ago(today)
    if not within_retention(today, day, retention_days):
        return None

    best = await find_most_replied(messages, users, chat_id, day, day)
    if best is not None:
        return OnThisDay(message=best.message, day=day, replies=best.replies)

    stored = await messages.for_day(chat_id, day)
    candidates = sorted(
        (
            message
            for message in stored
            if message.kind is not MessageKind.OTHER
            # A bare command a year later is noise, not history.
            and not (message.text or "").lstrip().startswith("/")
        ),
        key=lambda message: _seeded_key(chat_id, day, message),
    )
    pick = await first_quotable(
        [Moment(message=message, replies=0, repliers=0) for message in candidates],
        users,
        day,
        day,
    )
    if pick is None:
        return None
    return OnThisDay(message=pick.message, day=day, replies=0)


class OnThisDaySection:
    """Edition section: a message from a year ago, or nothing at all."""

    name = "taldia"
    order = 33
    optional = True

    def __init__(self, messages: MessageStore, users: UserStore, retention_days: int) -> None:
        self._messages = messages
        self._users = users
        self._retention_days = retention_days

    async def build(self, context: EditionContext) -> str | None:
        found = await find_on_this_day(
            self._messages,
            self._users,
            context.chat_id,
            context.day,
            retention_days=self._retention_days,
        )
        if found is None:
            return None
        return on_this_day_block(found.message, found.day, found.replies)
