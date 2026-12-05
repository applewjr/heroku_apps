-- DogHorse's daily puzzles (routes/doghorse.py, /doghorse): one row per day,
-- five words in the order they arrive, queued by James on /doghorse_admin
-- once functions/doghorse.check() passes them. The day is the player's own
-- date: everyone on the same date gets the same puzzle.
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
    words       VARCHAR(48)    CHARACTER SET ascii COLLATE ascii_bin NOT NULL,  -- five words, lower case, space-separated, in the order they arrive
    puzzle      VARCHAR(1500)  NOT NULL,   -- functions/doghorse.check()'s puzzle, JSON {"nb", "w2v", "refs"}: the cosines and each round's reference map
    created_at  DATETIME       NOT NULL,   -- Pacific time, stamped in Python
    PRIMARY KEY (play_day),
    UNIQUE KEY uq_words (words)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this):
--
-- DROP TABLE doghorse_puzzles;
