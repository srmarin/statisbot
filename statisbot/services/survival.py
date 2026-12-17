"""/sobrevive: ask the narrator for a mess, and later for everyone's fate."""

from __future__ import annotations

import logging
from collections.abc import Mapping

from statisbot.domain.answers import extract_json
from statisbot.domain.ports import ProfileStore, SurvivalStore
from statisbot.domain.survival import (
    FATE_SYSTEM,
    SCENARIO_SYSTEM,
    Game,
    Outcome,
    Scenario,
    SurvivalProblem,
    fate_prompt,
    label_players,
    parse_outcome,
    parse_scenario,
    scenario_prompt,
)
from statisbot.services.games import GameLLM
from statisbot.services.llm import LLMFailure

logger = logging.getLogger(__name__)

# A truncated answer is not valid JSON, so both leave ample room. A full game
# (12 players, 45 words each) takes about 1,500 tokens. With REASONING_HEADROOM
# on top it still fits the many models that stop at 4,096.
SCENARIO_MAX_TOKENS = 600
FATE_MAX_TOKENS = 3_000
SCENARIO_TEMPERATURE = 1.0
FATE_TEMPERATURE = 0.9
# A malformed answer is usually a one-off; a second one is not worth the money.
ATTEMPTS = 2
RECENT_TITLES = 5


class SurvivalService:
    def __init__(
        self, profiles: ProfileStore, games: SurvivalStore, narrator: GameLLM | None
    ) -> None:
        self._profiles = profiles
        self._games = games
        self._narrator = narrator

    async def invent(self, chat_id: int, theme: str = "") -> Scenario | SurvivalProblem:
        """A fresh mess, seasoned with what the members do for a living."""
        if self._narrator is None:
            return SurvivalProblem.NO_LLM
        profiles = await self._profiles.all(chat_id)
        members = await self._profiles.members(chat_id)
        prompt = scenario_prompt(
            theme,
            [(m.name, profiles[m.user_id]) for m in members if m.user_id in profiles],
            await self._games.recent_titles(chat_id, RECENT_TITLES),
        )
        for _ in range(ATTEMPTS):
            raw = await self._narrator.play(
                system=SCENARIO_SYSTEM,
                prompt=prompt,
                chat_id=chat_id,
                temperature=SCENARIO_TEMPERATURE,
                max_tokens=SCENARIO_MAX_TOKENS,
            )
            if raw is None:
                # No budget or no model: asking again changes nothing.
                if self._narrator.game_failure() is LLMFailure.BUDGET:
                    return SurvivalProblem.NO_BUDGET
                return SurvivalProblem.LLM_DOWN
            scenario = parse_scenario(raw)
            if scenario is not None:
                return scenario
            _log_unusable("scenario", f"chat {chat_id}", raw)
        return SurvivalProblem.LLM_DOWN

    async def judge(self, game: Game, names: Mapping[int, str]) -> Outcome | None:
        """Everybody's fate, or None on any failure: the caller owes a refund."""
        try:
            return await self._judge(game, names)
        except Exception:
            logger.exception("judging survival game %s failed", game.id)
            return None

    async def _judge(self, game: Game, names: Mapping[int, str]) -> Outcome | None:
        if self._narrator is None:
            logger.warning("survival game %s has no LLM to judge it", game.id)
            return None
        labels = label_players(game)
        prompt = fate_prompt(game, names, await self._profiles.all(game.chat_id))
        for _ in range(ATTEMPTS):
            raw = await self._narrator.play(
                system=FATE_SYSTEM,
                prompt=prompt,
                chat_id=game.chat_id,
                temperature=FATE_TEMPERATURE,
                max_tokens=FATE_MAX_TOKENS,
            )
            if raw is None:
                logger.warning(
                    "survival game %s not judged: %s", game.id, self._narrator.game_failure()
                )
                return None
            outcome = parse_outcome(raw, labels, names)
            if outcome is not None:
                return outcome
            _log_unusable("outcome", f"game {game.id}", raw)
        return None


def _log_unusable(what: str, where: str, raw: str) -> None:
    # The answer quotes plans and profiles, so only its shape is logged.
    logger.warning(
        "unusable survival %s for %s: %s chars, %s",
        what,
        where,
        len(raw),
        "missing or wrong fields" if extract_json(raw) else "not a JSON object",
    )
