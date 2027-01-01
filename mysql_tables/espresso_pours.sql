-- The pours off the espresso scale: what landed in the cup, moment by moment.
-- A program on James's PC reads the scale and sends each pour to
-- /espresso/pour, which finds its shot by the time (routes/espresso.py).
--
-- Run this once, before deploying the code that uses it. It only adds a table,
-- and the code now live never notices. Prod and staging share the JawsDB;
-- both are fine. Code deployed without it still saves shots, but takes no
-- pours, and an alert says so.

SET SESSION lock_wait_timeout = 5;

-- One row per pour. shot_id is the join to espresso_shots, and both sides are
-- optional: most old shots never had a pour, and a pour may have no shot.
-- 4 to 7 KB a pour.
CREATE TABLE espresso_pours (
    id              INT           NOT NULL AUTO_INCREMENT,
    shot_id         INT           NULL,       -- espresso_shots.id; NULL: no shot found for it yet
    dripped_at      DATETIME(1)   NOT NULL,   -- the first drip, Pacific time like pulled_at
    ended_at        DATETIME(1)   NOT NULL,   -- the last drops
    out_g           DECIMAL(5,1)  NOT NULL,   -- what landed, by the scale
    gap             TINYINT       NOT NULL DEFAULT 0,   -- 1: over a second is missing somewhere in it
    readings        TEXT          NOT NULL,   -- JSON: [[seconds since the first drip, grams], ...], about 9 a second, from 5 seconds before the first drip to 5 after the end. The grams are as the scale showed them: a cup that wasn't tared is still in there
    PRIMARY KEY (id),
    UNIQUE KEY uq_shot (shot_id),
    UNIQUE KEY uq_dripped (dripped_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Check: 0 pours, and the 2 unique keys besides the primary one.
SELECT (SELECT COUNT(*) FROM espresso_pours) AS pours
      ,(SELECT COUNT(DISTINCT index_name)
        FROM information_schema.statistics
        WHERE table_schema = DATABASE()
          AND table_name = 'espresso_pours'
          AND index_name IN ('uq_shot', 'uq_dripped')) AS unique_keys;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first). The pours are all still on the
-- PC, and can be sent again:
--
-- DROP TABLE espresso_pours;
