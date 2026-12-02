# Statisbot

A Telegram bot that keeps the statistics of a small friend group: who talks
most, when, what the day looked like, and an occasional LLM recap of the last
few hours.

Python 3.13, SQLite, python-telegram-bot, OpenRouter.

## What it does

| Command | What it does |
|---|---|
| `/stats [dd/mm]` | daily report, today by default |
| `/semana [pasada]` | weekly report, Monday to Sunday |
| `/resumen` | pick a window: last hour, last 3 hours, today, yesterday |
| `/grafica [@quien]` | hourly bar chart, PNG |
| `/top [hoy\|semana\|todo]` | leaderboard |
| `/all` | mention everyone the bot has seen |
| `/privacidad` | what is stored and for how long |
| `/forget` | delete my messages and edit history, and stop storing mine |
| `/estado` | admin: timezone, retention, catalog and LLM spend |

Scheduled work, all in the configured timezone:

| Time | Job |
|---|---|
| 00:00:05 daily | daily report for the completed day |
| 00:00:05 Monday | weekly report for the completed Monday–Sunday week |
| 04:10 | refresh the OpenRouter model catalog |
| 04:20 | delete data older than `retention_days` |
| 04:30 | database backup, keeping the last 14 |

## Why the rewrite

The previous version worked, but four bugs were baked into its structure:

| Bug | Cause |
|---|---|
| Every daily report covered the wrong hours | aware datetimes written as UTC, naive datetimes queried, `+2` patched at four call sites |
| The `/summary` keyboard did nothing | `allowed_updates=Update.MESSAGE` excludes `callback_query` |
| The weekly report covered six days | the query range ended at Sunday midnight |
| Any username with `_` broke a report | manual MarkdownV2 escaping |

The fix is structural. `local_date` and `local_hour` are derived **once, at
ingest**, and every report filters on those columns. DST is handled by
`zoneinfo`, not arithmetic, and both transitions are covered by tests.

## Layout

```
statisbot/
  config.py            pydantic-settings; TOML file, env overrides
  context.py           composition root and lifecycle
  domain/              models, time, pure statistics (no IO at all)
  db/                  connection, migrations, repositories
  services/            ingest, charts, catalog, LLM gateway, dates
  rendering/           HTML reports and formatting helpers
  handlers/            one class per command, dependencies injected
tests/
```

Rules that keep it testable:

- `domain/` imports neither Telegram nor SQLite nor `httpx`.
- Handlers receive an `AppContext`; there is no service locator and no
  `bot_data` lookup at request time.
- Repositories are the only place that writes SQL.

## Development

Requires [uv](https://docs.astral.sh/uv/). Python 3.13 is installed
automatically.

```bash
make install     # uv sync --frozen
make check       # ruff + mypy + pytest
make test        # pytest only
make run         # python -m statisbot
```

## Configuration

Copy `config.example.toml` to `config.toml` and put the bot token in `.env`:

```dotenv
STATISBOT_TELEGRAM__BOT_TOKEN=123456:ABC...
STATISBOT_LLM__API_KEY=sk-or-v1-...
```

Priority is environment, then `.env`, then `config.toml`, then defaults.
Invalid configuration (unknown timezone, unknown role, `chunk_size = 0`,
`min_uptime = 101`) fails at startup rather than at report time.

`allowed_chat_ids` starts empty on purpose: adding the bot to a group must not
start archiving it. `admin_user_ids` gates `/estado`.

## Storage

One SQLite file, WAL mode, one serialised writer and a small reader pool.

`messages` holds the current state of each message; edits update the row and
append to `message_edits`, which carries the owner and the local date so both
`/forget` and retention can delete it. `/forget` removes messages and edit
history and sets an opt-out flag; messages from opted-out users are never
stored again.

`local_date` and `local_hour` are the columns every report uses. On a DST day
the local day is 23 or 25 hours long, which is fine because no query builds a
UTC range by hand.

## Deployment

```bash
cp config.example.toml config.toml   # optional; env vars are enough
cp .env.example .env                 # then fill it in
docker compose up -d --build
```

The image runs as an unprivileged user, has a read-only healthcheck
(`python -m statisbot.health`), and keeps the database and nightly backups on a
named volume. Nothing is exposed to the host but outbound Telegram and
OpenRouter traffic.

## LLM policy

Strict Zero Data Retention through OpenRouter, enforced per endpoint. A model
can have several endpoints behind it and OpenRouter routes each request per
endpoint, so strictness is not a property of the model alone: every active
endpoint of the chosen model must be safety-retention-free. `zdr: true` on a
request still permits "Safety Retention" endpoints unless the account setting
excludes them, which is why discovery filters them out here and every request
also sends `data_collection: "deny"`.

Free and ZDR barely overlap: of the free chat models on OpenRouter, exactly one
is ZDR-eligible, and it is a tool-calling model. The realistic choice is a cheap
ZDR model, which costs roughly a tenth of a cent per daily digest. Before each
call the gateway reserves its worst-case cost — the most expensive candidate's
rates applied to the estimated prompt plus the full completion allowance — and
the reservation counts towards the monthly total alongside billed calls. A call
whose reservation would exceed the cap is refused before any request is sent. If
a call's actual cost exceeds its reservation the month can overshoot by that
difference, but the next call is refused.

Model selection has two modes:

- **Discovery** (`model = ""`, the default): statisbot joins
  `/api/v1/endpoints/zdr` with `/api/v1/models`, keeps only active endpoints
  that support `temperature` and `max_tokens`, then aggregates each model
  conservatively: the smallest context, the highest price and the lowest
  completion cap across its eligible endpoints. A model is strict-ZDR only if
  every one of those endpoints is safety-retention-free.
- **Preset** (`model = "@preset/cheapest"`, opt-in): OpenRouter owns routing and
  fallbacks. The preset must exist in the OpenRouter dashboard first. The bot
  still sends `zdr: true` and `data_collection: "deny"`, but it cannot inspect
  which endpoints a preset may route to; for the strict endpoint-level guarantee
  use discovery, or create the preset with ZDR-only routing in the dashboard.

On every request the provider options include `zdr: true`, `data_collection:
"deny"`, `require_parameters: true` and `sort: "price"`; when the role defines a
finite `max_price_in_per_m`, `max_price` caps both prompt and completion at that
figure. Spend is recorded from OpenRouter's exact `usage.cost`; when that is
missing the call is priced at a configurable ceiling instead of being recorded
as free. A malformed catalog response is rejected rather than replacing a
working snapshot.

## Tests

`make check` runs 160+ tests in about a second. The interesting ones:

- both DST transitions, and the 23/25-hour days they produce;
- local midnight boundaries (a 23:30 UTC message belongs to the next local day);
- duplicate delivery, edit audit, `/forget` deleting that audit, retention;
- HTML escaping of display names;
- provider failover, circuit breaking, budget refusal, chunked map-reduce;
- the weekly job actually firing on Monday, asserted on the APScheduler trigger.
