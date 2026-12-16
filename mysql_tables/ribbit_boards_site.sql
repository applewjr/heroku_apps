-- Ribbit shared boards: which game an approved board is from, Puzzmo or
-- Yahoo (routes/ribbit.py, SITE_NAMES). Said on the approval, a board on a
-- day, not on the board: Yahoo has served Puzzmo's boards again 25 days
-- later, so one board can be Puzzmo's one day and Yahoo's another. NULL when
-- not said, and on every player's row.
--
-- Run this BEFORE deploying the code that uses it. One nullable column, added
-- in place (JawsDB is MySQL 8.4, so ALGORITHM=INSTANT), nothing else touched:
-- safe to run live, and the current code never notices. Prod and staging share
-- the JawsDB; both are fine.
--
-- Code deployed without it fails safe: /ribbit never reads the column, an
-- approval is still saved and served (without its game), and /ribbit_admin
-- says to run this file.

SET SESSION lock_wait_timeout = 5;

ALTER TABLE ribbit_boards
    ADD COLUMN site VARCHAR(8) NULL,   -- 'puzzmo' or 'yahoo' on an approval; NULL not said, and on players' boards
    ALGORITHM=INSTANT;


-- ---------------------------------------------------------------------------
-- Backfill, from the Yahoo repeat (optional; run the two SELECTs first).
--
-- From 11-18 to 12-12, every day one of the two approvals was exactly the
-- board approved 25 days before: Yahoo serving Puzzmo's old board. So:
--   11-18 to 12-12: the board approved 25 days before is Yahoo's, the other Puzzmo's.
--   10-24 to 11-17: the board approved again 25 days later is Puzzmo's, the other Yahoo's.
-- Only days with exactly two approvals, and only rows with no site yet.
-- Every other day stays NULL: say it on the Shared boards tab.

-- 1. What it would set: 100 rows expected (50 days, two a day).
SELECT a.played_on, a.letters,
       CASE WHEN a.played_on >= '2026-11-18' THEN IF(back.id IS NULL, 'puzzmo', 'yahoo')
            ELSE IF(ahead.id IS NULL, 'yahoo', 'puzzmo') END AS site
FROM ribbit_boards a
INNER JOIN (SELECT played_on FROM ribbit_boards WHERE source = 'admin'
            GROUP BY played_on HAVING COUNT(*) = 2) two ON two.played_on = a.played_on
LEFT JOIN ribbit_boards back ON back.source = 'admin' AND back.letters = a.letters
      AND back.played_on = a.played_on - INTERVAL 25 DAY
LEFT JOIN ribbit_boards ahead ON ahead.source = 'admin' AND ahead.letters = a.letters
      AND ahead.played_on = a.played_on + INTERVAL 25 DAY
WHERE a.source = 'admin' AND a.played_on BETWEEN '2026-10-24' AND '2026-12-12'
ORDER BY a.played_on, a.created_at;

-- 2. Any day that wouldn't get one of each (expected: no rows). If a day is
--    listed, stop and ask: the pattern didn't hold that day.
SELECT played_on, GROUP_CONCAT(site ORDER BY site) AS sites
FROM (SELECT a.played_on,
             CASE WHEN a.played_on >= '2026-11-18' THEN IF(back.id IS NULL, 'puzzmo', 'yahoo')
                  ELSE IF(ahead.id IS NULL, 'yahoo', 'puzzmo') END AS site
      FROM ribbit_boards a
      INNER JOIN (SELECT played_on FROM ribbit_boards WHERE source = 'admin'
                  GROUP BY played_on HAVING COUNT(*) = 2) two ON two.played_on = a.played_on
      LEFT JOIN ribbit_boards back ON back.source = 'admin' AND back.letters = a.letters
            AND back.played_on = a.played_on - INTERVAL 25 DAY
      LEFT JOIN ribbit_boards ahead ON ahead.source = 'admin' AND ahead.letters = a.letters
            AND ahead.played_on = a.played_on + INTERVAL 25 DAY
      WHERE a.source = 'admin' AND a.played_on BETWEEN '2026-10-24' AND '2026-12-12') labelled
GROUP BY played_on
HAVING sites <> 'puzzmo,yahoo';

-- 3. Set them (100 rows expected).
UPDATE ribbit_boards a
INNER JOIN (SELECT played_on FROM ribbit_boards WHERE source = 'admin'
            GROUP BY played_on HAVING COUNT(*) = 2) two ON two.played_on = a.played_on
LEFT JOIN ribbit_boards back ON back.source = 'admin' AND back.letters = a.letters
      AND back.played_on = a.played_on - INTERVAL 25 DAY
LEFT JOIN ribbit_boards ahead ON ahead.source = 'admin' AND ahead.letters = a.letters
      AND ahead.played_on = a.played_on + INTERVAL 25 DAY
SET a.site = CASE WHEN a.played_on >= '2026-11-18' THEN IF(back.id IS NULL, 'puzzmo', 'yahoo')
                  ELSE IF(ahead.id IS NULL, 'yahoo', 'puzzmo') END
WHERE a.id > 0
  AND a.source = 'admin' AND a.played_on BETWEEN '2026-10-24' AND '2026-12-12' AND a.site IS NULL;

-- 4. Check: each game's approvals so far.
SELECT site, COUNT(*) FROM ribbit_boards WHERE source = 'admin' GROUP BY site;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this column):
--
-- SET SESSION lock_wait_timeout = 5;
-- ALTER TABLE ribbit_boards DROP COLUMN site, ALGORITHM=INSTANT;
