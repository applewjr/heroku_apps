-- Weaver today's boards: the start and end words players enter into
-- /weaver, so the first players each day do the typing for the players
-- after them, and the boards James approves on /weaver_admin
-- (routes/weaver.py). Once enough players have entered the same pair of
-- words, later players are offered it. Only the two words are kept, never
-- the word a player is on partway: the solver works out every ladder itself.
--
-- Run this BEFORE deploying the code that uses it, with weaver_crowd.sql.
-- One new table, nothing existing is touched, so it is safe to run live and
-- the current code never notices. Prod and staging share the JawsDB; both
-- are fine.
--
-- Code deployed without it fails safe: /weaver solves as usual (no boards
-- offered), boards are lost behind a `weaver_board_log_failed` alert, reads
-- raise `weaver_board_read_failed`, and /weaver_admin shows the error
-- instead of the boards.

SET SESSION lock_wait_timeout = 5;

-- One row per (board, player, date). A "player" is an HMAC of the visitor's
-- IP (crowd.player_hash), never the IP itself; an approval is a row of its
-- own with 'admin' in its place, one a date.
--
-- The board column is lower-case ASCII with a binary collation, so it
-- compares exactly, byte for byte: 'cold:warm', at most 5 + 1 + 5.
CREATE TABLE weaver_boards (
    id              INT            NOT NULL AUTO_INCREMENT,
    played_on       DATE           NOT NULL,   -- Weaver's date (UTC-5: its puzzle changes at 05:00 UTC) the board was played
    voter_hash      VARCHAR(40)    NOT NULL,   -- crowd.player_hash, or 'admin' on an approval
    prefix_hash     CHAR(32)       NULL,       -- crowd.prefix_hash (the player's network), NULL on approvals
    board           VARCHAR(11)    CHARACTER SET ascii COLLATE ascii_bin NOT NULL,  -- start word, ':', end word: the board's identity
    source          VARCHAR(8)     NOT NULL,   -- 'typed', 'edited' (loaded, then changed) or 'admin'
    created_at      DATETIME       NOT NULL,   -- Pacific time, stamped in Python
    updated_at      DATETIME       NOT NULL,   -- when the player (or James) last sent it
    PRIMARY KEY (id),
    UNIQUE KEY uq_board_player_day (board, voter_hash, played_on),
    KEY idx_played_on (played_on),
    KEY idx_player_day (voter_hash, played_on)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this):
--
-- DROP TABLE weaver_boards;
