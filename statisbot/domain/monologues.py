"""Monologue detector, as a pure in-memory state machine.

A monologue is a run of consecutive messages by one member with nobody else
writing in between, each within a short gap of the previous one. When a run
reaches the threshold the tracker reports it once; later messages in the same
run never report it again.

Nothing here touches the database or the clock. The ingest path feeds it one
message at a time, so it must stay O(1) per message. The state is deliberately
not persisted: a restart forgets a run in progress, which can only mean one
callout fewer, never one more in the same monologue.

The tracker also applies the cheap guards before the caller looks up the
jokes opt-in:

* a per-member and a per-chat cooldown, so nobody gets piled on;
* a "flat chat" guard: if nobody else has written for a while, there is no
  conversation to monopolise and a callout would only poke someone talking to
  an empty room.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta


@dataclass(frozen=True, slots=True)
class MonologueRules:
    # Messages in a row that make a monologue.
    threshold: int = 5
    # A longer pause between two of the member's messages starts a new run.
    max_gap: timedelta = timedelta(minutes=30)
    # One callout per member per day at most.
    member_cooldown: timedelta = timedelta(hours=24)
    # And one per chat every few hours, whoever it is about.
    chat_cooldown: timedelta = timedelta(hours=3)
    # Someone else must have written this recently before the run started,
    # otherwise the chat is already flat and the callout is skipped.
    flat_window: timedelta = timedelta(hours=6)

    def __post_init__(self) -> None:
        if self.threshold < 2:
            raise ValueError("threshold must be at least 2")
        if self.max_gap <= timedelta(0):
            raise ValueError("max_gap must be positive")


DEFAULT_RULES = MonologueRules()


@dataclass(frozen=True, slots=True)
class MonologueHit:
    """A run that just reached the threshold and passed the cheap guards."""

    chat_id: int
    user_id: int
    count: int
    started_at: datetime


@dataclass(slots=True)
class _Run:
    user_id: int
    count: int
    started_at: datetime
    last_at: datetime
    # The last message by somebody else before this run began.
    previous_other_at: datetime | None
    # Set once the run has been evaluated, so it is never evaluated twice.
    flagged: bool = False


@dataclass(slots=True)
class _ChatState:
    run: _Run | None = None
    last_callout: datetime | None = None
    member_callouts: dict[int, datetime] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class MonologueRun:
    """One maximal run of consecutive messages by a single member.

    ``first`` is the position of the run's first message in the input, so a
    caller can look up whatever it kept alongside (a message id, a local date).
    """

    user_id: int
    count: int
    started_at: datetime
    last_at: datetime
    first: int


def monologue_runs(
    messages: Iterable[tuple[int, datetime]],
    rules: MonologueRules = DEFAULT_RULES,
) -> Iterator[MonologueRun]:
    """Every run in a chronological ``(user_id, at)`` history, short ones too.

    The same definition the tracker applies live: one member, nobody else in
    between, each message within ``max_gap`` of the previous one. Callers that
    want monologues only keep runs of at least ``rules.threshold``.
    """
    run: MonologueRun | None = None
    for index, (user_id, at) in enumerate(messages):
        if run is not None and run.user_id == user_id and at - run.last_at <= rules.max_gap:
            run = MonologueRun(
                user_id=user_id,
                count=run.count + 1,
                started_at=run.started_at,
                last_at=max(run.last_at, at),
                first=run.first,
            )
            continue
        if run is not None:
            yield run
        run = MonologueRun(user_id=user_id, count=1, started_at=at, last_at=at, first=index)
    if run is not None:
        yield run


class MonologueTracker:
    def __init__(self, rules: MonologueRules = DEFAULT_RULES) -> None:
        self._rules = rules
        self._chats: dict[int, _ChatState] = {}

    @property
    def rules(self) -> MonologueRules:
        return self._rules

    def observe(self, chat_id: int, user_id: int, at: datetime) -> MonologueHit | None:
        """Feed one stored message. Returns a hit at most once per run."""
        state = self._chats.setdefault(chat_id, _ChatState())
        run = state.run
        if run is not None and run.user_id == user_id and at - run.last_at <= self._rules.max_gap:
            run.count += 1
            run.last_at = max(run.last_at, at)
        else:
            previous_other_at: datetime | None
            if run is None:
                previous_other_at = None
            elif run.user_id != user_id:
                previous_other_at = run.last_at
            else:
                # Same member after a long pause: whoever spoke before the
                # old run is still the last other voice.
                previous_other_at = run.previous_other_at
            run = _Run(
                user_id=user_id,
                count=1,
                started_at=at,
                last_at=at,
                previous_other_at=previous_other_at,
            )
            state.run = run

        if run.flagged or run.count < self._rules.threshold:
            return None
        # Evaluated once, whatever the outcome: the sixth message of a run
        # that was skipped must not reopen the question.
        run.flagged = True
        if not self._eligible(state, run, at):
            return None
        return MonologueHit(
            chat_id=chat_id,
            user_id=user_id,
            count=run.count,
            started_at=run.started_at,
        )

    def interrupt(self, chat_id: int, at: datetime) -> None:
        """Somebody the tracker must not name (a forgotten member) spoke.

        The run ends, and the chat counts as alive at ``at``, but no identity
        is recorded for the interruption.
        """
        state = self._chats.setdefault(chat_id, _ChatState())
        # User id 0 is never a Telegram user, so no real message continues
        # this placeholder run; the next one starts fresh and sees ``at`` as
        # the last time somebody else wrote.
        state.run = _Run(
            user_id=0,
            count=0,
            started_at=at,
            last_at=at,
            previous_other_at=None,
            flagged=True,
        )

    def record_callout(self, chat_id: int, user_id: int, at: datetime) -> None:
        state = self._chats.setdefault(chat_id, _ChatState())
        state.last_callout = at
        state.member_callouts[user_id] = at
        # Expired cooldowns are dropped here, so the map stays bounded by the
        # members called out in the last cooldown window.
        cutoff = at - self._rules.member_cooldown
        for member, when in list(state.member_callouts.items()):
            if when < cutoff:
                del state.member_callouts[member]

    def _eligible(self, state: _ChatState, run: _Run, at: datetime) -> bool:
        rules = self._rules
        if run.previous_other_at is None:
            return False
        if run.started_at - run.previous_other_at > rules.flat_window:
            return False
        if state.last_callout is not None and at - state.last_callout < rules.chat_cooldown:
            return False
        last_member = state.member_callouts.get(run.user_id)
        return last_member is None or at - last_member >= rules.member_cooldown
