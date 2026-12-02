-- Schema v6: reply target identity and per-user preferences.
--
-- reply_to is only a message id. Telegram can quote a message from another
-- chat, so a join on message_id alone can credit a same-numbered message in
-- the current chat. The target's chat id makes the reply identity complete.
--
-- user_prefs holds per-user switches (progression opt-out, jokes, ...). It is
-- registered in domain/ownership.py, so /forget and retention cover it without
-- every new preference needing its own deletion code.

ALTER TABLE messages ADD COLUMN reply_to_chat_id INTEGER;

UPDATE messages
SET reply_to_chat_id = chat_id
WHERE reply_to IS NOT NULL AND reply_to_chat_id IS NULL;

CREATE INDEX IF NOT EXISTS ix_messages_reply_target
    ON messages (chat_id, reply_to_chat_id, reply_to);

CREATE TABLE IF NOT EXISTS user_prefs (
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    key        TEXT    NOT NULL,
    value      TEXT    NOT NULL,
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (chat_id, user_id, key)
);
