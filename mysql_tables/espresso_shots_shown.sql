-- Espresso's shots: the suggestions the page showed when each one was logged
-- (routes/espresso.py), as JSON: {"who": ..., "next": {...}, "safe": {...}},
-- each pick's grind, dose_g, out_g, temp_f and profile_id.
--
-- pick says whether a shot followed a suggestion, under today's rule
-- (functions/espresso.followed). Keeping what was shown means pick can be
-- worked out again under a different rule, and how far grams out runs past
-- its target can be measured, rather than guessed.
--
-- For an espresso_shots table made from espresso_log.sql before it had this
-- column. A table made from today's espresso_log.sql has it already.
--
-- Run this, once, BEFORE deploying the code that uses it. A new column, added
-- in place: safe to run live, and the code already out there never notices.
-- Prod and staging share the JawsDB; both are fine. Shots logged before it
-- stay NULL.
--
-- Code deployed without it fails: saving a shot answers 500.

SET SESSION lock_wait_timeout = 5;

ALTER TABLE espresso_shots
    ADD COLUMN shown  VARCHAR(500)  NULL,   -- the suggestions the page showed, as JSON; NULL before this, or none shown
    ALGORITHM=INSTANT;

-- Check it: should list shown.
SHOW COLUMNS FROM espresso_shots WHERE Field = 'shown';


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this). This loses
-- what was shown for the shots logged since:
--
-- SET SESSION lock_wait_timeout = 5;
-- ALTER TABLE espresso_shots DROP COLUMN shown, ALGORITHM=INSTANT;
