-- Waffle today's boards and answers: the starting boards players enter into
-- /waffle, so the first players each day do the typing for the players after
-- them; the grids players mark "not it" (the game's tiles didn't go green);
-- and the boards James approves with their answer on /waffle_admin/board
-- (routes/waffle.py). Once enough players have entered the same board while a
-- day was one they could be on, later players are offered it.
--
-- Run this BEFORE deploying the code that uses it. One new table, nothing
-- existing is touched, so it is safe to run live and the current code never
-- notices. Prod and staging share the JawsDB; both are fine.
--
-- Code deployed without it fails safe: /waffle solves as usual (no boards
-- offered, no answers served), boards and marks are lost behind a
-- `waffle_board_log_failed` alert, reads raise `waffle_board_read_failed`,
-- and /waffle_admin shows the error instead of the boards.

SET SESSION lock_wait_timeout = 5;

-- One row per (board, player, UTC date). A "player" is an HMAC of the
-- visitor's IP (crowd.player_hash), never the IP itself; an approval is a row
-- of its own with 'admin' in its place, one a date.
--
-- The game's day: a new Waffle comes at midnight GMT, or at the player's own
-- midnight if they changed the game's setting, so a row's board could be the
-- puzzle of its UTC date or of one other day (London's date, or the player's
-- own): played_on and other_on.
--
-- The board column is ASCII with a binary collation: letters are upper case
-- and colors lower case, so it compares exactly, byte for byte.
--
-- Widths, worst cases:
--   board   21 letters then 21 colors (g, y, x): 42
--   marks   10 grids of 21 letters, as ["ABC...",...]: 241
--   answer  one grid of 21 letters
CREATE TABLE waffle_boards (
    id              INT            NOT NULL AUTO_INCREMENT,
    played_on       DATE           NOT NULL,   -- the UTC date it was logged (the game's default day), or an approval's date
    other_on        DATE           NULL,       -- the other day the player could have been on, or NULL
    voter_hash      VARCHAR(40)    NOT NULL,   -- crowd.player_hash, or 'admin' on an approval
    prefix_hash     CHAR(32)       NULL,       -- crowd.prefix_hash (the player's network), NULL on approvals
    board           CHAR(42)       CHARACTER SET ascii COLLATE ascii_bin NOT NULL,  -- 21 letters (reading order) then 21 colors: its identity
    source          VARCHAR(8)     NOT NULL,   -- 'typed', 'edited' (loaded, then changed), 'loaded' (marks only) or 'admin'
    marks           VARCHAR(300)   NULL,       -- grids the player marked "not it": JSON ["ABC...", ...]
    answer          CHAR(21)       CHARACTER SET ascii COLLATE ascii_bin NULL,  -- an approval's answer grid, or NULL for the board alone
    solver_top      CHAR(21)       CHARACTER SET ascii COLLATE ascii_bin NULL,  -- an approval's: the solver's own top grid before it, for the Accuracy tab
    solver_version  CHAR(8)        NULL,       -- which solver made that first pass
    created_at      DATETIME       NOT NULL,   -- Pacific time, stamped in Python
    updated_at      DATETIME       NOT NULL,   -- when the player (or James) last changed it
    PRIMARY KEY (id),
    UNIQUE KEY uq_board_player_day (board, voter_hash, played_on),
    KEY idx_played_on (played_on),
    KEY idx_player_day (voter_hash, played_on),
    KEY idx_source_updated (source, updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this):
--
-- DROP TABLE waffle_boards;
