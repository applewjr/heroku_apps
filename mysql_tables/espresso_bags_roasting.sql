-- Espresso's bags: what to keep about a home roast, and a place
-- for notes other than tasting notes (routes/espresso.py). All optional, so
-- every bag so far just has them blank.
--
-- For an espresso_bags table made from espresso_log.sql before it had these
-- columns. A table made from today's espresso_log.sql has them already.
--
-- Run this, once, BEFORE deploying the code that uses it. New columns only,
-- added in place: safe to run live, and the code already out there never
-- notices. Prod and staging share the JawsDB; both are fine.
--
-- Code deployed without it fails: the espresso pages answer 500.

SET SESSION lock_wait_timeout = 5;

ALTER TABLE espresso_bags
    ADD COLUMN general_notes  VARCHAR(255)  NOT NULL DEFAULT '',   -- anything but tasting notes, which are in notes
    ADD COLUMN green_g        SMALLINT      NULL,       -- these four are for beans James roasted (roaster 'Self'), whose size_g is the roasted yield
    ADD COLUMN first_crack_s  SMALLINT      NULL,       -- seconds into the roast that the pops started coming together, not a lone early one
    ADD COLUMN roast_s        SMALLINT      NULL,       -- seconds the whole roast took
    ADD COLUMN roast_notes    VARCHAR(255)  NOT NULL DEFAULT '',
    ALGORITHM=INSTANT;

-- Check it: should list those five.
SHOW COLUMNS FROM espresso_bags WHERE Field IN ('general_notes', 'green_g', 'first_crack_s', 'roast_s', 'roast_notes');


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads these). This
-- loses anything entered in them:
--
-- SET SESSION lock_wait_timeout = 5;
-- ALTER TABLE espresso_bags DROP COLUMN general_notes, DROP COLUMN green_g, DROP COLUMN first_crack_s,
--     DROP COLUMN roast_s, DROP COLUMN roast_notes, ALGORITHM=INSTANT;
