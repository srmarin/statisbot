# Statisbot

A Telegram bot that keeps the statistics of a small friend group: who talks
most, when, what the day looked like, and an occasional LLM recap of the last
few hours.

> **Status: phase 2 of a rewrite.** The storage core, the statistics and the
> Telegram bot are in place: ingest, `/stats`, `/semana`, `/resumen`, `/grafica`,
> `/top`, `/all`, `/privacidad`, `/forget` and both scheduled reports. The
> OpenRouter gateway (`/resumen` with an LLM digest, `/s2t`) is phase 3; until
> then `/resumen` degrades to a plain statistics digest. The old `src/` tree is
> kept untouched so the previous bot stays deployable, and is removed in phase 4
> together with the rewritten Dockerfile.

## Why the rewrite

The previous version worked, but four bugs were baked into its structure rather
than its details:

| Bug | Cause |
|---|---|
| Every daily report covered the wrong hours | aware datetimes written as UTC, naive datetimes queried, `+2` patched at four call sites |
| The `/summary` inline keyboard did nothing | `allowed_updates=Update.MESSAGE` excludes `callback_query` |
| The weekly report covered Monday only | job scheduled on Monday, and Sunday was excluded from the query range |
| Any username with `_` broke MarkdownV2 | manual escaping, two different parse modes |

The fix is structural: local date and hour are derived **once, at ingest**, and
every report filters on those columns. DST is handled by `zoneinfo`, not by
arithmetic.

## Layout

```
statisbot/
  config.py            pydantic-settings; TOML file, env overrides
  domain/              models, time, pure statistics (no IO at all)
  db/                  connection, migrations, repositories
tests/                 timezone, statistics, storage and config tests
src/                   legacy bot, removed in phase 2
```

The rule that keeps this testable: `domain/` imports neither Telegram nor
SQLite nor `httpx`. Statistics are functions over a list of `Message` objects.

## Development

Requires [uv](https://docs.astral.sh/uv/). Python 3.13 is installed
automatically.

```bash
make install     # uv sync --frozen
make check       # ruff + mypy + pytest
make test        # pytest only
```

## Commands

| Command | What it does |
|---|---|
| `/stats [dd/mm]` | daily report, today by default |
| `/semana [pasada]` | weekly report, Monday to Sunday |
| `/resumen` | pick a window: last hour, last 3 hours, today, yesterday |
| `/grafica [@quien]` | hourly bar chart, PNG |
| `/top [hoy\|semana\|todo]` | leaderboard |
| `/all` | mention everyone the bot has seen |
| `/privacidad` | what is stored and for how long |
| `/forget` | hard-delete my messages and stop storing them |

Scheduled reports run at 23:59 local time, daily and on Sundays. Both are
idempotent per chat and period, so a restart cannot double-post them.

## Configuration

Copy `config.example.toml` to `config.toml` and put the bot token in `.env`:

```dotenv
STATISBOT_TELEGRAM__BOT_TOKEN=123456:ABC...
```

Priority is environment, then `.env`, then `config.toml`, then defaults.
Invalid configuration (unknown timezone, negative retention, malformed IDs)
fails at startup rather than at 23:59.

## Storage

One SQLite file, WAL mode, one serialised writer and a small reader pool.
`messages` holds the current state of each message; edits update the row and
append to `message_edits`, so statistics never reason about revisions.

`local_date` and `local_hour` are the columns every report uses. On a DST day
the local day is 23 or 25 hours long, and that is fine, because no query builds
a UTC range by hand.

Retention is a single statement against `local_date`, which is what makes the
`RETENTION_DAYS` policy and `/forget` straightforward.

## LLM policy

Strict Zero Data Retention through OpenRouter. Free and ZDR barely overlap: of
the free chat models on OpenRouter, exactly one is ZDR-eligible, and it is a
tool-calling model. The realistic choice is a cheap ZDR model with a hard
monthly cap, which costs roughly a tenth of a cent per daily digest.

Model IDs are discovered from the OpenRouter catalog at runtime and filtered by
capability, context, price and `safety_retention`, then cached in SQLite. They
are not hardcoded, because the catalog changes constantly.
