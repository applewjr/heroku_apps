-- Retire the nightly YouTube backup copies (2026-12-04).
-- scheduled_tasks_youtube/youtube_backup_v2.py and youtube_backup_revamp_v3.py
-- dropped and rebuilt youtube_trending_backup and youtube_trending_revamp_backup
-- every night as full copies of youtube_trending and youtube_trending_revamp.
-- Nothing else reads them: no code, dashboard or ETL query, and no view,
-- trigger, routine, event or foreign key (checked 2026-11-27). The live tables
-- stay, and so does the YouTube page.
--
-- Order (each step after the one before), one deploy:
--   1. git rm the two scripts, in the same commit as the change that removes
--      the youtube_backup and youtube_revamp_backup health checks.
--   2. Delete the two Heroku Scheduler jobs, on apple-apps and on staging if
--      it has them. A job left behind fails on the missing script (a crit
--      alert) or builds the tables again.
--   3. Deploy, staging then prod, before 4am Pacific: until then the old
--      checks still run, and the next night's YouTube load would make them
--      warn.
--   4. Run this file. It only runs the checks in section 1: the DROPs in
--      section 2 are commented out, so nothing is dropped before you've read
--      the results. If every list comes back empty, run section 2's two
--      DROP statements on their own. Prod and staging share the JawsDB, so
--      they run once.
--
-- NOT REVERSIBLE. A DROP frees the space at once and leaves no copy. These
-- tables are copies of live tables that stay, so a copy of them is optional.
-- If you want one, take it first, from your own machine (it asks for the
-- password):
--
--   mysqldump --single-transaction --no-tablespaces -h <host> -u <user> -p <database> \
--       youtube_trending_backup youtube_trending_revamp_backup \
--       | gzip > youtube_backup_tables_2026-12-04.sql.gz

SET SESSION lock_wait_timeout = 5;

-- 1. Check first: every list should come back empty. Anything listed still
-- uses a table: read its whole definition before dropping. The pattern
-- matches both backup tables, and not the live youtube_trending or
-- youtube_trending_revamp.
SELECT TABLE_NAME FROM information_schema.VIEWS
WHERE TABLE_SCHEMA = DATABASE()
  AND VIEW_DEFINITION REGEXP 'youtube_trending_(revamp_)?backup';

SELECT TRIGGER_NAME, EVENT_OBJECT_TABLE FROM information_schema.TRIGGERS
WHERE TRIGGER_SCHEMA = DATABASE()
  AND (EVENT_OBJECT_TABLE IN ('youtube_trending_backup', 'youtube_trending_revamp_backup')
       OR ACTION_STATEMENT REGEXP 'youtube_trending_(revamp_)?backup');

SELECT ROUTINE_NAME FROM information_schema.ROUTINES
WHERE ROUTINE_SCHEMA = DATABASE()
  AND ROUTINE_DEFINITION REGEXP 'youtube_trending_(revamp_)?backup';

SELECT EVENT_NAME FROM information_schema.EVENTS
WHERE EVENT_SCHEMA = DATABASE()
  AND EVENT_DEFINITION REGEXP 'youtube_trending_(revamp_)?backup';

SELECT TABLE_NAME, CONSTRAINT_NAME FROM information_schema.KEY_COLUMN_USAGE
WHERE TABLE_SCHEMA = DATABASE()
  AND REFERENCED_TABLE_NAME IN ('youtube_trending_backup', 'youtube_trending_revamp_backup');

-- 2. Drop them, only once every list above came back empty. Commented out so
-- running this file can't drop anything: run these two lines on their own,
-- without the leading "-- ".
-- DROP TABLE youtube_trending_backup;
-- DROP TABLE youtube_trending_revamp_backup;
