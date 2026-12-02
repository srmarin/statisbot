# ADR 0001: Progression outlives message text

- Status: accepted
- Date: 2026-12-02

## Context

Statistics and future game progression (streaks, coins, plants, titles,
duels, quests) need historical activity. Message text is deleted at
`retention_days`. A daily rollup alone cannot be the source of truth because:

- a timezone change rewrites `local_date`, and a rollup keyed by local date
  cannot be re-keyed once the original `ts_utc` values are gone;
- a new scoring rule cannot be replayed over history that no longer exists;
- deleting a member's reply target must update other members' received counts.

Keeping message text forever would solve it, but it contradicts the retention
promise and makes `/forget` the only way out.

## Decision

Add a durable, text-free `activity_events` ledger:

- one row per stored message: `chat_id`, `message_id`, `user_id`, `ts_utc`,
  `kind`, reply target and precomputed `response_seconds`;
- no text, username or handle;
- `member_daily_activity` is a derived cache rebuilt from the ledger, not the
  source of truth;
- `stats_retention_days` controls the ledger independently; unset means keep
  indefinitely;
- `/forget` deletes the ledger and rebuilds affected rollups;
- `/progreso off` deletes progression in one chat, keeps messages, and scrubs
  only progression tables from backups;
- names stay in `users` so a durable result can resolve `user_id` at render
  time. `/forget` anonymises the tombstone.

## Consequences

- Activity metadata (who spoke, when, to whom) is durable and is a real
  privacy tradeoff. `/privacidad` states it explicitly and `/progreso off`
  gives a scoped exit.
- The event schema is effectively append-only. Once messages are pruned, a new
  field cannot be backfilled for old history; version the ledger if it changes.
- Response-time medians are approximate at bucket resolution because the
  rollup stores an additive distribution, not individual samples.
- Every new progression table must be registered in `domain/ownership.py` with
  `Retention.STATS`, or the schema guard fails.
- A timezone change invalidates the rollup and rebuilds it from `ts_utc`; it
  does not touch the event ledger.

## Alternatives considered

- **Rollup only, same retention as messages.** Rejected by the product
  decision: progression would reset with old messages and could not survive a
  timezone change after pruning.
- **Keep message text forever.** Rejected: defeats retention and data
  minimisation.
- **Store per-day aggregates with UTC timestamps.** Rejected: local-day
  boundaries do not align with UTC days, so a timezone change cannot re-split
  them correctly.
