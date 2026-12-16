"""What the games need from the LLM, and nothing else."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from statisbot.services.llm import LLMFailure


@runtime_checkable
class GameLLM(Protocol):
    async def play(
        self,
        *,
        system: str,
        prompt: str,
        chat_id: int,
        temperature: float,
        max_tokens: int,
    ) -> str | None: ...

    def game_failure(self) -> LLMFailure | None: ...
