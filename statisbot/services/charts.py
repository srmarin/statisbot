"""Chart rendering.

Uses the object-oriented matplotlib API (``Figure``, not ``pyplot``): no global
state, no leaked figures, and therefore nothing to close. Rendering is CPU-bound
and blocking, so callers must use :func:`render_hours_async`.

matplotlib keeps process-wide state (the backend, the font cache, the locator
singletons), so two renders must not overlap. A module-level
:class:`threading.Lock` serialises the figure creation and save; a
``threading.Lock`` is safe across event loops, unlike a module-level
``asyncio.Lock`` bound to whichever loop first used it.
"""

from __future__ import annotations

import asyncio
import io
import threading
from collections.abc import Sequence

BAR_COLOR = "#d94f4f"
GRID_COLOR = "#e6e6e6"
# Sequential and light-to-dark, so zero reads as "nothing" and the peak pops.
HEAT_CMAP = "Reds"

_RENDER_LOCK = threading.Lock()


def render_hours(histogram: Sequence[int], *, title: str) -> bytes:
    """A PNG bar chart of messages per local hour."""
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib.figure import Figure

    size = len(histogram)
    buffer = io.BytesIO()
    # Serialise the whole matplotlib interaction: backend selection, figure
    # construction and the save all mutate or read module-level state.
    with _RENDER_LOCK:
        figure = Figure(figsize=(8, 3), dpi=120, layout="constrained")
        axes = figure.subplots()
        axes.bar(range(size), list(histogram), color=BAR_COLOR, width=0.7)
        axes.set_title(title)
        axes.set_xlabel("Hora del día")
        axes.set_ylabel("Mensajes")
        axes.set_xticks(range(0, size, 2))
        axes.set_xlim(-0.7, size - 0.3)
        axes.grid(axis="y", color=GRID_COLOR, linewidth=0.8)
        axes.set_axisbelow(True)
        for spine in ("top", "right"):
            axes.spines[spine].set_visible(False)

        figure.savefig(buffer, format="png")
    return buffer.getvalue()


def render_heatmap(
    grid: Sequence[Sequence[int]],
    *,
    title: str,
    row_labels: Sequence[str],
) -> bytes:
    """A PNG heatmap: one row per label, one column per local hour.

    The colour scale starts at zero and never collapses: a week with a single
    active day still has a non-zero maximum, and an all-zero grid draws blank.
    """
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib.figure import Figure

    rows = [list(row) for row in grid]
    columns = len(rows[0]) if rows else 0
    peak = max((max(row, default=0) for row in rows), default=0)
    buffer = io.BytesIO()
    with _RENDER_LOCK:
        figure = Figure(figsize=(9, 3.6), dpi=120, layout="constrained")
        axes = figure.subplots()
        image = axes.imshow(
            rows,
            cmap=HEAT_CMAP,
            aspect="auto",
            interpolation="nearest",
            vmin=0,
            vmax=max(1, peak),
        )
        axes.set_title(title)
        axes.set_xlabel("Hora del día")
        axes.set_xticks(range(0, columns, 2))
        axes.set_yticks(range(len(row_labels)), labels=list(row_labels))
        for spine in axes.spines.values():
            spine.set_visible(False)
        figure.colorbar(image, ax=axes, label="Mensajes", fraction=0.04, pad=0.02)
        figure.savefig(buffer, format="png")
    return buffer.getvalue()


async def render_heatmap_async(
    grid: Sequence[Sequence[int]],
    *,
    title: str,
    row_labels: Sequence[str],
) -> bytes:
    return await asyncio.to_thread(render_heatmap, grid, title=title, row_labels=row_labels)


async def render_hours_async(histogram: Sequence[int], *, title: str) -> bytes:
    """Run the renderer off the event loop.

    ``asyncio.to_thread`` keeps the blocking call off the loop;
    :func:`render_hours` serialises concurrent renders with ``_RENDER_LOCK``.
    """
    return await asyncio.to_thread(render_hours, histogram, title=title)
