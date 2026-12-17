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
from statisbot.domain.profiles import Member
from statisbot.domain.survival import (
    Game,
    Outcome,
    Scenario,
    SubmitResult,
    SurvivalRecord,
)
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


class ProfileStore(Protocol):
    """What each member does for a living, as told by them or by an admin."""

    async def get(self, chat_id: int, user_id: int) -> str | None: ...

    async def set(self, chat_id: int, user_id: int, profile: str, now: datetime) -> bool:
        """False, and nothing stored, for a member who used /forget."""
        ...

    async def delete(self, chat_id: int, user_id: int) -> bool: ...

    async def all(self, chat_id: int) -> dict[int, str]: ...

    async def members(self, chat_id: int) -> list[Member]:
        """Everybody known in the chat who has not used /forget."""
        ...


class SurvivalStore(Protocol):
    """``open -> judging -> finished``, or cancelled from either of the first two.

    Every transition is a guarded write in the transaction that moves the
    coins; the loser of a race gets None.
    """

    async def create(
        self,
        chat_id: int,
        creator_user_id: int,
        scenario: Scenario,
        closes_at: datetime,
        now: datetime,
    ) -> Game | None:
        """None when the chat already has a game open or being judged."""
        ...

    async def get(self, game_id: int) -> Game | None: ...

    async def active(self, chat_id: int) -> Game | None: ...

    async def set_message_id(self, game_id: int, message_id: int) -> None: ...

    async def submit(self, game_id: int, user_id: int, plan: str, now: datetime) -> SubmitResult:
        """Store or replace a plan. The ante is taken once, with the first."""
        ...

    async def start_judging(self, game_id: int, now: datetime) -> Game | None: ...

    async def finish(self, game_id: int, outcome: Outcome, now: datetime) -> Game | None:
        """From judging only: store the fates, pay the pot, erase the plans."""
        ...

    async def cancel(self, game_id: int, now: datetime) -> Game | None:
        """Give every ante back and erase the plans."""
        ...

    async def due(self, now: datetime) -> list[Game]:
        """Open games whose time is up."""
        ...

    async def stuck(self, now: datetime) -> list[Game]:
        """Games a dead process left being judged (JUDGING_TIMEOUT)."""
        ...

    async def recent_titles(self, chat_id: int, limit: int) -> list[str]: ...

    async def records(self, chat_id: int) -> list[SurvivalRecord]: ...
