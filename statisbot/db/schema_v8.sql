-- Schema v8: weekly titles ("apodos semanales").
--
-- One row per title awarded for a local Monday-Sunday week. Only the user id is
-- stored; the name is resolved from ``users`` at render time, so /forget's
-- anonymised tombstone is what a stale render would show.
--
-- rules_version records the title rules used, so an old award can be explained
-- after the thresholds change. The rows are written once and never recomputed:
-- they survive a timezone change and message-text retention, and only stats
-- retention, /progreso off and /forget delete them.
--
-- The unique index on (chat_id, week_start, user_id) is the storage-level
-- guarantee that a member holds at most one title per week.

CREATE TABLE IF NOT EXISTS weekly_titles (
    chat_id       INTEGER NOT NULL,
    week_start    TEXT    NOT NULL,
    title         TEXT    NOT NULL,
    user_id       INTEGER NOT NULL,
    value         INTEGER NOT NULL,
    rules_version INTEGER NOT NULL,
    awarded_at    TEXT    NOT NULL,
    PRIMARY KEY (chat_id, week_start, title)
);

CREATE UNIQUE INDEX IF NOT EXISTS ux_weekly_titles_member
    ON weekly_titles (chat_id, week_start, user_id);
