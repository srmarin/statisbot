-- Schema v2: model catalog cache and LLM spend ledger.
--
-- The catalog is a local snapshot of OpenRouter's ZDR endpoints, refreshed
-- daily. Model IDs and free availability change constantly, so nothing is
-- hardcoded in the application.

CREATE TABLE IF NOT EXISTS model_catalog (
    model_id          TEXT PRIMARY KEY,
    context_length    INTEGER NOT NULL,
    prompt_price      REAL    NOT NULL,
    completion_price  REAL    NOT NULL,
    strict_zdr        INTEGER NOT NULL,
    audio_input       INTEGER NOT NULL,
    uptime            REAL,
    fetched_at        TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_usage (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id           INTEGER,
    role              TEXT    NOT NULL,
    model             TEXT    NOT NULL,
    prompt_tokens     INTEGER NOT NULL,
    completion_tokens INTEGER NOT NULL,
    cost_usd          REAL    NOT NULL,
    created_at        TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_llm_usage_created
    ON llm_usage (created_at);
