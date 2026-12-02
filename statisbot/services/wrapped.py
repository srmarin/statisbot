"""Statisbot Wrapped: gather the recap from the ledger and stored messages.

No new table and no LLM: durable counts come from the activity ledger and its
rollup, text-based metrics from the messages retention still keeps. The
most-replied message reuses the Momento del día selection, so the same
visibility, edit and opt-out filters apply and a forgotten or pruned message
can never be quoted.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta

from statisbot.domain.ports import ActivityStore, MessageStore, PrefsStore, UserStore
from statisbot.domain.time import ChatClock
from statisbot.domain.words import top_words
from statisbot.domain.wrapped import (
    TOP_MEMBERS,
    Period,
    Wrapped,
    busiest_day,
    find_couple,
    longest_thread,
    media_breakdown,
    rank_members,
    retained_window,
    top_hours,
)
from statisbot.services.moments import first_quotable, rank_replied


class WrappedService:
    def __init__(
        self,
        messages: MessageStore,
        users: UserStore,
        prefs: PrefsStore,
        activity: ActivityStore,
        clock: ChatClock,
        *,
        retention_days: int,
        stats_retention_days: int | None,
    ) -> None:
        self._messages = messages
        self._users = users
        self._prefs = prefs
        self._activity = activity
        self._clock = clock
        self._retention_days = retention_days
        self._stats_retention_days = stats_retention_days

    async def build(self, chat_id: int, period: Period, today: date) -> Wrapped:
        stats_window = retained_window(period, today, self._stats_retention_days)
        text_window = retained_window(period, today, self._retention_days)
        wrapped = Wrapped(
            period=period,
            stats_window=stats_window,
            text_window=text_window,
            retention_days=self._retention_days,
        )
        if stats_window is None:
            return wrapped

        start, end = stats_window
        days = await self._activity.for_range(chat_id, start, end)
        events = await self._activity.events_for_range(chat_id, start, end, self._clock)

        # The rollup already drops /forget and /progreso off; checking again
        # covers the gap between a preference change and the rebuild.
        participants = await self._participants(
            chat_id, {row.user_id for row in days} | {event.user_id for event in events}
        )
        days = tuple(row for row in days if row.user_id in participants)
        events = tuple(event for event in events if event.user_id in participants)

        members = rank_members(days)
        couple = find_couple(
            (event.user_id, event.reply_to_user_id)
            for event in events
            if event.reply_to_user_id is not None and event.reply_to_user_id in participants
        )

        words: tuple[tuple[str, int], ...] = ()
        thread = None
        most_replied = None
        most_replied_count = 0
        if text_window is not None:
            text_start, text_end = text_window
            # The day after is read only so late replies can count towards
            # a message from the last day; it is never a candidate itself.
            stored = await self._messages.for_range(
                chat_id, text_start, text_end + timedelta(days=1)
            )
            visible_authors = await self._visible_authors(chat_id, {m.user_id for m in stored})
            in_window = [
                m
                for m in stored
                if text_start <= m.local_date <= text_end and m.user_id in visible_authors
            ]
            words = top_words(m.text for m in in_window if m.text)
            thread = longest_thread(in_window, chat_id)
            moment = await first_quotable(
                rank_replied(stored, chat_id), self._users, text_start, text_end
            )
            if moment is not None:
                most_replied, most_replied_count = moment.message, moment.replies

        shown = [line.user_id for line in members[:TOP_MEMBERS]]
        if couple is not None:
            shown += [couple.first, couple.second]
        if thread is not None:
            shown.append(thread.root.user_id)
        names = await self._users.names(chat_id, sorted(set(shown)))

        return Wrapped(
            period=period,
            stats_window=stats_window,
            text_window=text_window,
            retention_days=self._retention_days,
            total_messages=sum(row.activity.messages for row in days),
            active_members=len(members),
            active_days=len({row.local_date for row in days if row.activity.messages > 0}),
            media=media_breakdown(event.kind for event in events),
            members=members[:TOP_MEMBERS],
            busiest_day=busiest_day(days),
            hours=top_hours(self._clock.local_hour(event.ts_utc) for event in events),
            couple=couple,
            words=words,
            thread=thread,
            most_replied=most_replied,
            most_replied_count=most_replied_count,
            names=names,
        )

    async def _participants(self, chat_id: int, user_ids: set[int]) -> frozenset[int]:
        progression_off = await self._prefs.users_with(chat_id, "progression", "off")
        visible = await self._visible_authors(chat_id, user_ids - progression_off)
        return frozenset(visible)

    async def _visible_authors(self, chat_id: int, user_ids: Iterable[int]) -> set[int]:
        return {
            user_id for user_id in user_ids if not await self._users.is_opted_out(chat_id, user_id)
        }
