"""/sorteo: who is in the draw, how many tickets each one holds, who wins.

Pure: no Telegram, no database. The draw takes the RNG as an argument so a
seeded ``random.Random`` makes every result reproducible in tests.
"""

from __future__ import annotations

import random
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

# "Recently active" for a draw without names, and the window the cruel mode
# measures inactivity over. Same two weeks as duels and quests.
RAFFLE_WINDOW_DAYS = 14

_EXCLUDE_ME = frozenset({"-yo", "-me", "sinmi", "sin-mi", "sin_mi", "-sinmi"})
_CRUEL = frozenset({"cruel", "-cruel", "malvado"})


class RaffleMode(StrEnum):
    FAIR = "justo"
    CRUEL = "cruel"


@dataclass(frozen=True, slots=True)
class RaffleRequest:
    handles: tuple[str, ...]
    exclude_requester: bool
    mode: RaffleMode


@dataclass(frozen=True, slots=True)
class Entrant:
    user_id: int
    tickets: int


def _fold(token: str) -> str:
    """Lowercase without accents, so "Sin MÍ" and "sin mi" are the same flag."""
    decomposed = unicodedata.normalize("NFKD", token.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def _is_sin_mi(folded: Sequence[str], index: int) -> bool:
    """The two-word form, "sin mí" (or "sin yo")."""
    return folded[index] == "sin" and folded[index + 1 : index + 2] in (["mi"], ["yo"])


def parse_raffle_args(args: Sequence[str]) -> RaffleRequest:
    """Split ``/sorteo`` arguments into @handles and flags.

    Anything else (the words of a text mention, stray punctuation) is ignored:
    text mentions are read from the message entities, not from the words.
    """
    handles: list[str] = []
    exclude = False
    cruel = False
    folded = [_fold(arg.strip(".,;:!¡?¿")) for arg in args]
    for index, (raw, token) in enumerate(zip(args, folded, strict=True)):
        if token.startswith("@"):
            handle = raw.strip().strip(".,;:!¡?¿").lstrip("@")
            if handle and handle.casefold() not in {h.casefold() for h in handles}:
                handles.append(handle)
        elif token in _EXCLUDE_ME or _is_sin_mi(folded, index):
            exclude = True
        elif token in _CRUEL:
            cruel = True
    return RaffleRequest(
        handles=tuple(handles),
        exclude_requester=exclude,
        mode=RaffleMode.CRUEL if cruel else RaffleMode.FAIR,
    )


def tickets_for(
    user_ids: Iterable[int],
    active_days: Mapping[int, int],
    mode: RaffleMode,
    *,
    window_days: int = RAFFLE_WINDOW_DAYS,
) -> tuple[Entrant, ...]:
    """One ticket each, or in cruel mode one plus one per silent day.

    Active days, not messages: a day counts once however much was written, so
    spamming the chat buys exactly the same protection as one message a day.
    Entrants come back sorted by id, so the order never depends on how the
    names were typed.
    """
    entrants = []
    for user_id in sorted(set(user_ids)):
        if mode is RaffleMode.CRUEL:
            active = min(max(active_days.get(user_id, 0), 0), window_days)
            tickets = 1 + window_days - active
        else:
            tickets = 1
        entrants.append(Entrant(user_id=user_id, tickets=tickets))
    return tuple(entrants)


def draw(entrants: Sequence[Entrant], rng: random.Random) -> Entrant:
    """Pick one entrant, each with probability proportional to its tickets."""
    if not entrants:
        raise ValueError("cannot draw from an empty raffle")
    return rng.choices(list(entrants), weights=[entrant.tickets for entrant in entrants])[0]
