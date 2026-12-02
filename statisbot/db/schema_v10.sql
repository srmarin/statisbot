-- Schema v10: weekly quests (misiones semanales).
--
-- One row per assigned quest: three per member and week. The row is written
-- before anyone is told about it, so a restart reads the stored draw instead of
-- drawing again. target and reward are copied from the quest rules the week was
-- drawn with (rules_version), so changing the catalogue never rewrites a past
-- week.
--
-- Progress is not stored: it is recomputed from activity_events (kind,
-- timestamp, reply target; never text). completed_at is set once, guarded by
-- "completed_at IS NULL", and the UNIQUE constraint keeps a quest from being
-- assigned twice in the same week, so one quest cannot be rewarded twice.
--
-- reward is what a completed quest is worth; credited_at stays NULL until a
-- currency exists and credits it. Only user ids are stored.

CREATE TABLE IF NOT EXISTS quest_assignments (
    chat_id       INTEGER NOT NULL,
    week_start    TEXT    NOT NULL,
    user_id       INTEGER NOT NULL,
    slot          INTEGER NOT NULL,
    quest         TEXT    NOT NULL,
    rules_version INTEGER NOT NULL,
    target        INTEGER NOT NULL,
    reward        INTEGER NOT NULL,
    assigned_at   TEXT    NOT NULL,
    completed_at  TEXT,
    credited_at   TEXT,
    PRIMARY KEY (chat_id, week_start, user_id, slot),
    UNIQUE (chat_id, week_start, user_id, quest)
);
