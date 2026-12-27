-- Upkeep for the espresso machine and grinder: what's done now and then
-- (a backflush, a new water filter), when, and when it's due again. The
-- grinder re-zero moves in here as one of the kinds.
--
-- Run this once, before deploying the code that uses it. It only adds
-- tables, and the code now live never notices. If a re-zero is logged or
-- undone after this and before the deploy, do step 4 last thing before it.
-- espresso_rezeros stays as it is, and nothing reads it after the deploy.

SET SESSION lock_wait_timeout = 5;

-- 1. The kinds of upkeep. Never deleted, so what was done keeps its name.
CREATE TABLE espresso_upkeep_kinds (
    id              INT           NOT NULL AUTO_INCREMENT,
    name            VARCHAR(40)   NOT NULL,
    every_days      SMALLINT      NULL,       -- due this many days after it was last done; NULL: never by days
    every_shots     SMALLINT      NULL,       -- or this many shots after, whichever comes first; NULL: never by shots
    rezero          TINYINT       NOT NULL DEFAULT 0,   -- 1 on the grinder re-zero alone: the next shot starts the grind numbers over
    active          TINYINT       NOT NULL DEFAULT 1,   -- 0: off the list, what was done is kept
    PRIMARY KEY (id),
    UNIQUE KEY uq_name (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- 2. One row each time something was done.
CREATE TABLE espresso_upkeep (
    id              INT           NOT NULL AUTO_INCREMENT,
    kind_id         INT           NOT NULL,   -- espresso_upkeep_kinds.id
    done_at         DATETIME      NOT NULL,   -- Pacific time, stamped in Python; noon when only the day is known
    moved           DECIMAL(4,1)  NULL,       -- a re-zero only: the old grind number less the new one for the same grind (4.5 when what was 13 is 8.5 now); NULL not said
    notes           VARCHAR(255)  NOT NULL DEFAULT '',
    PRIMARY KEY (id),
    KEY ix_kind_done (kind_id, done_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO espresso_upkeep_kinds (name, every_days, rezero)
VALUES ('Backflush', 21, 0)
      ,('Machine deep clean', 180, 0)
      ,('Water filter', 90, 0)
      ,('Grinder deep clean', 180, 0)
      ,('Grinder re-zero', NULL, 1);

-- 3. The re-zeros so far.
INSERT INTO espresso_upkeep (kind_id, done_at, notes)
SELECT k.id
      ,r.zeroed_at
      ,r.notes
FROM espresso_rezeros r
INNER JOIN espresso_upkeep_kinds k ON k.rezero = 1
WHERE NOT EXISTS (
    SELECT 1
    FROM espresso_upkeep u
    WHERE u.kind_id = k.id
      AND u.done_at = r.zeroed_at
);

-- 4. Only if a re-zero was logged or undone in the app since step 3. With
-- nobody saving in it from here to the deploy, run step 3 again (it copies
-- only what's missing), then this, which drops a copy whose re-zero was since
-- undone. Only one with no shot after it can have been. NEVER after the
-- deploy: re-zeros are logged only here by then, and this would drop them.
--   DELETE u
--   FROM espresso_upkeep u
--   INNER JOIN espresso_upkeep_kinds k ON k.id = u.kind_id
--   LEFT JOIN espresso_rezeros r ON r.zeroed_at = u.done_at
--   WHERE k.rezero = 1
--     AND r.zeroed_at IS NULL
--     AND NOT EXISTS (SELECT 1 FROM espresso_shots s WHERE s.pulled_at >= u.done_at);

-- Check: these two counts should be the same.
SELECT (SELECT COUNT(*) FROM espresso_rezeros) AS rezeros
      ,(SELECT COUNT(*)
        FROM espresso_upkeep u
        INNER JOIN espresso_upkeep_kinds k ON k.id = u.kind_id
        WHERE k.rezero = 1) AS copied;

-- To undo it all (only before the deploy):
--   DROP TABLE espresso_upkeep;
--   DROP TABLE espresso_upkeep_kinds;
