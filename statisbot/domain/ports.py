"""Ports the handlers depend on.

These Protocols describe the storage surface, not a particular implementation.
The composition root wires the SQLite repositories; tests can pass a fake
without importing the database layer.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Protocol

from statisbot.domain.models import IngestResult, Message, UserCount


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

    async def forget_user(self, chat_ids: Sequence[int], user_id: int) -> int: ...

    async def purge_before(self, cutoff: date) -> tuple[int, int]: ...

    async def purge_usage_before(self, cutoff: date) -> int: ...

    async def purge_job_runs_before(self, cutoff: date) -> int: ...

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

    async def handles(self, chat_id: int) -> tuple[str, ...]: ...

    async def prune_stale(self, cutoff: date) -> int: ...


class JobRunStore(Protocol):
    async def try_acquire(self, job_name: str, run_date: date, now: datetime) -> bool: ...

    async def mark_done(self, job_name: str, run_date: date, now: datetime) -> None: ...

    async def release(self, job_name: str, run_date: date) -> None: ...

    async def last_run(self, job_name: str) -> date | None: ...

    async def reset_claims(self) -> int: ...
