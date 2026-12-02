-- Schema v9: weekly 1v1 duels.
--
-- duel_weeks is written on Monday, before the pairings are announced, so a
-- restart reads the stored pairings instead of drawing new ones. rules_version
-- pins the weights the week is scored with.
--
-- duel_entries holds one row per participant, not one per match, so each row
-- has exactly one owner: /progreso off and /forget delete a member's own row
-- and null the rival reference in the other, instead of erasing the rival's
-- history too. A bye is an entry without a rival and is_bye = 1.
--
-- The score columns stay NULL until the week is settled the next Monday, and
-- then hold every component of the score, so a crown can be explained from
-- stored numbers. Only user ids are stored; names are resolved at render time.

CREATE TABLE IF NOT EXISTS duel_weeks (
    chat_id       INTEGER NOT NULL,
    week_start    TEXT    NOT NULL,
    rules_version INTEGER NOT NULL,
    created_at    TEXT    NOT NULL,
    settled_at    TEXT,
    PRIMARY KEY (chat_id, week_start)
);

CREATE TABLE IF NOT EXISTS duel_entries (
    chat_id          INTEGER NOT NULL,
    week_start       TEXT    NOT NULL,
    user_id          INTEGER NOT NULL,
    match_no         INTEGER NOT NULL,
    rival_user_id    INTEGER,
    is_bye           INTEGER NOT NULL DEFAULT 0,
    outcome          TEXT,
    score            INTEGER,
    replies_given    INTEGER,
    replies_received INTEGER,
    active_days      INTEGER,
    streak_days      INTEGER,
    given_points     INTEGER,
    received_points  INTEGER,
    speed_points     INTEGER,
    active_points    INTEGER,
    streak_points    INTEGER,
    capped_points    INTEGER,
    PRIMARY KEY (chat_id, week_start, user_id)
);

CREATE INDEX IF NOT EXISTS ix_duel_entries_match
    ON duel_entries (chat_id, week_start, match_no);
