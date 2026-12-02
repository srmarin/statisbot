"""The weekly roast block. Pure: a stored roast in, HTML out."""

from __future__ import annotations

from statisbot.domain.roasts import StoredRoast
from statisbot.rendering.format import escape


def roast_section(roast: StoredRoast | None) -> str | None:
    """The block the weekly report appends, or ``None`` when there is none.

    One line: the stored text is already a single paragraph, and keeping it on
    one line is what lets ``split_message`` cut the report safely.
    """
    if roast is None:
        return None
    text = " ".join(roast.text.split())
    if not text:
        return None
    return f"🔥 <b>El roast de la semana</b> (con /bromas on)\n<i>{escape(text)}</i>"
