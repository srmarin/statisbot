-- Schema v13: one-off group reminders (/recordatorio).
--
-- One row per pending reminder. It stores who asked (user_id), the text they
-- want to be reminded of and when (due_at, ISO-8601 UTC). No display name: it
-- is resolved from users at delivery time.
--
-- Delivery claims a row before sending (claimed_at, attempts) and deletes it
-- once Telegram accepts the message, so a retry or a restart never sends it
-- twice. A failed send releases the claim until attempts reaches its cap; a
-- claim left behind by a crash is dropped, never re-sent. Rows are deleted on
-- delivery, on cancel and by /forget; retention also prunes anything whose
-- due_at is older than the message window.
--
-- AUTOINCREMENT keeps ids from being reused, so a stale cancel button can
-- never hit a newer reminder.

CREATE TABLE IF NOT EXISTS reminders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    text       TEXT    NOT NULL,
    due_at     TEXT    NOT NULL,
    created_at TEXT    NOT NULL,
    claimed_at TEXT,
    attempts   INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders (due_at);

CREATE INDEX IF NOT EXISTS idx_reminders_owner ON reminders (chat_id, user_id);
