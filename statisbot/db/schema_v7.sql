-- Schema v7: durable activity metadata and its derived daily rollup.
--
-- activity_events is the source of truth for progression. It stores who spoke,
-- when, what kind of message it was and the reply graph, but never the text.
-- It outlives messages: deleting the text at retention_days must not reset
-- coins, plants, streaks or titles.
--
-- ts_utc is the only time column. local_date is derived when the rollup is
-- rebuilt, so changing app.tz can recompute every local day from the event
-- ledger even after the original messages are gone.
--
-- response_seconds is captured at ingest/backfill. Recomputing it later would
-- require the target event, which may have been pruned independently.

CREATE TABLE IF NOT EXISTS activity_events (
    chat_id          INTEGER NOT NULL,
    message_id       INTEGER NOT NULL,
    user_id          INTEGER NOT NULL,
    ts_utc           TEXT    NOT NULL,
    kind             TEXT    NOT NULL,
    reply_to         INTEGER,
    reply_to_chat_id INTEGER,
    reply_to_user_id INTEGER,
    response_seconds INTEGER,
    PRIMARY KEY (chat_id, message_id)
);

CREATE INDEX IF NOT EXISTS ix_activity_events_user_ts
    ON activity_events (user_id, ts_utc);

CREATE INDEX IF NOT EXISTS ix_activity_events_chat_ts
    ON activity_events (chat_id, ts_utc);

CREATE TABLE IF NOT EXISTS member_daily_activity (
    chat_id          INTEGER NOT NULL,
    user_id          INTEGER NOT NULL,
    local_date       TEXT    NOT NULL,
    messages         INTEGER NOT NULL DEFAULT 0,
    replies_given    INTEGER NOT NULL DEFAULT 0,
    replies_received INTEGER NOT NULL DEFAULT 0,
    media            INTEGER NOT NULL DEFAULT 0,
    late_night       INTEGER NOT NULL DEFAULT 0,
    response_count   INTEGER NOT NULL DEFAULT 0,
    response_seconds INTEGER NOT NULL DEFAULT 0,
    rt_lt_1m         INTEGER NOT NULL DEFAULT 0,
    rt_lt_5m         INTEGER NOT NULL DEFAULT 0,
    rt_lt_15m        INTEGER NOT NULL DEFAULT 0,
    rt_lt_1h         INTEGER NOT NULL DEFAULT 0,
    rt_lt_6h         INTEGER NOT NULL DEFAULT 0,
    rt_lt_24h        INTEGER NOT NULL DEFAULT 0,
    rt_gte_24h       INTEGER NOT NULL DEFAULT 0,
    first_ts_utc     TEXT,
    last_ts_utc      TEXT,
    PRIMARY KEY (chat_id, user_id, local_date)
);

CREATE INDEX IF NOT EXISTS ix_member_daily_activity_chat_date
    ON member_daily_activity (chat_id, local_date);
