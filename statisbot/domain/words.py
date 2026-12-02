"""Word counting shared by Wrapped and the palabra de la semana.

Pure functions over message text: links, @mentions, /commands and #tags are
stripped, words are casefolded, any "jajaja"/"hahaha" variant folds into one
laugh, and Spanish (plus a few English) stopwords never count. A word counts
once per message, so one person repeating it twenty times in a row cannot win.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable

TOP_WORDS = 5
MIN_WORD_LENGTH = 3
MIN_WORD_COUNT = 2

_NOISE_RE = re.compile(r"https?://\S+|www\.\S+|[@/#]\w+")
_WORD_RE = re.compile(r"[^\W\d_]+")
_LAUGH_RE = re.compile(r"^(?:(?:j+[aeiou]+){2,}j*|(?:h+a+){2,}h*)$")
LAUGH = "jajaja"

_STOPWORDS_TEXT = """
    a al algo algun alguna algunas alguno algunos ahi ahí alli allí ante antes
    aqui aquí asi así aun aún aunque bien cada casi como cómo con contra cual
    cuál cuales cuando cuándo cuanto de del desde donde dónde dos el él ella
    ellas ellos en entre era eran eres es esa esas ese eso esos esta está
    estaba estado estamos estan están estar estas estás este esto estos estoy
    fue fueron ha había habia han has hasta hay haya he hemos hoy la las le les
    lo los luego mas más me mi mis mismo mucho muy nada ni no nos nosotros o
    os otra otro para pero poco por porque pues que qué quien quién se sea ser
    si sí sido sin sobre solo sólo son su sus tal también tambien te tenemos
    tener tengo ti tiene tienen todo todos tu tú tus un una uno unos unas usted
    va vamos van voy vos ya yo
    xd jeje jiji ok vale bueno sea tmb
    the and you that this for are with
"""
STOPWORDS = frozenset(_STOPWORDS_TEXT.split())


def words_of(text: str) -> set[str]:
    """Distinct countable words in one message, casefolded, laughs folded."""
    cleaned = _NOISE_RE.sub(" ", text)
    found: set[str] = set()
    for raw in _WORD_RE.findall(cleaned):
        word = raw.casefold()
        if _LAUGH_RE.match(word):
            found.add(LAUGH)
            continue
        if len(word) < MIN_WORD_LENGTH or word in STOPWORDS:
            continue
        found.add(word)
    return found


def top_words(
    texts: Iterable[str],
    limit: int = TOP_WORDS,
    *,
    exclude: frozenset[str] = frozenset(),
) -> tuple[tuple[str, int], ...]:
    """Most used words, counted once per message so a flood cannot win.

    ``exclude`` drops words before ranking, e.g. the folded laugh, which would
    otherwise win every single week.
    """
    counts: Counter[str] = Counter()
    for text in texts:
        counts.update(words_of(text))
    ranked = sorted(
        (
            (word, count)
            for word, count in counts.items()
            if count >= MIN_WORD_COUNT and word not in exclude
        ),
        key=lambda item: (-item[1], item[0]),
    )
    return tuple(ranked[:limit])
