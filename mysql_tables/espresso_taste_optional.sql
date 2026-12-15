-- Espresso's shots: a shot can be logged without a taste score
-- (routes/espresso.py: "Not tasted" on /espresso). Pulled for someone who
-- didn't say how it tasted, it still says how the beans ran: its grind and
-- flow count toward the bean's usual grind and the next shot's grind fix,
-- and the model that learns taste leaves it out.
--
-- For an espresso_shots table made from espresso_log.sql before taste could
-- be NULL. A table made from today's espresso_log.sql has it already.
--
-- Run this, once, BEFORE deploying the code that uses it. Every shot so far
-- has a taste, so nothing changes for the code already out there, which
-- always sends one. Prod and staging share the JawsDB; both are fine. The
-- table is rebuilt in place (a few hundred rows), so it takes a moment and
-- the pages keep working meanwhile.
--
-- Code deployed without it: a shot saved as "Not tasted" answers 500, and a
-- shot changed to "Not tasted" may be kept with a taste of 0 (prod's
-- sql_mode is not strict, so an UPDATE to NULL stores 0 with only a warning).

SET SESSION lock_wait_timeout = 5;

ALTER TABLE espresso_shots
    MODIFY COLUMN taste  DECIMAL(3,1)  NULL,   -- 1 to 10; NULL not tasted
    ALGORITHM=INPLACE, LOCK=NONE;

-- Check it: Null should say YES.
SHOW COLUMNS FROM espresso_shots WHERE Field = 'taste';


-- ---------------------------------------------------------------------------
-- Rollback. The previous code can't read a shot with no taste: while one
-- exists, its espresso pages answer 500. Staging and prod share the JawsDB,
-- so in this order, for both:
--
-- 1. Stop logging "Not tasted" shots, on either site.
-- 2. Give each "Not tasted" shot a taste, or delete it, until this says 0:
--
--    SELECT COUNT(*) AS not_tasted FROM espresso_shots WHERE taste IS NULL;
--
-- 3. Deploy the previous code to staging and prod, then run that SELECT once
--    more: still 0, or go back to step 2.
-- 4. The ALTER, strict for this session only. Prod's usual sql_mode would
-- turn any NULL left into a taste of 0 (which the old code would learn from
-- as a terrible shot), and it refuses ALGORITHM=INPLACE here anyway. Strict,
-- a NULL left makes it fail with "Invalid use of NULL value" and change
-- nothing. (Both tried on a private MySQL 8.0 on 2026-12-14.)
--
-- SET SESSION lock_wait_timeout = 5;
-- SET SESSION sql_mode = 'STRICT_TRANS_TABLES,NO_ENGINE_SUBSTITUTION';
-- ALTER TABLE espresso_shots MODIFY COLUMN taste DECIMAL(3,1) NOT NULL, ALGORITHM=INPLACE, LOCK=NONE;
