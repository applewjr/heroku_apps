-- Circuits added pairs: room for a tile's whole text up to 40 characters
-- (functions/circuits.py MAX_CELL_LEN, 24 until 2026-12-13, when a real clue
-- ran 28: YOU GLAD I DIDN'T SAY BANANA). A pair James adds from
-- /circuits_admin can name a whole tile, so each side gets a tile's length.
--
-- Run this BEFORE deploying the code that allows 40. Both columns only get
-- longer, in place: the table is utf8mb4 and 40 characters still takes a
-- 1-byte length, so no table copy is needed. ALGORITHM=INPLACE and
-- LOCK=NONE make MySQL refuse, rather than copy the table, if it ever
-- couldn't. Nothing else is touched: safe to run live. Prod and staging
-- share the JawsDB; both are fine.
--
-- Code deployed without it does not fail safe: JawsDB isn't in strict mode,
-- so a pair side over 24 characters would be stored cut short, with no
-- error, and never match its tile. Boards themselves need nothing:
-- circuits_boards.cells is VARCHAR(2000) and the code refuses a board whose
-- text is longer.

SET SESSION lock_wait_timeout = 5;

ALTER TABLE circuits_pairs
    MODIFY first_word   VARCHAR(40) NOT NULL,
    MODIFY second_word  VARCHAR(40) NOT NULL,
    ALGORITHM=INPLACE, LOCK=NONE;


-- ---------------------------------------------------------------------------
-- Rollback: none needed. The previous code reads and writes the longer
-- columns as it did the shorter ones.
