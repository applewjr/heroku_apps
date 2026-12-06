-- DogHorse scoring version 3 (functions/doghorse.SCORING_VERSION): five
-- rounds, the key word with 2, 2, 3, 3 and 4 new words, each round 0-20 to
-- one decimal. A puzzle's line grows to fifteen words, up to 141 characters
-- (routes/doghorse.LINE_MAX is 160), and a round's score keeps its decimal:
--
--   doghorse_puzzles.words  VARCHAR(100) -> VARCHAR(160)
--   doghorse_log.puzzle     VARCHAR(100) -> VARCHAR(160)
--   doghorse_log.score      TINYINT      -> DECIMAL(4,1)   (TINYINT would store 12.6 as 13)
--
-- Run this BEFORE deploying the version 3 code: that code writes 15-word
-- lines and decimal scores. It's safe with the code live now, since the
-- columns only get wider and a whole-number score fits DECIMAL(4,1).
-- Both tables are small; the score change copies doghorse_log, and the
-- write-behind inserts wait the second or two that takes.
--
-- Check after:
--   SELECT COLUMN_NAME, COLUMN_TYPE FROM information_schema.COLUMNS
--   WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN ('doghorse_puzzles', 'doghorse_log')
--     AND COLUMN_NAME IN ('words', 'puzzle', 'score');

SET SESSION lock_wait_timeout = 5;

ALTER TABLE doghorse_puzzles
    MODIFY words VARCHAR(160) CHARACTER SET ascii COLLATE ascii_bin NOT NULL;

ALTER TABLE doghorse_log
    MODIFY puzzle VARCHAR(160) CHARACTER SET ascii NOT NULL,
    MODIFY score DECIMAL(4,1) NULL;


-- ---------------------------------------------------------------------------
-- Rollback, only while no version 3 row has been written (a longer line or a
-- decimal score would be cut or refused):
--
-- ALTER TABLE doghorse_puzzles MODIFY words VARCHAR(100) CHARACTER SET ascii COLLATE ascii_bin NOT NULL;
-- ALTER TABLE doghorse_log MODIFY puzzle VARCHAR(100) CHARACTER SET ascii NOT NULL, MODIFY score TINYINT NULL;
