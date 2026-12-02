"""Summarisation contract.

Phase 3 replaces :class:`NullSummarizer` with the OpenRouter gateway. Keeping
the interface here means handlers never depend on a provider.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from statisbot.domain.models import Message


class Summarizer(Protocol):
    async def summarize(self, messages: Sequence[Message]) -> str | None:
        """Return a short summary, or None when summarisation is unavailable."""
        ...


class NullSummarizer:
    """Used until the LLM gateway is wired: callers degrade to plain statistics."""

    async def summarize(self, messages: Sequence[Message]) -> str | None:
        return None
