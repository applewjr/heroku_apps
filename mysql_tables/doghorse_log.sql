-- DogHorse's log (routes/doghorse.py, "the log"): what players do, for
-- counting them and for tuning the puzzles and their scoring later. A row
-- per puzzle loaded, first word moved, round locked in and Share pressed.
--
-- Rows are written behind the request (extensions.enqueue_write), so the game
-- never waits on the database for them; while the database is down they are
-- dropped and the game plays on. Bots, the health probe and the other user
-- agents vw_prod_traffic_today leaves out aren't logged at all.
--
-- No names, email or IP addresses. `visitor` is app_visits' visitor_hash,
-- which changes at midnight Pacific time, and `play` is a random id the page
-- makes for each day's game. Games on one Pacific date share `visitor`, so
-- they can be connected (yesterday's puzzle finished this morning, then
-- today's); games on different Pacific dates share neither. `played_before` is the
-- page's own note of whether this browser has played before, which is how
-- returning players are counted without that. templates/privacy_policy.html
-- says what's kept.
--
-- admin = 1 marks rows that aren't a real player's: James's test play
-- (/doghorse_admin/try, mode 'test'), any browser that has opened test play,
-- and runs off the live site (local, staging). Player counts use admin = 0.
--
-- Run this BEFORE deploying the code that writes it. Without the table, every
-- write-behind batch that holds a DogHorse row fails (log_drain_failed), and
-- app_visits rows queued behind it in the same batch are lost with it.
--
-- Size: about 2 KB per finished game (a load, a first move, five rounds),
-- so 100 games a day is about 75 MB a year.

SET SESSION lock_wait_timeout = 5;

CREATE TABLE doghorse_log (
    id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    logged_at        DATETIME        NOT NULL,   -- Pacific time, stamped in Python when the request came in
    kind             VARCHAR(5)      CHARACTER SET ascii NOT NULL,   -- 'load' (the puzzle loaded), 'move' (the game's first move), 'round' (locked in), 'share'
    mode             VARCHAR(5)      CHARACTER SET ascii NOT NULL,   -- 'daily' (/doghorse) or 'test' (James's test play)
    admin            TINYINT         NOT NULL,   -- 1: not a real player's row (see above)
    play_day         DATE            NULL,       -- the player's own date; in test play, the queued day being tried, if any
    puzzle           VARCHAR(100)    CHARACTER SET ascii NOT NULL,   -- the puzzle's line: key | two | two | three | three | four (VARCHAR(160) since doghorse_v3.sql)
    replay           TINYINT         NOT NULL,   -- 1: an older puzzle, served on a day without its own
    visitor          CHAR(16)        CHARACTER SET ascii NULL,       -- helpers.visitor_hash, as in app_visits: one person on one day
    play             CHAR(12)        CHARACTER SET ascii NULL,       -- the page's random id for one day's game: its rows share it
    played_before    TINYINT         NULL,       -- from the player's browser: 0 its first day, 1 played an earlier day, 2 played yesterday too
    round_no         TINYINT         NULL,       -- 'round' rows: 1 to 5 (1 to 3 before scoring version 3)
    score            TINYINT         NULL,       -- 0 to 20, one decimal (DECIMAL(4,1) since doghorse_v3.sql); 0 to 100 before scoring version 3
    scoring_version  TINYINT         NULL,       -- functions/doghorse.SCORING_VERSION that scored it
    seconds          SMALLINT        NULL,       -- the round's time on the board, from the page, at most 3600
    moves            SMALLINT        NULL,       -- drags and arrow-key steps in the round
    points           VARCHAR(120)    CHARACTER SET ascii NULL,       -- the map locked in: JSON [[x, y], ...], key word first, in board fractions
    marks            VARCHAR(10)     CHARACTER SET ascii NULL,       -- a letter a line, in functions/doghorse.PAIRS order: o ok, s shorter, l longer, f free
    PRIMARY KEY (id),
    KEY ix_day_kind (play_day, kind),
    KEY ix_logged_at (logged_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy code that doesn't write it first):
--
-- DROP TABLE doghorse_log;
