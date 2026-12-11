-- Espresso's shot log: who tasted each shot (routes/espresso.py). Taste is
-- personal, so each taster's suggestions come from their own shots alone.
--
-- For an espresso_shots table made from espresso_log.sql before it had this
-- column. A table made from today's espresso_log.sql has it already.
--
-- It adds the column, which makes every shot so far James's (they are: only
-- his were copied over), then copies over the three double shots in
-- espresso_data that were someone else's.
--
-- Run this, once, BEFORE deploying the code that uses it. One column with a
-- default, added in place, and three new rows: safe to run live, and the
-- code already out there never notices. Prod and staging share the JawsDB;
-- both are fine.
--
-- Code deployed without it fails: the espresso pages answer 500.

SET SESSION lock_wait_timeout = 5;

ALTER TABLE espresso_shots
    ADD COLUMN taster VARCHAR(20) NOT NULL DEFAULT 'James',   -- whose taste and balance these are
    ALGORITHM=INSTANT;

-- The same copy espresso_log.sql makes, for everyone but James.
INSERT INTO espresso_shots (pulled_at, bag_id, profile_id, grind, grind_era, dose_g, out_g, temp_f, total_s, flow_s, taster, taste, notes)
SELECT d.pulled_at
      ,(SELECT g.id
        FROM espresso_bags g
        WHERE g.roaster = TRIM(d.`Coffee Brand`)
            AND g.name = TRIM(d.`Coffee Roast Name`)
            AND g.opened <= DATE_ADD(DATE(d.pulled_at), INTERVAL 2 DAY)
        ORDER BY DATE(d.pulled_at) BETWEEN g.opened AND COALESCE(g.finished, '2099-12-31') DESC, g.opened DESC, g.id DESC
        LIMIT 1)
      ,v.id
      ,d.`Niche Grind Setting`
      ,CASE WHEN d.pulled_at < '2023-12-19 09:37:22' THEN 1 ELSE 2 END
      ,d.`Ground Coffee in Portafilter Grams`
      ,d.`Espresso Liquid Out Grams`
      ,d.`Water Temp F`
      ,NULLIF(d.`Extraction Time in Seconds`, '')
      ,NULLIF(d.`Espresso Flow Time in Seconds`, '')
      ,TRIM(d.`User's Name`)
      ,d.`Outcomes [Overall Taste]`
      ,TRIM(d.`Any Other Notes`)
FROM (
    SELECT e.*, STR_TO_DATE(e.`Timestamp`, '%c/%e/%Y %H:%i:%s') AS pulled_at
    FROM espresso_data e
    WHERE TRIM(e.`User's Name`) <> 'James'
        AND e.`Number of Shots` = '2'
) d
INNER JOIN espresso_profile p
    ON p.rocket_profile = d.`Rocket Profile [Profile]`
    AND d.pulled_at BETWEEN p.profile_start_date AND p.profile_stop_date
INNER JOIN espresso_profiles v
    ON v.version = p.profile_set
ORDER BY d.pulled_at;

-- Check it: should say James 230 (plus any logged on /espresso since) and 3
-- for the other taster.
SELECT taster, COUNT(*) AS shots
FROM espresso_shots
GROUP BY taster;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this column). The
-- other taster's shots go first, or they'd turn into James's:
--
-- SET SESSION lock_wait_timeout = 5;
-- DELETE FROM espresso_shots WHERE taster <> 'James';
-- ALTER TABLE espresso_shots DROP COLUMN taster, ALGORITHM=INSTANT;
