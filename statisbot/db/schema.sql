-- Schema v1.
--
-- messages holds the *current* state of a message: one row per (chat, message).
-- Edits update the row and append to message_edits, so statistics never have to
-- reason about revisions.
--
-- local_date and local_hour are derived once at ingest, in the chat's timezone.
-- Every report filters on them, which is why no query ever does timezone math.

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id     INTEGER NOT NULL,
    message_id  INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    username    TEXT    NOT NULL,
    handle      TEXT,
    ts_utc      TEXT    NOT NULL,
    local_date  TEXT    NOT NULL,
    local_hour  INTEGER NOT NULL CHECK (local_hour BETWEEN 0 AND 23),
    kind        TEXT    NOT NULL DEFAULT 'text',
    text        TEXT,
    reply_to    INTEGER,
    revision    INTEGER NOT NULL DEFAULT 0,
    deleted_at  TEXT,
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (chat_id, message_id)
);

CREATE INDEX IF NOT EXISTS ix_messages_chat_date
    ON messages (chat_id, local_date);

CREATE INDEX IF NOT EXISTS ix_messages_chat_user_date
    ON messages (chat_id, user_id, local_date);

CREATE INDEX IF NOT EXISTS ix_messages_chat_date_hour
    ON messages (chat_id, local_date, local_hour);

CREATE TABLE IF NOT EXISTS message_edits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id     INTEGER NOT NULL,
    message_id  INTEGER NOT NULL,
    old_text    TEXT,
    new_text    TEXT,
    edited_at   TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_message_edits_message
    ON message_edits (chat_id, message_id);

-- Known users, plus the opt-out flag that gates storage entirely.
CREATE TABLE IF NOT EXISTS users (
    chat_id     INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,
    username    TEXT    NOT NULL,
    handle      TEXT,
    display_name TEXT,
    opted_out   INTEGER NOT NULL DEFAULT 0,
    first_seen  TEXT    NOT NULL,
    last_seen   TEXT    NOT NULL,
    PRIMARY KEY (chat_id, user_id)
);

-- Idempotence for scheduled work: one row per job per local day.
CREATE TABLE IF NOT EXISTS job_runs (
    job_name    TEXT NOT NULL,
    run_date    TEXT NOT NULL,
    ran_at      TEXT NOT NULL,
    PRIMARY KEY (job_name, run_date)
);
