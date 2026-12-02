-- Schema v4: columns the later workstreams need.
--
-- Statements here are executed one by one by the migration runner, and
-- ALTER TABLE ADD/DROP COLUMN are guarded by a PRAGMA table_info check. The
-- file may therefore be replayed after a crash at any point without failing.
--
-- model_catalog is a cache of a live snapshot: audio_input is dropped (the app
-- no longer routes audio), max_completion_tokens records the per-model cap,
-- and existing rows are cleared so the next refresh repopulates the cache with
-- the new column set instead of leaving NULL-free defaults behind.
--
-- job_runs gains the delivery state used to distinguish a claimed run from a
-- delivered one, and llm_usage gains a reservation status so concurrent calls
-- can reserve budget before the provider reports final usage.

ALTER TABLE model_catalog DROP COLUMN audio_input;

ALTER TABLE model_catalog ADD COLUMN max_completion_tokens INTEGER NOT NULL DEFAULT 0;

DELETE FROM model_catalog;

ALTER TABLE job_runs ADD COLUMN state TEXT NOT NULL DEFAULT 'done';

ALTER TABLE job_runs ADD COLUMN delivered_at TEXT;

ALTER TABLE llm_usage ADD COLUMN status TEXT NOT NULL DEFAULT 'final';

ALTER TABLE llm_usage ADD COLUMN reserved_until TEXT;
