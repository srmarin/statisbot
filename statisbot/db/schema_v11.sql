-- Schema v11: weekly roast and per-purpose LLM spend.
--
-- weekly_roasts holds at most one roast per chat and week, about one member
-- who opted in with /bromas on. It is written before the weekly report is
-- sent, so a retried delivery reads it back instead of paying the LLM again.
-- source is 'llm' or 'canned' (the fallback when the LLM is off or over
-- budget). The text is generated content about its owner, so it follows the
-- message retention and /forget deletes it.
--
-- llm_usage.purpose separates the roast's spend from summaries, so the roast
-- can have its own monthly cap and /estado can show it. Existing rows are
-- summaries.
--
-- The monologue detector keeps no state on disk.

CREATE TABLE IF NOT EXISTS weekly_roasts (
    chat_id    INTEGER NOT NULL,
    week_start TEXT    NOT NULL,
    user_id    INTEGER NOT NULL,
    text       TEXT    NOT NULL,
    source     TEXT    NOT NULL,
    created_at TEXT    NOT NULL,
    PRIMARY KEY (chat_id, week_start)
);

ALTER TABLE llm_usage ADD COLUMN purpose TEXT NOT NULL DEFAULT 'summary';
