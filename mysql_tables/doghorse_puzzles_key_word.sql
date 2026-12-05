-- DogHorse, second change (after doghorse_puzzles.sql): the daily game becomes
-- the key-word format. A day is now a key word with two, three and four new
-- words, ten in all, so `words` holds the puzzle's line,
-- `key | two words | three words | four words`, up to 95 characters.
--
-- The five-word puzzles queued so far can't be played as key-word puzzles,
-- so they go too: the DELETE empties the queue. Puzzle numbers start again
-- at #1 on the first key-word day. Until a key-word puzzle is queued, the
-- page says there's no puzzle yet; it never errors.
--
-- Order:
--   1. Run this. The ALTER is safe under either version of the code.
--   2. Deploy the key-word code.
--   3. Paste the key-word batch into /doghorse_admin, Check, then Add.
-- Code deployed before the DELETE runs skips the five-word rows as if
-- those days had no puzzle.

SET SESSION lock_wait_timeout = 5;

ALTER TABLE doghorse_puzzles
    MODIFY words VARCHAR(100) CHARACTER SET ascii COLLATE ascii_bin NOT NULL;

DELETE FROM doghorse_puzzles;


-- ---------------------------------------------------------------------------
-- Rollback: the five-word puzzles can only come back by pasting their
-- batch again into the five-word admin page. The column can stay wide; to
-- narrow it, the key-word rows must go first:
--
-- DELETE FROM doghorse_puzzles;
-- ALTER TABLE doghorse_puzzles MODIFY words VARCHAR(48) CHARACTER SET ascii COLLATE ascii_bin NOT NULL;
