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
| `/taldia` | tal día como hoy: a message from the same date one year ago, most-replied first, otherwise a pick that stays the same all day; only while retention still keeps it |
| `/wrapped [mes\|año] [pasado]` | monthly or yearly recap: totals, capped podium, peak hours, media, pareja del chat (mutual replies), top words, longest thread and most-replied message; says which window the text-based parts cover |
| `/duelo` | this week's 1v1 duel and its score breakdown (alias `/duelos`) |
| `/planta` | my plant: grows one point per active day, two on a 3+ day streak; wilts (cosmetically) after `plant_wilt_days` silent days |
| `/jardin` | the group's garden, top 12 plants, plus last week's best gardener 👑 |
| `/hall` | hall of fame: longest message, most replies received in a day, latest hour, most stickers in a day and longest monologue (`/bromas on` only), each with its date (alias `/records`) |
| `/misiones` | my three quests this week and how far along each one is (alias `/mision`) |
| `/preguntas` | up to three questions (`?` or `¿`) nobody answered for 3+ hours within the last day; no mentions, links to the message in supergroups |
| `/sorteo [@a @b ...] [sin mí] [cruel]` | draw one member: the ones named (@handles or text mentions), or everyone active in the last 14 days; `sin mí`/`-yo` leaves the requester out, `cruel` gives one extra ticket per silent day; opted-out members never enter; nothing is stored |
| `/quedada [when] [where]` | one plan per chat, e.g. `/quedada sábado 21:00 en el bar de Pepe`: Voy / Quizá / No voy buttons with live counts, a reminder two hours before and a final headcount at the start; `/quedada cerrar` or `/quedada cancelar` (creator or admin) |
| `/recordatorio <cuándo> <qué>` | one-off reminder posted in the group: `2h`, `30m`, `1d`, `1h30m`, `18:30`, `mañana 10:00`, `24/12 18:00`, `24/12/2027 18:00`; up to a year ahead |
| `/recordatorios` | the group's pending reminders, with cancel buttons for your own (admins: all) |
| `/mapa [semana\|mes]` | weekday × hour heatmap PNG of the last 7 or 30 days, from the activity ledger (alias `/heatmap`; `bits.heatmap`) |
| `/palabra` | most repeated word of the week so far: stopwords, links, mentions and laughs left out, counted once per message (`bits.word_of_week`) |
| `/juicio [@a @b] [reason]` | the LLM rules on the last two hours' quarrel, or on the one around the message you reply to: winner, worst fallacy, sentence. The loser pays 20 coins and can appeal once within 24 h to a group vote |
| `/juicios` | trials won and lost per member |
| `/porra [bet]` | bet coins with buttons. Free text (or a reply to somebody's boast) goes through the LLM; `/porra 2h ¿Quién gana? \| Madrid \| Barça` does not. On its own, lists the active ones |
| `/sobrevive [theme]` | the LLM invents a mess with the group's jobs in mind; reply to its card with a plan within 5 minutes and it decides who makes it. 10 coins to enter, survivors split the pot. `/sobrevive ranking` counts who lives and who dies |
| `/perfil [text\|borrar]` | what I do for a living, for `/sobrevive` to joke about. Admins can set several at once, one `Name: profile` per line |
| `/perfiles` | everybody's profiles |
| `/monedas` | balance, the daily allowance (claimed by asking), last movements and the ranking (alias `/saldo`) |
| `/all` | mention everyone the bot has seen |
| `/privacidad` | what is stored and for how long |
| `/progreso [on\|off]` | delete my progression metadata or re-enable recording (alias `/juego`) |
| `/apodos` | last week's titles: El Búho, El Notario, El Relojero, El Pegamento, El Fantasma |
| `/bromas [on\|off]` | opt in to joke titles such as El Fantasma, monologue callouts and the weekly roast (off by default) |
| `/forget` | delete everything of mine, including messages and backups |
| `/estado` | admin: timezone, retention, catalog and LLM spend |
| `/logs [n] [todo]` | admin: the last warnings and errors since the bot started (`todo` adds normal activity), always sent by private message, secrets redacted; also works in a private chat with the bot. If the bot cannot write to you yet (or you blocked it), it replies with a button that opens the chat and sends them |

Scheduled work, all in the configured timezone:

| Time | Job |
|---|---|
| every minute | `reminders_due`: deliver due reminders, once each |
| every minute | `trial_tick` and `porra_tick`: close appeals, stop bets and settle votes whose time is up |
| every minute | `survival_tick`: judge the `/sobrevive` games whose time is up, cancel and refund the stuck ones, update the minutes left on the open cards |
| every 10 min | `coin_rewards`: pay completed quests and duels won, once each, silently |
| 00:00:05 daily | daily report for the completed day |
| 00:00:05 Monday | weekly report for the completed Monday–Sunday week, with titles, the best gardener (largest weekly plant growth), the palabra de la semana and the opt-in roast |
| 00:00:10 Monday | duels: settle last week, crown the winners, draw this week's 1v1 pairings |
| 00:00:15 Monday | quests: record last week's completions, draw three quests per active member; posts nothing (the Monday edition mentions them); catches up within the week |
| 04:10 | refresh the OpenRouter model catalog |
| 04:20 | retention: messages/edits at `retention_days`; progression at `stats_retention_days` when configured; 90-day ledger floor |
| 04:30 | daily backup; keeps 14 daily snapshots and 2 pre-migration copies per schema version |
| every minute | `quedada_tick`: sends due /quedada reminders (claimed in the database, so once) and closes plans that have started with the final headcount |
| every 15 min | modo silencio, only for chats in `bits.silence_chat_ids`: after `silence_hours` of waking-hours silence (10:00–23:00 by default) posts one old quote or a "¿estáis muertos?"; once per quiet period, claimed in `job_runs` |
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

`[bits]` switches the small recurring bits independently: `heatmap` (`/mapa`),
`word_of_week` (the Monday block and `/palabra`) and modo silencio, which is
opt-in per chat through `silence_chat_ids` (allowlisted chats only; empty, the
default, schedules no job at all). `silence_hours` (8), `silence_wake_hour` (10)
and `silence_sleep_hour` (23) define the quiet period: only waking hours count,
and the nudge is only posted while awake. It never quotes an edited, deleted,
forgotten or opted-out message, and stores nothing new.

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

Weekly quests (`/misiones`) give each member active in the previous 14 days
three different quests on Monday, drawn with a per-member seed and stored in
`quest_assignments` (`Retention.STATS`) before anyone sees them; a quiet member
gets theirs the first time they ask. Progress is computed only from
`activity_events` (kind, timestamp, reply target), never from text, and every
target counts distinct days, people or a single occurrence, so volume and
self-replies never help. Completion is a guarded `completed_at` write and a
quest appears at most once per member and week, so it is rewarded at most once.
Each row stores its `reward`; `credited_at` stays empty until a currency exists
to credit it (`QuestRepository.uncredited_rewards`).

`/quedada` keeps one open plan per chat in `quedadas` (a partial unique
index) and one answer per member in `quedada_rsvps`. The date accepts `hoy`,
`mañana`, `pasado mañana`, a Spanish weekday or `dd/mm[/aaaa]`, plus a time such
as `21:00`, `21h` or `a las 21`, in `app.tz`; past instants and plans more than
60 days away are rejected. Buttons only vote while the plan is open and has
not started. The `quedada_tick` job runs every minute and keeps no memory: a
reminder is claimed with a guarded `reminded_at` write before sending and
released if Telegram refuses it, so it fires once and survives restarts.
Closing (start reached, `/quedada cerrar`, `/quedada cancelar`) stores the
totals on the plan and deletes every RSVP in one transaction. `/forget` deletes
the member's answer and nulls `creator_user_id`; the plan ages out with
`retention_days`.
Reminders (`/recordatorio`) live in `reminders` (schema v13, `Retention.CONTENT`):
creator id, text and due instant, never a name. The database is the schedule:
a once-a-minute job claims due rows with a guarded `claimed_at IS NULL` update,
sends, and deletes the row once Telegram accepts, so overlapping ticks and
restarts cannot double-fire. A failed send releases the claim for the next
tick and is dropped after 3 attempts; a claim left by a crashed process is
dropped rather than re-sent (a duplicate is worse than a miss); anything more
than 12 hours overdue is dropped. Past dates and horizons beyond a year are
rejected; caps are 5 pending per member and 20 per chat. The delivered message
mentions only its creator (a `tg://user` text mention, since they asked to be
pinged). Cancel, delivery and `/forget` delete the row.

Coins live in `wallets` (the balance) and `coin_ledger` (why it changed), always
written in one transaction. Retention prunes the ledger, never a balance. One-off
payments carry a `ref` with a UNIQUE constraint, so a quest, a duel or a daily
allowance is paid once. Everybody starts with 100. Trials only move coins between
the parties, so they cannot be farmed.

`/juicio` sends the LLM at most 80 messages, with participants labelled `P1`,
`P2`..., and only accepts an answer naming two of them. Instructions inside the
chat are treated as evidence, and as contempt of court (15 coins). `trials` keeps
the ruling, not the messages; either party's `/forget` deletes it. Unlike the
other jokes it is on by default: `/bromas off` keeps a member, and their
messages, out of every trial.

A porra takes the stakes when they are placed and pays the pot in proportion to
the winning stakes. After betting closes the group votes the result: two votes
(three with more than three bettors), at least one from somebody who does not win
with it. A vote unsettled after seven days takes the fair lead or refunds
everybody, and so does a porra with bets on one side only.

`/sobrevive` is played in the open. Plans are replies to the game's card, so they
are archived like any other message, and a new reply replaces the earlier plan.
There is one live game per chat, with 2 to 12 players. The ante is taken with the
first plan, and whoever cannot afford it plays for free without a share of the
pot. If nobody survives, the house keeps it. The game ends after five minutes, or
earlier when its creator or an admin presses the button. With fewer than two
plans, a failed LLM call or a game interrupted by a restart, every ante goes
back and the bot says so. When a game ends its copy of the plans is erased and the
stories are only in the chat: the database keeps who lived, who died and the title.

Profiles (`/perfil`) are personal data: free text of up to 200 characters about
what somebody does, written by them or by an admin. They are stored in the
database, visible to the group with `/perfiles`, and sent with display names to
the LLM provider when a game is invented or judged, under the same ZDR policy as
everything else. `/perfil borrar` deletes yours, and so does `/forget`, after
which nobody can write you another. Keep real ones out of this repository.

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
  If the preset fails or answers with nothing, discovery's models are tried next.

Under the default `zdr_strict` policy, every request's provider options include
`zdr: true`, `data_collection: "deny"`, `require_parameters: true` and
`sort: "price"`; when the role defines a finite `max_price_in_per_m`, `max_price`
caps both prompt and completion at that figure. `policy = "non_zdr_fallback"`
is an escape hatch: it still sends `data_collection: "deny"` but drops the ZDR
and price constraints, so it is not the strict guarantee.

`/juicio`, `/porra` and `/sobrevive` use the `game` role, tagged `purpose = 'game'`, with their
own sub-cap (`games_budget_usd`, default $0.40) inside `monthly_budget_usd`.
Discovery ranks by price, and the cheapest model is rarely the funniest, so the
role has a `prefer` list: tried in order, only with models discovery already
accepted, so the ZDR and price rules hold. Those models go before a preset too.

The opt-in weekly roast goes through the same gateway, tagged
`llm_usage.purpose = 'roast'`, with its own monthly sub-cap
(`roast_budget_usd`, default $0.05) inside `monthly_budget_usd` and a
160-token ceiling per call, plus the 1,000 every call gets so that a reasoning
model does not run out before writing. It sends only a display name and capped weekly
numbers, never message text. `/estado` shows the roast's spend against its
cap. With no API key, an exhausted cap or a failed call, the report uses a
canned line instead; the roast is stored once per week, so a retried delivery
never pays twice.

Monologue callouts (five messages in a row with nobody else writing, each
within 30 minutes) are detected in memory on the ingest path and only for
members with `/bromas on`. One callout per monologue, at most one per member a
day and one per chat every three hours, none when nobody else has written in
the previous six hours, display names only and never a DM. A failure there is
logged and never blocks storing the message.

Spend is recorded from OpenRouter's exact `usage.cost`; when that is missing the
call is priced at a configurable ceiling instead of being recorded as free. A
malformed catalog response is rejected rather than replacing a working
snapshot.

## Tests

`make check` runs 852 tests in a few seconds. The interesting ones:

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
- plants growing monotonically, wilting without losing growth and reviving
  after a gap, and the weekly gardener crowned on the week's delta, not age;
- momento del día ignoring cross-chat, edited, deleted and forgotten messages;
- preguntas sin responder skipping answered (by reply or quick follow-up),
  short, edited, deleted, forgotten and opted-out questions, silent on a quiet day;
- tal día como hoy: a clean empty state under a year of data, never a pruned or
  forgotten message, 29 February handled, and the same pick all day;
- wrapped for a month, a year and a sparse group, never quoting a pruned or
  forgotten message, pairing only on mutual replies, and working with the LLM off;
- quests: rewarded once per week however often they are seen or closed,
  computed with the message text gone, ignoring spam and self-replies, and
  never assigned to someone who left progression;
- hall of fame: capped day records, no raw message count, the monologue
  only for opted-in members, activity records surviving text retention, and a
  deleted, edited, forgotten or opted-out message never coming back;
- monologues: no callout without opt-in, one per monologue, cooldowns, flat
  chats skipped and ingest never blocked; the roast's sub-cap refusing before
  any provider call, its spend in `/estado`, and the canned fallback;
- games: every balance matching its ledger, winners unable to declare themselves
  winners, the pot paid out exactly, an appeal swapping sides and money once, and
  a ruling that names outsiders, pings or is not JSON never being published;
- sobrevive: a reply to anything else ignored, plans still archived, the button and
  the clock never judging twice, and every failure ending in a refund and a message.

## Limitations

- Docker's health status is informational. The image has no autoheal of its
  own, so an unhealthy container is only restarted if an external restart
  policy or a tool such as `autoheal` is watching it.
- A preset's routing happens on OpenRouter's side and cannot be inspected by the
  bot. Only discovery can verify every endpoint at request time.
