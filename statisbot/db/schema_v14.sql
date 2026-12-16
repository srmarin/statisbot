-- Schema v14: monedas, /juicio and /porra.
--
-- wallets holds the balance and coin_ledger explains it. Both are written in
-- the same transaction, always. The balance is stored, not summed, so pruning
-- old ledger rows never changes what a member owns. (reason, ref) identifies a
-- one-off payment: the UNIQUE constraint is what keeps a quest, a duel or the
-- daily allowance from being paid twice. A NULL ref means "not one-off".
--
-- trials stores the ruling, never the messages it was based on. The ruling is
-- text about its two parties, so either of them leaving with /forget deletes
-- it. stake is what really changed hands, which is what an appeal gives back.
--
-- porras are bets: stakes leave the wallet when placed and come back as a
-- payout or a refund. Votes (trial_votes, porra_votes) only live while their
-- vote is open. vote_ends_at is set at creation, so retention, which prunes
-- porras on it, can never reach one that is still open.

CREATE TABLE IF NOT EXISTS wallets (
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    balance    INTEGER NOT NULL CHECK (balance >= 0),
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (chat_id, user_id)
);

CREATE TABLE IF NOT EXISTS coin_ledger (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    amount     INTEGER NOT NULL,
    reason     TEXT    NOT NULL,
    ref        TEXT,
    created_at TEXT    NOT NULL,
    UNIQUE (chat_id, user_id, reason, ref)
);

CREATE TABLE IF NOT EXISTS trials (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id           INTEGER NOT NULL,
    requester_user_id INTEGER,
    winner_user_id    INTEGER NOT NULL,
    loser_user_id     INTEGER NOT NULL,
    topic             TEXT    NOT NULL,
    ruling            TEXT    NOT NULL,
    fallacy           TEXT    NOT NULL DEFAULT '',
    sentence          TEXT    NOT NULL DEFAULT '',
    stake             INTEGER NOT NULL DEFAULT 0,
    status            TEXT    NOT NULL DEFAULT 'final',
    message_id        INTEGER,
    created_at        TEXT    NOT NULL,
    appeal_ends_at    TEXT,
    closed_at         TEXT
);

CREATE INDEX IF NOT EXISTS idx_trials_status ON trials (status, appeal_ends_at);

CREATE TABLE IF NOT EXISTS trial_votes (
    trial_id   INTEGER NOT NULL REFERENCES trials (id) ON DELETE CASCADE,
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    vote       TEXT    NOT NULL,
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (trial_id, user_id)
);

CREATE TABLE IF NOT EXISTS porras (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id         INTEGER NOT NULL,
    creator_user_id INTEGER,
    question        TEXT    NOT NULL,
    options         TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'open',
    winning_option  INTEGER,
    message_id      INTEGER,
    created_at      TEXT    NOT NULL,
    closes_at       TEXT    NOT NULL,
    vote_ends_at    TEXT    NOT NULL,
    closed_at       TEXT
);

CREATE INDEX IF NOT EXISTS idx_porras_status ON porras (status, closes_at);

CREATE TABLE IF NOT EXISTS porra_bets (
    porra_id   INTEGER NOT NULL REFERENCES porras (id) ON DELETE CASCADE,
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    option_no  INTEGER NOT NULL,
    stake      INTEGER NOT NULL CHECK (stake > 0),
    payout     INTEGER,
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (porra_id, user_id)
);

CREATE TABLE IF NOT EXISTS porra_votes (
    porra_id   INTEGER NOT NULL REFERENCES porras (id) ON DELETE CASCADE,
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    option_no  INTEGER NOT NULL,
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (porra_id, user_id)
);
