"""Daily edition composition: order, omission, failure and budget."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime

from statisbot.domain.time import ChatClock
from statisbot.services.editions import EditionComposer, EditionContext, EditionTask

DAY = date(2026, 6, 1)
NOW = datetime(2026, 6, 1, 21, tzinfo=UTC)


@dataclass
class Section:
    name: str
    order: int
    text: str | None = "bloque"
    optional: bool = False
    fail: bool = False

    async def build(self, context: EditionContext) -> str | None:
        if self.fail:
            raise RuntimeError("section broke")
        return self.text


def context() -> EditionContext:
    return EditionContext(chat_id=-100, day=DAY, now=NOW, seed="edition")


async def test_sections_are_ordered_and_empty_ones_omitted() -> None:
    composer = EditionComposer(
        [
            Section("b", order=2, text="B"),
            Section("a", order=1, text="A"),
            Section("empty", order=3, text=None),
        ]
    )

    assert await composer.compose(context()) == "A\n\nB"


async def test_one_broken_section_does_not_silence_the_edition() -> None:
    composer = EditionComposer(
        [
            Section("broken", order=1, fail=True),
            Section("ok", order=2, text="sigo aquí"),
        ]
    )

    assert await composer.compose(context()) == "sigo aquí"


async def test_optional_sections_are_dropped_before_the_budget() -> None:
    composer = EditionComposer(
        [
            Section("required", order=1, text="A" * 10),
            Section("optional", order=2, text="B" * 10, optional=True),
        ],
        max_chars=15,
    )

    assert await composer.compose(context()) == "A" * 10


async def test_required_sections_are_kept_even_when_over_budget() -> None:
    composer = EditionComposer(
        [Section("required", order=1, text="A" * 20)],
        max_chars=5,
    )

    assert await composer.compose(context()) == "A" * 20


async def test_section_rng_streams_are_independent() -> None:
    ctx = context()

    assert ctx.for_section("a").getstate() == ctx.for_section("a").getstate()
    assert ctx.for_section("a").getstate() != ctx.for_section("b").getstate()


async def test_edition_task_returns_empty_without_sections() -> None:
    task = EditionTask(EditionComposer([]), ChatClock("Europe/Madrid"))

    assert await task.render(-100, DAY) == ""


async def test_edition_task_renders_registered_sections() -> None:
    task = EditionTask(
        EditionComposer([Section("streak", order=1, text="🔥 3 días")]),
        ChatClock("Europe/Madrid"),
    )

    assert await task.render(-100, DAY) == "🔥 3 días"
