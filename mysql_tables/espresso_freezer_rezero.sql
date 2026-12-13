-- Espresso: bags that wait in the freezer, and re-zeroing the grinder on its
-- own, away from the shot log (routes/espresso.py, /espresso/setup).
--
-- 1. espresso_bags gets the days a bag went into and came out of the
--    freezer, and opened may be NULL: a bag can be logged going into the
--    freezer, sealed, before it's opened. Freezer days don't count toward
--    days off roast (functions/espresso.days_off_roast).
-- 2. espresso_rezeros keeps each time the grinder was re-zeroed. Shots keep
--    their grind_era as before: a new shot's is the last shot's, plus one if
--    the grinder was re-zeroed since (functions/espresso.grind_era). Its
--    first rows are the re-zeros the shots already show, one for each grind
--    era after the first, so Setup can say when it was last done.
--
-- For tables made from espresso_log.sql before this. A table made from
-- today's espresso_log.sql has all of it.
--
-- Run this, once, BEFORE deploying the code that uses it. Safe to run live:
-- the code out there never reads the new columns or table, and every bag
-- keeps its opened date (only a bag put in the freezer from the new page has
-- none). Prod and staging share the JawsDB; both are fine.
--
-- Until staging AND prod both run the new code, don't put a bag in the
-- freezer (or leave Opened blank) on either one: the older code on the other
-- app reads the same table and its espresso pages answer 500 on a bag with no
-- opened date. Bags opened as usual are fine meanwhile. Don't re-zero from
-- Setup either (use the shot's checkbox): a shot saved by the older code
-- doesn't see it.
--
-- Code deployed without it fails: the espresso pages answer 500.

SET SESSION lock_wait_timeout = 5;

ALTER TABLE espresso_bags
    MODIFY COLUMN opened  DATE  NULL,                      -- NULL only while it waits in the freezer
    ADD COLUMN frozen     DATE  NULL AFTER roast_date,     -- went in the freezer, still sealed; NULL: never frozen
    ADD COLUMN thawed     DATE  NULL AFTER frozen;         -- came out of the freezer; NULL: still in there, or never frozen

CREATE TABLE espresso_rezeros (
    id              INT           NOT NULL AUTO_INCREMENT,
    zeroed_at       DATETIME      NOT NULL,   -- Pacific time, stamped in Python
    notes           VARCHAR(255)  NOT NULL DEFAULT '',
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- The re-zeros the shots already show: the first shot of each grind era
-- after the first.
INSERT INTO espresso_rezeros (zeroed_at, notes)
SELECT MIN(pulled_at), 'From the shot log'
FROM espresso_shots
WHERE grind_era > 1
GROUP BY grind_era
ORDER BY MIN(pulled_at);

-- Check it. The first should list frozen and thawed, and opened with Null
-- YES. The other two should match: one re-zero for each grind era after the
-- first, at that era's first shot. On 2026-12-12 that was two:
-- 2023-12-19 09:37:22 (era 2) and 2026-12-11 05:26:17 (era 3).
SHOW COLUMNS FROM espresso_bags WHERE Field IN ('frozen', 'thawed', 'opened');
SELECT id, zeroed_at, notes FROM espresso_rezeros ORDER BY zeroed_at;
SELECT grind_era, MIN(pulled_at) AS first_shot, COUNT(*) AS shots FROM espresso_shots GROUP BY grind_era ORDER BY grind_era;


-- ---------------------------------------------------------------------------
-- Rollback. This loses the freezer days and every re-zero said on Setup.
--
-- 1. While the new code is still out, open every bag still in the freezer
--    (Setup, Open). The previous code needs each bag to have an opened date,
--    and so does the last line below: with prod's sql_mode it doesn't fail
--    on a missing one, it quietly makes it 0000-00-00.
-- 2. Deploy the previous code. It never reads these.
-- 3. Check this lists no bags:
--
-- SELECT id, roaster, name FROM espresso_bags WHERE opened IS NULL;
--
-- 4. Then:
--
-- SET SESSION lock_wait_timeout = 5;
-- DROP TABLE espresso_rezeros;
-- ALTER TABLE espresso_bags DROP COLUMN thawed, DROP COLUMN frozen, MODIFY COLUMN opened DATE NOT NULL;
