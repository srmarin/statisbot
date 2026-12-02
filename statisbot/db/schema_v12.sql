-- Schema v12: /quedada, one plan at a time per chat.
--
-- quedadas holds the plan: when (UTC instant), where (free text typed by the
-- creator) and who created it. creator_user_id is a reference, not ownership:
-- /forget nulls it and the plan survives for the rest of the group. Only one
-- plan per chat can be open, enforced by a partial unique index.
--
-- remind_at is NULL when the plan was created too close to its start for a
-- reminder. reminded_at is the claim: the periodic job sets it with a guarded
-- UPDATE before sending, so the reminder fires once even across restarts.
--
-- When a plan closes (start reached, /quedada cerrar or /quedada cancelar) the
-- final counts are copied onto the row and every RSVP is deleted in the same
-- transaction. The counts carry no user id.
--
-- quedada_rsvps holds one answer per member and plan: 'yes', 'maybe' or 'no'.

CREATE TABLE IF NOT EXISTS quedadas (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id         INTEGER NOT NULL,
    creator_user_id INTEGER,
    place           TEXT    NOT NULL DEFAULT '',
    starts_at       TEXT    NOT NULL,
    remind_at       TEXT,
    reminded_at     TEXT,
    message_id      INTEGER,
    status          TEXT    NOT NULL DEFAULT 'open',
    going_count     INTEGER,
    maybe_count     INTEGER,
    no_count        INTEGER,
    created_at      TEXT    NOT NULL,
    closed_at       TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_quedadas_one_open
    ON quedadas (chat_id) WHERE status = 'open';

CREATE INDEX IF NOT EXISTS idx_quedadas_open_starts
    ON quedadas (status, starts_at);

CREATE TABLE IF NOT EXISTS quedada_rsvps (
    quedada_id INTEGER NOT NULL REFERENCES quedadas (id) ON DELETE CASCADE,
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    answer     TEXT    NOT NULL,
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (quedada_id, user_id)
);
