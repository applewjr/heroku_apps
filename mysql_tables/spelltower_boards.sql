-- SpellTower today's boards: the boards players enter into /spelltower, so
-- the first players each day do the work for the players after them, and
-- the boards James approves on /spelltower_admin (routes/spelltower.py):
-- one a day for Puzzmo and one for Yahoo. Once enough players have entered
-- the same board, later players are offered it.
--
-- Run this BEFORE deploying the code that uses it, with spelltower_crowd.sql.
-- One new table, nothing existing is touched, so it is safe to run live and
-- the current code never notices. Prod and staging share the JawsDB; both
-- are fine.
--
-- Code deployed without it fails safe: /spelltower solves as usual (no
-- boards offered), boards are lost behind a `spelltower_board_log_failed`
-- alert, reads raise `spelltower_board_read_failed`, and /spelltower_admin
-- shows the error instead of the boards.

SET SESSION lock_wait_timeout = 5;

-- One row per (board, player, date). A "player" is an HMAC of the visitor's
-- IP (crowd.player_hash), never the IP itself; an approval is a row of its
-- own with 'admin:<site>' in its place, one a date for each site, so the key
-- below lets one board be both sites' on a date.
CREATE TABLE spelltower_boards (
    id              INT            NOT NULL AUTO_INCREMENT,
    played_on       DATE           NOT NULL,   -- Puzzmo's date (America/Chicago) the board was played
    voter_hash      VARCHAR(40)    NOT NULL,   -- crowd.player_hash, or 'admin:puzzmo' / 'admin:yahoo' on an approval
    prefix_hash     CHAR(32)       NULL,       -- crowd.prefix_hash (the player's network), NULL on approvals
    -- The 117 starting tiles, 13 rows top first, '/' between rows: the
    -- board's identity. A small letter is a star tile and _ a blank one, so
    -- this column (alone) tells capitals from small letters.
    board           CHAR(129)      CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    source          VARCHAR(8)     NOT NULL,   -- 'typed', 'edited' (loaded, then changed) or 'admin'
    site            VARCHAR(8)     NULL,       -- 'puzzmo' or 'yahoo' on approvals, NULL on players' boards
    route           TEXT           NULL,       -- on approvals: the best route found, as JSON (each word a list of [row, column])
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
-- DROP TABLE spelltower_boards;
