-- Cube Clear today's boards: the boards players enter into /cube_clear, so
-- the first players each day do the work for the players after them, and
-- the boards James approves on /cube_clear_admin (routes/cube_clear.py).
-- Once enough players have entered the same board, later players are
-- offered it. Only the board is kept: the solver works out every route
-- itself.
--
-- Run this BEFORE deploying the code that uses it, with cube_clear_crowd.sql.
-- One new table, nothing existing is touched, so it is safe to run live and
-- the current code never notices. Prod and staging share the JawsDB; both
-- are fine.
--
-- Code deployed without it fails safe: /cube_clear solves as usual (no
-- boards offered), boards are lost behind a `cube_clear_board_log_failed`
-- alert, reads raise `cube_clear_board_read_failed`, and /cube_clear_admin
-- shows the error instead of the boards.

SET SESSION lock_wait_timeout = 5;

-- One row per (board, player, date). A "player" is an HMAC of the visitor's
-- IP (crowd.player_hash), never the IP itself; an approval is a row of its
-- own with 'admin' in its place, one a date.
CREATE TABLE cube_clear_boards (
    id              INT            NOT NULL AUTO_INCREMENT,
    played_on       DATE           NOT NULL,   -- Puzzmo's date (America/Chicago) the board was played
    voter_hash      VARCHAR(40)    NOT NULL,   -- crowd.player_hash, or 'admin' on an approval
    prefix_hash     CHAR(32)       NULL,       -- crowd.prefix_hash (the player's network), NULL on approvals
    board           CHAR(41)       NOT NULL,   -- the 36 starting letters, rows top first, '/' between rows: the board's identity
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
-- DROP TABLE cube_clear_boards;
