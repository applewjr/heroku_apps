-- DogHorse's daily puzzles (routes/doghorse.py, /doghorse): one row per day,
-- queued by James on /doghorse_admin once functions/doghorse.check() passes
-- them. The day is the player's own date: everyone on the same date gets the
-- same puzzle.
--
-- This is the table as first made, for five-word puzzles.
-- doghorse_puzzles_key_word.sql changed it for the key-word format; a new
-- setup runs both, in that order.
--
-- Run this BEFORE deploying the code that uses it. One new table, nothing
-- existing is touched, so it is safe to run live. Prod and staging share the
-- JawsDB; both are fine.
--
-- Code deployed without it fails safe: /doghorse says today's puzzle isn't
-- ready (behind a `doghorse_puzzle_read_failed` alert), and /doghorse_admin
-- shows the error instead of the queue.

SET SESSION lock_wait_timeout = 5;

CREATE TABLE doghorse_puzzles (
    play_day    DATE           NOT NULL,   -- the players' own date this puzzle is for
    words       VARCHAR(48)    CHARACTER SET ascii COLLATE ascii_bin NOT NULL,  -- the puzzle's words, lower case (VARCHAR(100), the key-word line, since doghorse_puzzles_key_word.sql; VARCHAR(160), fifteen words, since doghorse_v3.sql)
    puzzle      VARCHAR(1500)  NOT NULL,   -- functions/doghorse.check()'s puzzle as JSON (a five-round puzzle is about 1,150 characters)
    created_at  DATETIME       NOT NULL,   -- Pacific time, stamped in Python
    PRIMARY KEY (play_day),
    UNIQUE KEY uq_words (words)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this):
--
-- DROP TABLE doghorse_puzzles;
