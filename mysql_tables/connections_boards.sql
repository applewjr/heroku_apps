-- Connections today's boards and answers: the boards players enter into
-- /connections, so the first players each day do the work for the players
-- after them; the marks players make on a board (what the game said about
-- their guesses); and the boards James approves with their answers on
-- /connections_admin/board (routes/connections.py). Once enough players have
-- entered the same board, later players are offered it, and James's answer
-- (or groups enough players confirmed) is served with it.
--
-- Run this BEFORE deploying the code that uses it. One new table, nothing
-- existing is touched, so it is safe to run live and the current code never
-- notices. Prod and staging share the JawsDB; both are fine.
--
-- Code deployed without it fails safe: /connections solves as usual (no
-- boards offered, no answers served), boards and marks are lost behind a
-- `connections_board_log_failed` alert, reads raise
-- `connections_board_read_failed`, and /connections_admin shows the error
-- instead of the boards.

SET SESSION lock_wait_timeout = 5;

-- One row per (board, player, date). A "player" is an HMAC of the visitor's
-- IP (crowd.player_hash), never the IP itself; an approval is a row of its
-- own with 'admin' in its place, one a date.
--
-- Widths, worst cases (a word is at most 40 characters, all ASCII):
--   words       16 words and 15 bars: 655
--   marks       12 marks of 4 words, as ["W1|W2|W3|W4","r"]: 2,065
--   answers     4 groups of 4 words (712), and 4 names of 60 characters, where
--               JSON writes a non-ASCII character as 6 or 12 (up to 2,905),
--               and the colors: about 3,700
--   solver_top  4 groups of 4 words and a label, compact JSON: about 800
CREATE TABLE connections_boards (
    id              INT            NOT NULL AUTO_INCREMENT,
    played_on       DATE           NOT NULL,   -- the player's own date (the game's day turns at their midnight)
    voter_hash      VARCHAR(40)    NOT NULL,   -- crowd.player_hash, or 'admin' on an approval
    prefix_hash     CHAR(32)       NULL,       -- crowd.prefix_hash (the player's network); NULL on approvals
    board_key       CHAR(40)       NOT NULL,   -- sha1 of the sixteen words, sorted: the board's identity
    words           VARCHAR(700)   NOT NULL,   -- the sixteen words as typed, upper case, '|'-joined
    source          VARCHAR(8)     NOT NULL,   -- 'typed', 'edited' (loaded, then changed), 'loaded' (marks only) or 'admin'
    marks           VARCHAR(2100)  NULL,       -- the player's marks, in order: JSON [["W1|W2|W3|W4", "r"|"w"], ...] (r right, w wrong)
    answers         VARCHAR(4000)  NULL,       -- an approval's answer: JSON {"groups", "names", "colors" (optional)}; NULL for the board alone
    solver_top      VARCHAR(1000)  NULL,       -- an approval's: the solver's own first pass before it (JSON), for the Accuracy tab
    solver_version  CHAR(8)        NULL,       -- which solver made that first pass
    created_at      DATETIME       NOT NULL,   -- Pacific time, stamped in Python
    updated_at      DATETIME       NOT NULL,   -- when the player (or James) last changed it
    PRIMARY KEY (id),
    UNIQUE KEY uq_board_player_day (board_key, voter_hash, played_on),
    KEY idx_played_on (played_on),
    KEY idx_player_day (voter_hash, played_on),
    KEY idx_source_updated (source, updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this):
--
-- DROP TABLE connections_boards;
