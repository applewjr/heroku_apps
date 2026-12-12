-- Espresso's shots: sour and bitter as two answers, not one scale
-- (routes/espresso.py). A shot can be both at once, which usually means the
-- water ran through unevenly, and one Sour ... Bitter scale couldn't say so.
-- Each is 0 (no), 1 (a bit) or 2 (very), NULL when not said.
--
-- For an espresso_shots table made from espresso_log.sql before it had these
-- columns. A table made from today's espresso_log.sql has them already.
--
-- Run this BEFORE deploying the code that uses it. New columns, added in
-- place, then filled from the old one-scale answer: safe to run live, and
-- the code already out there never notices. Prod and staging share the
-- JawsDB; both are fine.
--
-- Code deployed without it fails: the espresso pages answer 500.
--
-- The old code saves only balance. So from running this until the prod
-- deploy, don't log or edit shots on a site still running the old code (prod,
-- until its deploy). If one slips through, run the UPDATE below again after
-- the prod deploy: it fills only shots with neither answer, so it never
-- overwrites one given on the new form.
--
-- The old balance column stays, unread, as it was.

SET SESSION lock_wait_timeout = 5;

ALTER TABLE espresso_shots
    ADD COLUMN sour    TINYINT  NULL,   -- 0 not sour, 1 a bit, 2 very; NULL not said
    ADD COLUMN bitter  TINYINT  NULL,   -- the same for bitter: a shot can be both
    ALGORITHM=INSTANT;

-- The shots scored on the one scale so far: -2 sour, -1 a bit sour,
-- 0 balanced, 1 a bit bitter, 2 bitter. (id > 0 is every row: it's there
-- so Workbench's safe update mode, which wants a key in the WHERE, lets it run.)
UPDATE espresso_shots
SET sour = GREATEST(-balance, 0)
   ,bitter = GREATEST(balance, 0)
WHERE id > 0
    AND balance IS NOT NULL
    AND sour IS NULL
    AND bitter IS NULL;

-- Check it: each old answer next to its new pair. -2 should be 2, 0;
-- 0 should be 0, 0; 2 should be 0, 2. NULL rows stay NULL, NULL.
SELECT balance, sour, bitter, COUNT(*) AS shots
FROM espresso_shots
GROUP BY balance, sour, bitter
ORDER BY balance;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads these). This
-- loses any sour and bitter answers given since:
--
-- SET SESSION lock_wait_timeout = 5;
-- ALTER TABLE espresso_shots DROP COLUMN sour, DROP COLUMN bitter, ALGORITHM=INSTANT;
