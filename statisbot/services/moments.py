"""Momento del día: the message the group replied to the most.

It reads stored messages only: no new table and no LLM. A message qualifies
when it is still visible, was never edited, has text or a caption, belongs to
someone who has not opted out, and got at least ``MIN_REPLIES`` replies from
other people in the same chat.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta

from statisbot.domain.models import Message, MessageKind
from statisbot.domain.ports import MessageStore, UserStore
from statisbot.rendering.moments import moment_block
from statisbot.services.editions import EditionContext

MIN_REPLIES = 2


@dataclass(frozen=True, slots=True)
class Moment:
    message: Message
    replies: int
    repliers: int


async def find_moment(
    messages: MessageStore,
    users: UserStore,
    chat_id: int,
    day: date,
) -> Moment | None:
    return await find_most_replied(messages, users, chat_id, day, day)


async def find_most_replied(
    messages: MessageStore,
    users: UserStore,
    chat_id: int,
    start: date,
    end: date,
) -> Moment | None:
    """The most-replied quotable message written between ``start`` and ``end``."""
    # A reply to last night's message can arrive after midnight, so the next
    # day is read too. Only messages written inside the range are candidates.
    stored = await messages.for_range(chat_id, start, end + timedelta(days=1))
    return await first_quotable(rank_replied(stored, chat_id), users, start, end)


def rank_replied(stored: Sequence[Message], chat_id: int) -> list[Moment]:
    """Messages with at least ``MIN_REPLIES`` replies from others, best first."""
    by_id = {message.message_id: message for message in stored}

    replies: dict[int, int] = defaultdict(int)
    repliers: dict[int, set[int]] = defaultdict(set)
    for reply in stored:
        if reply.reply_to is None or not reply.visible or reply.kind is MessageKind.OTHER:
            continue
        # Telegram can quote a message from another chat; a same-numbered
        # message here must not be credited with it.
        if reply.reply_to_chat_id != chat_id:
            continue
        target = by_id.get(reply.reply_to)
        if target is None or target.user_id == reply.user_id:
            continue
        replies[target.message_id] += 1
        repliers[target.message_id].add(reply.user_id)

    return sorted(
        (
            Moment(message=by_id[message_id], replies=count, repliers=len(repliers[message_id]))
            for message_id, count in replies.items()
            if count >= MIN_REPLIES
        ),
        # Distinct people first, so one person arguing with themselves through
        # five replies does not beat a message three friends answered.
        key=lambda moment: (-moment.repliers, -moment.replies, moment.message.ts_utc),
    )


async def first_quotable(
    ranked: Sequence[Moment],
    users: UserStore,
    start: date,
    end: date,
) -> Moment | None:
    for moment in ranked:
        if await _quotable(moment.message, users, start, end):
            return moment
    return None


async def _quotable(message: Message, users: UserStore, start: date, end: date) -> bool:
    if not start <= message.local_date <= end or not message.visible:
        return False
    # An edited message may no longer say what people replied to.
    if message.revision > 0:
        return False
    # Media without text would be quoted as an empty shell.
    if not message.text or not message.text.strip():
        return False
    return not await users.is_opted_out(message.chat_id, message.user_id)


class MomentSection:
    """Edition section: quote the day's most-replied message, or stay silent."""

    name = "momento"
    order = 30
    optional = True

    def __init__(self, messages: MessageStore, users: UserStore) -> None:
        self._messages = messages
        self._users = users

    async def build(self, context: EditionContext) -> str | None:
        moment = await find_moment(self._messages, self._users, context.chat_id, context.day)
        if moment is None:
            return None
        return moment_block(moment.message, moment.replies, title="Momento del día")
