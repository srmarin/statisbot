-- Schema v3: make edit history deletable, and drop indexes no query can use.
--
-- message_edits previously had no owner and no date, so /forget could not
-- remove it and retention could not prune it. Both columns are backfilled from
-- messages for rows that still have a message to join to.

ALTER TABLE message_edits ADD COLUMN user_id INTEGER;
ALTER TABLE message_edits ADD COLUMN local_date TEXT;

UPDATE message_edits
SET user_id = (
        SELECT m.user_id FROM messages m
        WHERE m.chat_id = message_edits.chat_id
          AND m.message_id = message_edits.message_id
    ),
    local_date = (
        SELECT m.local_date FROM messages m
        WHERE m.chat_id = message_edits.chat_id
          AND m.message_id = message_edits.message_id
    )
WHERE user_id IS NULL OR local_date IS NULL;

CREATE INDEX IF NOT EXISTS ix_message_edits_user
    ON message_edits (chat_id, user_id);

CREATE INDEX IF NOT EXISTS ix_message_edits_date
    ON message_edits (local_date);

-- Neither is usable: no query filters by user_id with a date, and local_hour
-- never appears in a WHERE clause. They only cost writes.
DROP INDEX IF EXISTS ix_messages_chat_user_date;
DROP INDEX IF EXISTS ix_messages_chat_date_hour;
