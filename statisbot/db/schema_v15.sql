-- Schema v15: /perfil and /sobrevive.
--
-- member_profiles is what each member does for a living, typed by them or by
-- an admin. It lives until they change it, delete it or use /forget.
--
-- survival_games holds the mess, survival_players who got into it. The partial
-- unique index is what keeps a chat to one live game, whoever wins the race to
-- create it. judging_at tells a judge at work from one that died with its
-- process. closes_at is never far behind while a game is live, so retention,
-- which prunes on it, only reaches games long over.
--
-- ante is what was really taken (0 for a player who could not pay) and is what
-- a cancelled game gives back. plan and scenario are emptied when the game ends
-- and the model's stories are never stored: /forget could not find a name in
-- them. survived stays NULL unless it was judged.
-- survival_players.id is the order of arrival; a bare rowid may change in the
-- VACUUM that /forget runs.

CREATE TABLE IF NOT EXISTS member_profiles (
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    profile    TEXT    NOT NULL,
    updated_at TEXT    NOT NULL,
    PRIMARY KEY (chat_id, user_id)
);

CREATE TABLE IF NOT EXISTS survival_games (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id         INTEGER NOT NULL,
    creator_user_id INTEGER,
    title           TEXT    NOT NULL,
    scenario        TEXT    NOT NULL,
    status          TEXT    NOT NULL DEFAULT 'open',
    message_id      INTEGER,
    created_at      TEXT    NOT NULL,
    closes_at       TEXT    NOT NULL,
    judging_at      TEXT,
    closed_at       TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_survival_games_live
    ON survival_games (chat_id) WHERE status IN ('open', 'judging');

CREATE TABLE IF NOT EXISTS survival_players (
    id         INTEGER PRIMARY KEY,
    game_id    INTEGER NOT NULL REFERENCES survival_games (id) ON DELETE CASCADE,
    chat_id    INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    plan       TEXT    NOT NULL,
    ante       INTEGER NOT NULL DEFAULT 0 CHECK (ante >= 0),
    survived   INTEGER,
    best       INTEGER NOT NULL DEFAULT 0,
    payout     INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT    NOT NULL,
    UNIQUE (game_id, user_id)
);
