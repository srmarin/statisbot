"""Charts must render headless, and must not touch global matplotlib state."""

from __future__ import annotations

from statisbot.services.charts import render_hours

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def test_renders_a_png() -> None:
    png = render_hours([0] * 24, title="nada")
    assert png.startswith(PNG_SIGNATURE)
    assert len(png) > 1000


def test_renders_with_activity() -> None:
    histogram = [0] * 24
    histogram[9] = 40
    histogram[20] = 12
    png = render_hours(histogram, title="con datos")
    assert png.startswith(PNG_SIGNATURE)
