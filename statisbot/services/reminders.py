"""One-off reminders: creation with caps, listing, cancel and delivery.

Delivery runs from a once-a-minute job (``reminders_due``) rather than one
JobQueue entry per reminder: the database is the schedule, so a restart loses
nothing and there is no in-memory state to rebuild.

Each tick:

1. drops claims older than :data:`CLAIM_TIMEOUT`. Their process died between
   claiming and deleting; the message may or may not have gone out, and a
   duplicate is worse than a miss, so they are never re-sent;
2. drops unclaimed reminders more than :data:`LATE_LIMIT` overdue (the bot was
   down for half a day; "comprar hielo" is no longer useful);
3. claims what is due, sends each one, and deletes it once Telegram accepts.

A failed send releases the claim, so the next tick (a minute later) retries.
After :data:`MAX_ATTEMPTS` failed sends the reminder is dropped and logged:
the usual causes (the bot was removed, the chat is gone) do not heal by
themselves, and a reminder an hour late is not worth retrying for.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from statisbot.db.reminders import ReminderRepository
from statisbot.domain.ports import UserStore
from statisbot.domain.reminders import (
    CLAIM_TIMEOUT,
    LATE_LIMIT,
    LATE_NOTICE,
    MAX_ATTEMPTS,
    MAX_PER_CHAT,
    MAX_PER_MEMBER,
    Reminder,
    parse_reminder,
)
from statisbot.domain.time import ChatClock
from statisbot.rendering.reminders import reminder_delivery_text

logger = logging.getLogger(__name__)

Sender = Callable[[int, str], Awaitable[None]]

# Per tick. A backlog after downtime drains over a few minutes instead of
# bursting into Telegram's flood limits.
CLAIM_BATCH = 20


@dataclass(frozen=True, slots=True)
class DeliveryReport:
    sent: int = 0
    retried: int = 0
    dropped: int = 0
    stale: int = 0
    overdue: int = 0


class ReminderService:
    def __init__(self, repo: ReminderRepository, users: UserStore, clock: ChatClock) -> None:
        self._repo = repo
        self._users = users
        self._clock = clock

    async def create(self, chat_id: int, user_id: int, raw: str) -> Reminder:
        """Parse and store a reminder. Raises ReminderError on any problem."""
        now = self._clock.now()
        request = parse_reminder(raw, now, self._clock.tz)
        reminder_id = await self._repo.add(
            chat_id,
            user_id,
            request.text,
            request.due_at,
            now=now,
            per_member=MAX_PER_MEMBER,
            per_chat=MAX_PER_CHAT,
        )
        return Reminder(
            id=reminder_id,
            chat_id=chat_id,
            user_id=user_id,
            text=request.text,
            due_at=request.due_at,
        )

    async def pending(self, chat_id: int) -> tuple[Reminder, ...]:
        return await self._repo.pending(chat_id)

    async def get(self, chat_id: int, reminder_id: int) -> Reminder | None:
        return await self._repo.get(chat_id, reminder_id)

    async def cancel(self, chat_id: int, reminder_id: int) -> bool:
        return await self._repo.cancel(chat_id, reminder_id)

    async def names(self, chat_id: int, user_ids: Sequence[int]) -> dict[int, str]:
        return await self._users.names(chat_id, sorted(set(user_ids)))

    async def deliver_due(self, chat_ids: Sequence[int], send: Sender) -> DeliveryReport:
        now = self._clock.now()
        stale = await self._repo.drop_stale_claims(now - CLAIM_TIMEOUT)
        if stale:
            logger.warning("reminders: dropped %s claims left by a dead delivery", stale)
        overdue = await self._repo.drop_overdue(now - LATE_LIMIT)
        if overdue:
            logger.warning("reminders: dropped %s reminders more than %s late", overdue, LATE_LIMIT)

        sent = retried = dropped = 0
        for reminder in await self._repo.claim_due(chat_ids, now, limit=CLAIM_BATCH):
            names = await self._users.names(reminder.chat_id, [reminder.user_id])
            text = reminder_delivery_text(
                reminder,
                names.get(reminder.user_id, ""),
                late=now - reminder.due_at > LATE_NOTICE,
            )
            try:
                await send(reminder.chat_id, text)
            except Exception:
                if reminder.attempts >= MAX_ATTEMPTS:
                    await self._repo.delete(reminder.id)
                    dropped += 1
                    logger.exception(
                        "reminders: dropping reminder %s in chat %s after %s failed sends",
                        reminder.id,
                        reminder.chat_id,
                        reminder.attempts,
                    )
                else:
                    await self._repo.release(reminder.id)
                    retried += 1
                    logger.warning(
                        "reminders: send of reminder %s failed (attempt %s/%s); retrying",
                        reminder.id,
                        reminder.attempts,
                        MAX_ATTEMPTS,
                        exc_info=True,
                    )
                continue
            await self._repo.delete(reminder.id)
            sent += 1

        return DeliveryReport(
            sent=sent, retried=retried, dropped=dropped, stale=stale, overdue=overdue
        )
