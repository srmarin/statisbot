# syntax=docker/dockerfile:1

# Build stage: resolve the locked environment once, then copy it forward.
FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.9.21 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-install-project --no-dev

COPY statisbot ./statisbot
RUN uv sync --frozen --no-dev


# Runtime stage: no build tools, no root, no source tree outside /app.
FROM python:3.13-slim

RUN groupadd --gid 10001 statisbot \
    && useradd --uid 10001 --gid statisbot --create-home --home-dir /app statisbot \
    && mkdir -p /app/data \
    && chown -R statisbot:statisbot /app

WORKDIR /app

COPY --from=builder --chown=statisbot:statisbot /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    STATISBOT_APP__DB_PATH=/app/data/statisbot.db

USER statisbot

HEALTHCHECK --interval=60s --timeout=10s --start-period=20s --retries=3 \
    CMD ["python", "-m", "statisbot.health"]

ENTRYPOINT ["python", "-m", "statisbot"]
