-- Contexto today's word: the words players reached #1 with on /contexto, so
-- the first players each day solve it for the players after them, and the
-- word James approves on /contexto_admin (routes/contexto.py). Once enough
-- players have reached the same word, later players on the same game are
-- offered it.
--
-- Unlike semantle_boards, a solved game's guesses and positions are kept
-- too (`guesses`, capped): Contexto doesn't say which word model it ranks
-- with, so the solver is tuned from real solved games instead of guesses.
-- Words and positions only, nothing about the player.
--
-- Run this BEFORE deploying the code that uses it, with contexto_crowd.sql.
-- One new table, nothing existing is touched, so it is safe to run live and
-- the current code never notices. Prod and staging share the JawsDB; both
-- are fine.
--
-- Code deployed without it fails safe: /contexto solves as usual (no word
-- offered), answers are lost behind a `contexto_answer_log_failed` alert,
-- reads raise `contexto_answer_read_failed`, and /contexto_admin shows the
-- error instead of the day's words.

SET SESSION lock_wait_timeout = 5;

-- One row per (word, player, date). A "player" is an HMAC of the visitor's
-- IP (crowd.player_hash), never the IP itself; an approval is a row of its
-- own with 'admin' in its place, one a date.
CREATE TABLE contexto_boards (
    id              INT            NOT NULL AUTO_INCREMENT,
    played_on       DATE           NOT NULL,   -- the game's date: Contexto's game N is 2022-09-18 + N days, new at each player's own midnight
    voter_hash      VARCHAR(40)    NOT NULL,   -- crowd.player_hash, or 'admin' on an approval
    prefix_hash     CHAR(32)       NULL,       -- crowd.prefix_hash (the player's network), NULL on approvals
    word            VARCHAR(30)    CHARACTER SET ascii COLLATE ascii_bin NOT NULL,  -- the #1 word, lower case
    source          VARCHAR(8)     NOT NULL,   -- 'guesses' (the player's own #1 row) or 'admin'
    solver_version  CHAR(10)       NULL,       -- routes/contexto.solver_version() when a player's row was logged
    guesses         TEXT           NULL,       -- JSON [[word, position], ...] of the solved game, at most 200; NULL on approvals
    created_at      DATETIME       NOT NULL,   -- Pacific time, stamped in Python
    updated_at      DATETIME       NOT NULL,   -- when the player (or James) last sent it
    PRIMARY KEY (id),
    UNIQUE KEY uq_word_player_day (word, voter_hash, played_on),
    KEY idx_played_on (played_on),
    KEY idx_player_day (voter_hash, played_on)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this):
--
-- DROP TABLE contexto_boards;
