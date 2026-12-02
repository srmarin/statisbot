"""Ports the handlers depend on.

These Protocols describe the storage surface, not a particular implementation.
The composition root wires the SQLite repositories; tests can pass a fake
without importing the database layer.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Protocol

from statisbot.domain.activity import ActivityEvent, MemberActivity, MemberDayActivity
from statisbot.domain.models import IngestResult, Message, UserCount
from statisbot.domain.privacy import ForgetReport, ProgressionReport, RetentionReport
from statisbot.domain.time import ChatClock


class MessageStore(Protocol):
    async def insert_many(self, messages: Sequence[Message]) -> IngestResult: ...

    async def for_range(self, chat_id: int, start: date, end: date) -> list[Message]: ...

    async def for_day(self, chat_id: int, day: date) -> list[Message]: ...

    async def for_window(
        self,
        chat_id: int,
        start: datetime,
        end: datetime,
    ) -> list[Message]: ...

    async def count(self, chat_id: int) -> int: ...

    async def apply_edit(
        self,
        chat_id: int,
        message_id: int,
        new_text: str,
        edited_at: datetime,
    ) -> bool: ...

    async def counts_by_user(
        self,
        chat_id: int,
        start: date | None = None,
        end: date | None = None,
    ) -> tuple[UserCount, ...]: ...


class UserStore(Protocol):
    async def touch(
        self,
        chat_id: int,
        user_id: int,
        username: str,
        handle: str | None,
        seen_at: datetime,
    ) -> None: ...

    async def is_opted_out(self, chat_id: int, user_id: int) -> bool: ...

    async def set_opted_out(
        self,
        chat_id: int,
        user_id: int,
        username: str,
        handle: str | None,
        opted_out: bool,
    ) -> None: ...

    async def resolve(self, chat_id: int, needle: str) -> tuple[int, str] | None: ...

    async def names(self, chat_id: int, user_ids: Sequence[int]) -> dict[int, str]: ...

    async def handles(self, chat_id: int) -> tuple[str, ...]: ...


class JobRunStore(Protocol):
    async def try_acquire(self, job_name: str, run_date: date, now: datetime) -> bool: ...

    async def mark_done(self, job_name: str, run_date: date, now: datetime) -> None: ...

    async def release(self, job_name: str, run_date: date) -> None: ...

    async def last_run(self, job_name: str) -> date | None: ...

    async def reset_claims(self) -> int: ...


class PrefsStore(Protocol):
    async def get(self, chat_id: int, user_id: int, key: str) -> str | None: ...

    async def set(
        self,
        chat_id: int,
        user_id: int,
        key: str,
        value: str,
        now: datetime,
    ) -> None: ...

    async def all_for_user(self, chat_id: int, user_id: int) -> dict[str, str]: ...

    async def users_with(self, chat_id: int, key: str, value: str) -> frozenset[int]: ...

    async def delete_user(self, chat_id: int, user_id: int) -> int: ...


class PrivacyStore(Protocol):
    async def forget_user(
        self,
        chat_ids: Sequence[int],
        user_id: int,
    ) -> ForgetReport: ...

    async def progression_enabled(self, chat_id: int, user_id: int) -> bool: ...

    async def enable_progression(self, chat_id: int, user_id: int) -> None: ...

    async def opt_out_progression(
        self,
        chat_id: int,
        user_id: int,
    ) -> ProgressionReport: ...

    async def retention(self) -> RetentionReport: ...


class ActivityStore(Protocol):
    async def for_day(self, chat_id: int, day: date) -> tuple[MemberDayActivity, ...]: ...

    async def for_range(
        self,
        chat_id: int,
        start: date,
        end: date,
    ) -> tuple[MemberDayActivity, ...]: ...

    async def for_user(
        self,
        chat_id: int,
        user_id: int,
        start: date,
        end: date,
    ) -> tuple[MemberDayActivity, ...]: ...

    async def totals_for_range(
        self,
        chat_id: int,
        start: date,
        end: date,
    ) -> tuple[MemberActivity, ...]: ...

    async def hour_counts(
        self,
        chat_id: int,
        start: date,
        end: date,
        clock: ChatClock,
        hours: frozenset[int],
    ) -> dict[tuple[int, date], int]: ...

    async def events_for_range(
        self,
        chat_id: int,
        start: date,
        end: date,
        clock: ChatClock,
    ) -> tuple[ActivityEvent, ...]: ...

    async def ensure_ready(self, clock: ChatClock) -> None: ...

    async def rebuild(self, clock: ChatClock, chat_id: int | None = None) -> int: ...
