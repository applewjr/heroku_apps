-- Strands today's boards and answers: the boards players enter into /strands,
-- so the first players each day do the work for the players after them; the
-- marks players make on a board (words the game took, or refused); and the
-- boards James approves with their theme words on /strands_admin/board
-- (routes/strands.py). Once enough players have entered the same 48 letters,
-- later players are offered the board, and James's answer (or the words
-- enough players confirmed) is served with it.
--
-- Run this BEFORE deploying the code that uses it. One new table, nothing
-- existing is touched, so it is safe to run live and the current code never
-- notices. Prod and staging share the JawsDB; both are fine.
--
-- Code deployed without it fails safe: /strands solves as usual (no boards
-- offered, no answers served), boards and marks are lost behind a
-- `strands_board_log_failed` alert, reads raise `strands_board_read_failed`,
-- and /strands_admin shows the error instead of the boards.

SET SESSION lock_wait_timeout = 5;

-- One row per (board, player, date). A "player" is an HMAC of the visitor's
-- IP (crowd.player_hash), never the IP itself; an approval is a row of its
-- own with 'admin' in its place, one a date.
--
-- Widths, worst cases (a tile is 0 to 47, so a path of n tiles is at most
-- 3n - 1 characters; the 48 tiles hold at most 12 theme words):
--   theme       60 characters as typed (THEME_MAX)
--   marks       16 marks of 20 tiles, as ["0-1-...-47","f"]: about 1,090
--   answers     12 words, 48 letters and their spaces, all 48 tiles' paths
--               (143), compact JSON: under 450
--   solver_top  12 words (with spaces), their paths, kinds and labels,
--               compact JSON: about 500
CREATE TABLE strands_boards (
    id              INT            NOT NULL AUTO_INCREMENT,
    played_on       DATE           NOT NULL,   -- the player's own date (the game's day turns at their midnight)
    voter_hash      VARCHAR(40)    NOT NULL,   -- crowd.player_hash, or 'admin' on an approval
    prefix_hash     CHAR(32)       NULL,       -- crowd.prefix_hash (the player's network); NULL on approvals
    letters         CHAR(48)       NOT NULL,   -- the board's 48 letters, upper case, rows top to bottom: its identity
    theme           VARCHAR(80)    NULL,       -- the theme as typed (spaces collapsed); NULL if none given
    word_count      TINYINT        NULL,       -- the game's "of N" theme words, spangram included; NULL if not given
    source          VARCHAR(8)     NOT NULL,   -- 'typed', 'edited' (loaded, then changed), 'loaded' (marks only) or 'admin'
    marks           VARCHAR(1200)  NULL,       -- the player's marks: JSON [["3-4-10-17", "f"|"s"|"x"], ...] (found, spangram, not a theme word)
    answers         VARCHAR(700)   NULL,       -- an approval's answer: JSON {"words": [[word, path, 1 if spangram], ...]}; NULL for the board alone
    solver_top      VARCHAR(900)   NULL,       -- an approval's: the solver's own first pass before it (JSON), for the Accuracy tab
    solver_version  CHAR(8)        NULL,       -- which solver made that first pass
    created_at      DATETIME       NOT NULL,   -- Pacific time, stamped in Python
    updated_at      DATETIME       NOT NULL,   -- when the player (or James) last changed it
    PRIMARY KEY (id),
    UNIQUE KEY uq_board_player_day (letters, voter_hash, played_on),
    KEY idx_played_on (played_on),
    KEY idx_player_day (voter_hash, played_on),
    KEY idx_source_updated (source, updated_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this):
--
-- DROP TABLE strands_boards;
