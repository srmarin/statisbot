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
| `/rachas` | consecutive-day streaks: current 🔥, best and last active day |
| `/duelo` | this week's 1v1 duel and its score breakdown (alias `/duelos`) |
| `/all` | mention everyone the bot has seen |
| `/privacidad` | what is stored and for how long |
| `/progreso [on\|off]` | delete my progression metadata or re-enable recording (alias `/juego`) |
| `/apodos` | last week's titles: El Búho, El Notario, El Relojero, El Pegamento, El Fantasma |
| `/bromas [on\|off]` | opt in to joke titles such as El Fantasma (off by default) |
| `/forget` | delete everything of mine, including messages and backups |
| `/estado` | admin: timezone, retention, catalog and LLM spend |

Scheduled work, all in the configured timezone:

| Time | Job |
|---|---|
| 00:00:05 daily | daily report for the completed day |
| 00:00:05 Monday | weekly report for the completed Monday–Sunday week |
| 00:00:10 Monday | duels: settle last week, crown the winners, draw this week's 1v1 pairings |
| 04:10 | refresh the OpenRouter model catalog |
| 04:20 | retention: messages/edits at `retention_days`; progression at `stats_retention_days` when configured; 90-day ledger floor |
| 04:30 | daily backup; keeps 14 daily snapshots and 2 pre-migration copies per schema version |
| 21:00 | daily edition: one evening post per chat composed from sections (streaks and momento del día); catches up the same evening only |

## Why the rewrite

The previous version worked, but four bugs were baked into its structure:

| Bug | Cause |
|---|---|
| Every daily report covered the wrong hours | aware datetimes written as UTC, naive datetimes queried, `+2` patched at four call sites |
| The `/resumen` keyboard did nothing | `allowed_updates=Update.MESSAGE` excludes `callback_query` |
| The weekly report covered six days | the query range ended at Sunday midnight |
| Any username with `_` broke a report | manual MarkdownV2 escaping |

The fix is structural. `local_date` and `local_hour` are derived **once, at
ingest**, and the daily, weekly, top and chart queries filter on those columns. DST is handled by
`zoneinfo`, not arithmetic, and both transitions are covered by tests.

## Layout

```
statisbot/
  config.py            pydantic-settings; TOML file, env overrides
  context.py           composition root and lifecycle
  domain/              models, time, statistics, activity, scoring, ownership
  db/                  connection, migrations, repositories, activity, privacy
  services/            ingest, charts, catalog, LLM, scheduler, editions, privacy
  rendering/           HTML reports and formatting helpers
  handlers/            one class per command, dependencies injected
tests/
```

Rules that keep it testable:

- `domain/` imports neither Telegram nor SQLite nor `httpx`.
- Handlers receive an `AppContext`; there is no service locator and no
  `bot_data` lookup at request time.
- Handlers never write SQL. Persistence lives behind `db/`; the services that
  own a side ledger (`llm_usage`, `model_catalog`, backups) keep those
  statements next to that logic.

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

`config.toml` is for local runs. Copy `config.example.toml` to `config.toml`
and put the secrets in `.env`. The Docker image does **not** include a
`config.toml`: in a container the whole configuration comes from `.env` or the
environment. Start from `.env.example`:

```dotenv
STATISBOT_TELEGRAM__BOT_TOKEN=123456:ABC...
STATISBOT_LLM__API_KEY=sk-or-v1-...
STATISBOT_TELEGRAM__ALLOWED_CHAT_IDS='[-1001234567890]'
STATISBOT_TELEGRAM__ADMIN_USER_IDS='[123456789]'
```

`allowed_chat_ids` and `admin_user_ids` are JSON arrays. The allowlist starts
empty on purpose: adding the bot to a group must not start archiving it, and an
empty allowlist refuses every chat. A group id is negative, so keep the quotes
when the value starts with `-`. `admin_user_ids` gates `/estado`.

`STATISBOT_APP__STATS_RETENTION_DAYS` controls the text-free activity ledger
independently of message text. Leave it unset to keep progression indefinitely,
or set an integer to prune it on its own window. It should not be shorter than
`retention_days`, or progression will reset before the messages it describes.

Priority is environment, then `.env`, then `config.toml`, then defaults.
Invalid configuration (unknown timezone, unknown role, `chunk_size = 0`,
`min_uptime = 101`) fails at startup rather than at report time.

## Storage

One SQLite file, WAL mode, one serialised writer and a small reader pool.

`messages` holds the current state of each message; edits update the row and
append to `message_edits`, which carries the owner and the local date so both
`/forget` and retention can delete it. `/forget` removes messages, edit
history, activity metadata, the rollup and preferences, and sets an opt-out
flag; messages from opted-out users are never stored again.

`activity_events` is the durable, text-free ledger behind progression: who
spoke, when, what kind of message it was and the reply graph. It outlives
`retention_days`, so deleting old text does not reset streaks, coins or titles.
`member_daily_activity` is a derived cache rebuilt from that ledger. Its
response-time distribution is additive; a median merged from daily rows is
approximate at bucket resolution. `stats_retention_days` controls the ledger
independently (unset means keep indefinitely). `/progreso off` deletes a
member's progression in that chat, stops future recording and scrubs the
progression tables from backups; messages are untouched.

Weekly duels pair members active in the previous 14 days at random (one bye
for an odd count) and score them from `member_daily_activity`: replies given,
replies received, how fast those replies came, active days and the longest
streak, capped per day. Message count never scores by itself. The week and its
pairings are stored in `duel_weeks`/`duel_entries` before the announcement, so
a restart cannot reshuffle them, and each week pins the `rules_version` it is
scored with. Settlement happens only on the Monday right after the week; a
missed Monday is not caught up, so nobody is crowned late.

`local_date` and `local_hour` are the columns the daily, weekly, top and chart queries use. On a DST day
the local day is 23 or 25 hours long; reports filter on those columns, and only
the relative `/resumen` windows build a UTC range (`ChatClock.day_bounds_utc`)
to find the edges of a local day.

Privacy is enforced at the file level as well: the live database, its WAL and
SHM files are `0600`, the data directory is `0700`, and nightly backups are
`0600`. `/forget` deletes the requester's messages, edit history, activity
ledger, rollup and preferences, scrubs them from every backup in the directory,
and opts the user out of future storage. Retention prunes messages and edits,
LLM usage and job runs; names are retained so durable progression can still
resolve a user id, and `/forget` anonymises the tombstone. Operational ledgers
keep a 90-day floor even when `retention_days` is 0. `/progreso off` is a
narrower opt-out: it removes the member's activity ledger and rollup in that
chat and scrubs those tables from backups, but leaves message text alone.

`app_meta` records the timezone the local columns were ingested with, and
changing `app.tz` backfills `local_date`/`local_hour` instead of mixing two
zones in one table. The activity rollup is invalidated in the same transaction
and rebuilt from event `ts_utc`, so a timezone change still works after the
original messages have been pruned.

## Deployment

The image is configured entirely through `.env` / environment variables; it
does not ship a `config.toml`. That file is only read by `make run` from the
project root.

```bash
cp .env.example .env   # fill in the bot token, allowlist and admin ids
docker compose up -d --build
```

The image runs as an unprivileged user, has a read-only healthcheck
(`python -m statisbot.health`), and keeps the database and nightly backups on a
named volume. Nothing is exposed to the host but outbound Telegram and
OpenRouter traffic.

The healthcheck verifies that the database is readable, that the scheduler's
60-second heartbeat is fresh, and that Telegram `getMe` accepts the token.
Compose sets `stop_grace_period: 120s` so a background summary, which has a
90-second deadline, can finish before Docker sends `SIGKILL`. Docker only
reports an unhealthy container; it does not restart it by itself.

## LLM policy

Strict Zero Data Retention through OpenRouter, enforced per endpoint. A model
can have several endpoints behind it and OpenRouter routes each request per
endpoint, so strictness is not a property of the model alone: every active
endpoint of the chosen model must be safety-retention-free. `zdr: true` on a
request still permits "Safety Retention" endpoints unless the account setting
excludes them, which is why discovery filters them out here and every request
also sends `data_collection: "deny"`.

Free and ZDR barely overlap, and the catalog changes constantly: discovery is
the only reliable source. At the time of writing, the cheapest ZDR options are
paid models costing on the order of a tenth of a cent per daily digest. Before each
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

Under the default `zdr_strict` policy, every request's provider options include
`zdr: true`, `data_collection: "deny"`, `require_parameters: true` and
`sort: "price"`; when the role defines a finite `max_price_in_per_m`, `max_price`
caps both prompt and completion at that figure. `policy = "non_zdr_fallback"`
is an escape hatch: it still sends `data_collection: "deny"` but drops the ZDR
and price constraints, so it is not the strict guarantee.

Spend is recorded from OpenRouter's exact `usage.cost`; when that is missing the
call is priced at a configurable ceiling instead of being recorded as free. A
malformed catalog response is rejected rather than replacing a working
snapshot.

## Tests

`make check` runs 389 tests in about a second. The interesting ones:

- both DST transitions, and the 23/25-hour days they produce;
- local midnight boundaries (a 23:30 UTC message belongs to the next local day);
- duplicate delivery, edit audit, `/forget` deleting that audit, retention;
- HTML escaping of display names;
- provider failover, circuit breaking, budget refusal, chunked map-reduce;
- the weekly job actually firing on Monday, asserted on the APScheduler trigger;
- the activity ledger rebuilding after messages are pruned and the timezone
  changes, and `/progreso off` deleting only one chat's progression;
- the scheduler computing and persisting before sending, releasing on a failed
  send, and the weekly Tuesday catch-up targeting the completed week;
- scoring rules staying versioned, capped and deterministic;
- duels: a 100-message monologue losing to a real conversation, one bye for an
  odd count, a restart keeping the pairings, a missed Monday never crowning
  late, and `/progreso off` removing a member's duel history;
- streaks surviving DST days and timezone changes, "racha rota" said once,
  and the evening nudge capped per chat;
- apodos: stable ties, one title per member, El Fantasma only for opted-in
  members, and stored awards surviving retention and timezone changes;
- momento del día ignoring cross-chat, edited, deleted and forgotten messages.

## Limitations

- Docker's health status is informational. The image has no autoheal of its
  own, so an unhealthy container is only restarted if an external restart
  policy or a tool such as `autoheal` is watching it.
- A preset's routing happens on OpenRouter's side and cannot be inspected by the
  bot. Only discovery can verify every endpoint at request time.
