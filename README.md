# Statisbot

A Telegram bot that keeps the statistics of a small friend group: who talks
most, when, what the day looked like, and an occasional LLM recap of the last
few hours.

> **Status: phase 1 of a rewrite.** The storage and statistics core is in place
> and tested. The Telegram entry point lands in phase 2, at which point the old
> `src/` tree is removed. Until then `src/` still contains the previous working
> bot, kept only so `main` stayed deployable during the migration.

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
