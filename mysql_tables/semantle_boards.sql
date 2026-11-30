-- Semantle today's word: the words players' own scores named on /semantle,
-- so the first players each day solve it for the players after them, and
-- the word James approves on /semantle_admin (routes/semantle.py). Once
-- enough players have solved the same word, later players are offered it.
-- Only the word is kept, never a player's guesses or scores.
--
-- Run this BEFORE deploying the code that uses it, with semantle_crowd.sql.
-- One new table, nothing existing is touched, so it is safe to run live and
-- the current code never notices. Prod and staging share the JawsDB; both
-- are fine.
--
-- Code deployed without it fails safe: /semantle solves as usual (no word
-- offered), answers are lost behind a `semantle_answer_log_failed` alert,
-- reads raise `semantle_answer_read_failed`, and /semantle_admin shows the
-- error instead of the day's words.

SET SESSION lock_wait_timeout = 5;

-- One row per (word, player, date). A "player" is an HMAC of the visitor's
-- IP (crowd.player_hash), never the IP itself; an approval is a row of its
-- own with 'admin' in its place, one a date.
CREATE TABLE semantle_boards (
    id              INT            NOT NULL AUTO_INCREMENT,
    played_on       DATE           NOT NULL,   -- Semantle's puzzle day (it starts at 8 PM New York time)
    voter_hash      VARCHAR(40)    NOT NULL,   -- crowd.player_hash, or 'admin' on an approval
    prefix_hash     CHAR(32)       NULL,       -- crowd.prefix_hash (the player's network), NULL on approvals
    word            VARCHAR(20)    CHARACTER SET ascii COLLATE ascii_bin NOT NULL,  -- the answer, lower case
    source          VARCHAR(8)     NOT NULL,   -- 'scores' (the player's scores named it) or 'admin'
    solver_version  CHAR(10)       NULL,       -- routes/semantle.solver_version() when a player's row was logged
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
-- DROP TABLE semantle_boards;
