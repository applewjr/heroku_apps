-- Espresso: the puck prep each shot used, and what a bag's label says about
-- its beans (routes/espresso.py: /espresso and /espresso/setup).
--
-- 1. espresso_prep is the list of prep tools and habits (WDT, a puck screen,
--    a blind shaker), kept on Setup. Each is 'usual' (on the shot form,
--    ticked to start), 'sometimes' (on it, not ticked) or 'off'. A new tool
--    is added there, with no code change.
-- 2. espresso_shots.prep keeps which ones a shot used, as their ids. NULL is
--    a shot from before (not asked), so every shot logged until now stays
--    NULL.
-- 3. espresso_bags gets five optional boxes for what the label says, as it
--    says it: origin, process, variety, altitude and its own word for the
--    roast. roast stays James's own call, by eye.
--
-- For tables made from espresso_log.sql before this. A table made from
-- today's espresso_log.sql has all of it.
--
-- Run this, once, BEFORE deploying the code that uses it. Safe to run live:
-- the code out there never reads the new table or columns, and their
-- defaults are what it would want (a shot it saves has prep NULL: not
-- asked). Prod and staging share the JawsDB; both are fine, even while one
-- runs older code than the other.
--
-- Code deployed without it fails: the espresso pages answer 500.

SET SESSION lock_wait_timeout = 5;

CREATE TABLE espresso_prep (
    id              INT           NOT NULL AUTO_INCREMENT,
    name            VARCHAR(40)   NOT NULL,
    state           VARCHAR(9)    NOT NULL DEFAULT 'usual',   -- 'usual': on the shot form, ticked to start; 'sometimes': on it, not ticked; 'off': not on it
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

ALTER TABLE espresso_shots
    ADD COLUMN prep  VARCHAR(255)  NULL AFTER bad;   -- espresso_prep ids, as FIND_IN_SET reads them ('1,4'); '' none; NULL not asked

ALTER TABLE espresso_bags
    ADD COLUMN roast_label  VARCHAR(40)  NOT NULL DEFAULT '' AFTER roast,         -- the roast as the bag puts it; '' if it doesn't
    ADD COLUMN origin       VARCHAR(80)  NOT NULL DEFAULT '' AFTER roast_label,
    ADD COLUMN process      VARCHAR(60)  NOT NULL DEFAULT '' AFTER origin,
    ADD COLUMN variety      VARCHAR(80)  NOT NULL DEFAULT '' AFTER process,
    ADD COLUMN altitude     VARCHAR(40)  NOT NULL DEFAULT '' AFTER variety;   -- as printed: '1,900-2,100 masl'

-- Check it. The first should list the three columns of espresso_prep (and no
-- rows from the second); the third should say prep, Null YES; the fourth the
-- five new bag columns. The last should be every shot and every bag: none
-- has anything in the new columns yet.
SHOW COLUMNS FROM espresso_prep;
SELECT id, name, state FROM espresso_prep;
SHOW COLUMNS FROM espresso_shots WHERE Field = 'prep';
SHOW COLUMNS FROM espresso_bags WHERE Field IN ('roast_label', 'origin', 'process', 'variety', 'altitude');
SELECT (SELECT COUNT(*) FROM espresso_shots WHERE prep IS NULL) AS shots_not_asked
      ,(SELECT COUNT(*) FROM espresso_shots) AS shots
      ,(SELECT COUNT(*) FROM espresso_bags WHERE CONCAT(roast_label, origin, process, variety, altitude) = '') AS bags_blank
      ,(SELECT COUNT(*) FROM espresso_bags) AS bags;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads these). This
-- loses the prep list, every shot's prep and what the labels said:
--
-- SET SESSION lock_wait_timeout = 5;
-- ALTER TABLE espresso_bags DROP COLUMN altitude, DROP COLUMN variety, DROP COLUMN process, DROP COLUMN origin, DROP COLUMN roast_label;
-- ALTER TABLE espresso_shots DROP COLUMN prep;
-- DROP TABLE espresso_prep;
