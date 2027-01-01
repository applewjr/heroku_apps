-- Bongo today's boards: the boards players enter into /bongo, so the first
-- players each day do the work for the players after them, and the board
-- James approves on /bongo_admin (routes/bongo.py), one a day. Once enough
-- players have entered the same board, later players are offered it.
--
-- Run this BEFORE deploying the code that uses it, with bongo_crowd.sql.
-- One new table, nothing existing is touched, so it is safe to run live and
-- the current code never notices. Prod and staging share the JawsDB; both
-- are fine.
--
-- Code deployed without it fails safe: /bongo solves as usual (no boards
-- offered), boards are lost behind a `bongo_board_log_failed` alert, reads
-- raise `bongo_board_read_failed`, and /bongo_admin shows the error instead
-- of the boards.

SET SESSION lock_wait_timeout = 5;

-- One row per (board, player, date). A "player" is an HMAC of the visitor's
-- IP (crowd.player_hash), never the IP itself; an approval is a row of its
-- own with 'admin' in its place, one a date.
CREATE TABLE bongo_boards (
    id              INT            NOT NULL AUTO_INCREMENT,
    played_on       DATE           NOT NULL,   -- Puzzmo's date (America/Chicago) the board was played
    voter_hash      VARCHAR(40)    NOT NULL,   -- crowd.player_hash, or 'admin' on an approval
    prefix_hash     CHAR(32)       NULL,       -- crowd.prefix_hash (the player's network), NULL on approvals
    -- The whole board in one string (functions/bongo.py board_text), its
    -- identity: the letters A to Z, how many x points; the grid's 5 rows, 1
    -- for a plain square, 2 or 3 for a multiplier; and the bonus line's
    -- column in each row, 0 where it doesn't go. Like
    -- 'A4x5 B1x30 .../11112/11111/11311/12111/11111/33340', up to 210 long.
    board           VARCHAR(255)   CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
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
-- DROP TABLE bongo_boards;
