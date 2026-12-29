-- Pulse (/pulse, routes/pulse.py): James's own task list. Every table the
-- whole project needs, the ones for repeats and the calendar included, so
-- this is the only SQL to run for it.
--
-- Each table twice, the same: pulse_* is the real list, used only on the live
-- site, and pulse_try_* is a practice list for staging and local runs. Prod
-- and staging share the JawsDB, so without the second set a test on staging
-- would edit the real list (functions/pulse_store.py picks the set).
--
-- Run this BEFORE deploying the code that uses it. New tables only, nothing
-- existing is touched, so it is safe to run live. Code deployed without it
-- fails safe: the page opens and says Offline, `pulse_failed` alerts, and
-- what's typed waits on the device.
--
-- Times are UTC, unlike the site's other tables: two devices' changes are
-- compared by them, and Pacific time repeats an hour every November.
--
-- Never delete the newest row of a _changes table: its id is the list's
-- version number, and devices compare theirs with it.

SET SESSION lock_wait_timeout = 5;

-- ---------------------------------------------------------------------------
-- The real list
-- ---------------------------------------------------------------------------

-- One row per line. Nothing James does deletes a row: a line that's checked off
-- is 'done' and a removed one is 'gone'. The lines in Settings that repeat are
-- here too (place 'rule'), with their sub lines under them, and so is every
-- copy they put in the days (functions/pulse_repeats.py).
CREATE TABLE pulse_lines (
    id          CHAR(24)     CHARACTER SET ascii NOT NULL,   -- made on the device
    parent      CHAR(24)     CHARACTER SET ascii NULL,       -- the line it sits under; NULL for a top line
    place       VARCHAR(8)   CHARACTER SET ascii NOT NULL,   -- 'day', 'backlog', 'rule' (repeats, in Settings) or 'sub' (under a parent)
    day         DATE         NULL,       -- place 'day': the day it was meant for. Today shows every open line up to today. Place 'backlog': since when it waits there; NULL: not counted
    part        CHAR(1)      CHARACTER SET ascii NULL,       -- place 'day': 'a' top of the day, 'm' morning, 'd' day, 'e' evening
    pos         BIGINT       NOT NULL,   -- the order, lowest first (functions/pulse_ops.py)
    text        TEXT         NOT NULL,   -- at most 4,000 characters, checked in Python: MySQL here cuts silently
    state       VARCHAR(4)   CHARACTER SET ascii NOT NULL,   -- 'open', 'done', 'gone', 'miss' (missed, folded under the newer copy) or 'off' (a copy its repeat doesn't want anymore)
    done_at     DATETIME     NULL,       -- when it was checked off, UTC
    text_rev    BIGINT       NOT NULL,   -- the change that last set its words
    rev         BIGINT       NOT NULL,   -- the change that last touched it
    own         TINYINT      NOT NULL DEFAULT 1,   -- 1: James typed it or changed its words
    series      VARCHAR(40)  CHARACTER SET ascii NULL,       -- from a repeat (the id of its line), or a repeating event: which one
    series_day  DATE         NULL,       -- the day the repeat made it for
    slot        VARCHAR(12)  CHARACTER SET ascii NULL,       -- which of the repeat's times of the day, or 'note': a line of an event's note
    once        TINYINT      NOT NULL DEFAULT 0,   -- 1: let go when its day is over
    cal         VARCHAR(20)  NULL,       -- from Google Calendar: the calendar's short name
    cal_day     DATE         NULL,       -- the day Google gave
    PRIMARY KEY (id),
    KEY ix_rev (rev),
    KEY ix_state_day (state, day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- When each repeat is due: one row for each line with place 'rule', with the
-- same id. The words, sub lines, order and state are that line's, so pos,
-- text, kids and state aren't used here.
CREATE TABLE pulse_rules (
    id          CHAR(24)     CHARACTER SET ascii NOT NULL,
    pos         BIGINT       NOT NULL,   -- the order of the rows, and of the lines they make
    text        TEXT         NOT NULL,
    kids        JSON         NULL,       -- its sub lines
    slots       JSON         NULL,       -- [part, time, weekdays] each: ['m', '0700', [0, 2]] is 7 on Monday and Wednesday mornings
    how         VARCHAR(5)   CHARACTER SET ascii NOT NULL,   -- 'week', 'week2' (every other), 'day' (of the month), 'nth' (weekday), 'last' (day)
    month_part  CHAR(1)      CHARACTER SET ascii NULL,       -- monthly: the part of the day
    month_day   TINYINT      NULL,       -- 'day': 1 to 31
    month_nth   TINYINT      NULL,       -- 'nth': 1 to 4, or -1 for the last
    month_wd    TINYINT      NULL,       -- 'nth': 0 Monday to 6 Sunday
    starts      DATE         NULL,       -- 'week2': the first time is the first one due on or after this day
    ends        DATE         NULL,
    if_missed   VARCHAR(5)   CHARACTER SET ascii NOT NULL DEFAULT 'carry',   -- 'carry' to the next day, or 'drop'
    state       VARCHAR(4)   CHARACTER SET ascii NOT NULL DEFAULT 'open',    -- 'open' or 'gone'
    rev         BIGINT       NOT NULL,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Every change ever made, in order. A device sends each change with an id of
-- its own; the unique key is what keeps one that was sent twice from being
-- done twice.
CREATE TABLE pulse_changes (
    id          BIGINT       NOT NULL AUTO_INCREMENT,        -- the list's version number: "rev" everywhere else
    op_id       CHAR(24)     CHARACTER SET ascii NULL,       -- made on the device; NULL for the server's own changes
    device      CHAR(24)     CHARACTER SET ascii NULL,       -- which open page sent it
    kind        VARCHAR(12)  CHARACTER SET ascii NOT NULL,   -- 'add', 'text', 'move', 'check', ... (functions/pulse_ops.py)
    target      CHAR(24)     CHARACTER SET ascii NULL,       -- the line
    was         JSON         NULL,       -- what the change replaced
    became      JSON         NULL,       -- what it did, as far as later changes need to know
    at          DATETIME(3)  NOT NULL,   -- when James did it, by the device's clock set right, UTC
    PRIMARY KEY (id),
    UNIQUE KEY uq_op (op_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Everything there is one of: 'notes' (the Notes box), 'list' (this list's id,
-- new after a restore), 'out' (how often "Sign out everywhere" was used),
-- 'day' (the last day the list was made ready for), 'emailed' (when the
-- morning email last went out, UTC), 'signins' (the sign-ins that still count,
-- and until when), 'code' (the last sign-in code used), 'ends' (when the parts
-- of a day end, once James changed them), 'tabs' (the tabs above Notes, once
-- there's one more or James named the first), 'notes:' and a tab's id (the notes
-- on it), and from Google Calendar 'holidays',
-- 'hidden' (events James hid) and 'cal_read' (the last day every calendar was read).
CREATE TABLE pulse_kv (
    k           VARCHAR(40)  CHARACTER SET ascii NOT NULL,
    v           MEDIUMTEXT   NOT NULL,
    rev         BIGINT       NOT NULL,
    PRIMARY KEY (k)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- The practice list (staging, local runs): the same four
-- ---------------------------------------------------------------------------

-- One row per line. Nothing James does deletes a row: a line that's checked off
-- is 'done' and a removed one is 'gone'. The lines in Settings that repeat are
-- here too (place 'rule'), with their sub lines under them, and so is every
-- copy they put in the days (functions/pulse_repeats.py).
CREATE TABLE pulse_try_lines (
    id          CHAR(24)     CHARACTER SET ascii NOT NULL,   -- made on the device
    parent      CHAR(24)     CHARACTER SET ascii NULL,       -- the line it sits under; NULL for a top line
    place       VARCHAR(8)   CHARACTER SET ascii NOT NULL,   -- 'day', 'backlog', 'rule' (repeats, in Settings) or 'sub' (under a parent)
    day         DATE         NULL,       -- place 'day': the day it was meant for. Today shows every open line up to today. Place 'backlog': since when it waits there; NULL: not counted
    part        CHAR(1)      CHARACTER SET ascii NULL,       -- place 'day': 'a' top of the day, 'm' morning, 'd' day, 'e' evening
    pos         BIGINT       NOT NULL,   -- the order, lowest first (functions/pulse_ops.py)
    text        TEXT         NOT NULL,   -- at most 4,000 characters, checked in Python: MySQL here cuts silently
    state       VARCHAR(4)   CHARACTER SET ascii NOT NULL,   -- 'open', 'done', 'gone', 'miss' (missed, folded under the newer copy) or 'off' (a copy its repeat doesn't want anymore)
    done_at     DATETIME     NULL,       -- when it was checked off, UTC
    text_rev    BIGINT       NOT NULL,   -- the change that last set its words
    rev         BIGINT       NOT NULL,   -- the change that last touched it
    own         TINYINT      NOT NULL DEFAULT 1,   -- 1: James typed it or changed its words
    series      VARCHAR(40)  CHARACTER SET ascii NULL,       -- from a repeat (the id of its line), or a repeating event: which one
    series_day  DATE         NULL,       -- the day the repeat made it for
    slot        VARCHAR(12)  CHARACTER SET ascii NULL,       -- which of the repeat's times of the day, or 'note': a line of an event's note
    once        TINYINT      NOT NULL DEFAULT 0,   -- 1: let go when its day is over
    cal         VARCHAR(20)  NULL,       -- from Google Calendar: the calendar's short name
    cal_day     DATE         NULL,       -- the day Google gave
    PRIMARY KEY (id),
    KEY ix_rev (rev),
    KEY ix_state_day (state, day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- When each repeat is due: one row for each line with place 'rule', with the
-- same id. The words, sub lines, order and state are that line's, so pos,
-- text, kids and state aren't used here.
CREATE TABLE pulse_try_rules (
    id          CHAR(24)     CHARACTER SET ascii NOT NULL,
    pos         BIGINT       NOT NULL,   -- the order of the rows, and of the lines they make
    text        TEXT         NOT NULL,
    kids        JSON         NULL,       -- its sub lines
    slots       JSON         NULL,       -- [part, time, weekdays] each: ['m', '0700', [0, 2]] is 7 on Monday and Wednesday mornings
    how         VARCHAR(5)   CHARACTER SET ascii NOT NULL,   -- 'week', 'week2' (every other), 'day' (of the month), 'nth' (weekday), 'last' (day)
    month_part  CHAR(1)      CHARACTER SET ascii NULL,       -- monthly: the part of the day
    month_day   TINYINT      NULL,       -- 'day': 1 to 31
    month_nth   TINYINT      NULL,       -- 'nth': 1 to 4, or -1 for the last
    month_wd    TINYINT      NULL,       -- 'nth': 0 Monday to 6 Sunday
    starts      DATE         NULL,       -- 'week2': the first time is the first one due on or after this day
    ends        DATE         NULL,
    if_missed   VARCHAR(5)   CHARACTER SET ascii NOT NULL DEFAULT 'carry',   -- 'carry' to the next day, or 'drop'
    state       VARCHAR(4)   CHARACTER SET ascii NOT NULL DEFAULT 'open',    -- 'open' or 'gone'
    rev         BIGINT       NOT NULL,
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Every change ever made, in order. A device sends each change with an id of
-- its own; the unique key is what keeps one that was sent twice from being
-- done twice.
CREATE TABLE pulse_try_changes (
    id          BIGINT       NOT NULL AUTO_INCREMENT,        -- the list's version number: "rev" everywhere else
    op_id       CHAR(24)     CHARACTER SET ascii NULL,       -- made on the device; NULL for the server's own changes
    device      CHAR(24)     CHARACTER SET ascii NULL,       -- which open page sent it
    kind        VARCHAR(12)  CHARACTER SET ascii NOT NULL,   -- 'add', 'text', 'move', 'check', ... (functions/pulse_ops.py)
    target      CHAR(24)     CHARACTER SET ascii NULL,       -- the line
    was         JSON         NULL,       -- what the change replaced
    became      JSON         NULL,       -- what it did, as far as later changes need to know
    at          DATETIME(3)  NOT NULL,   -- when James did it, by the device's clock set right, UTC
    PRIMARY KEY (id),
    UNIQUE KEY uq_op (op_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Everything there is one of: 'notes' (the Notes box), 'list' (this list's id,
-- new after a restore), 'out' (how often "Sign out everywhere" was used),
-- 'day' (the last day the list was made ready for), 'emailed' (when the
-- morning email last went out, UTC), 'signins' (the sign-ins that still count,
-- and until when), 'code' (the last sign-in code used), 'ends' (when the parts
-- of a day end, once James changed them), 'tabs' (the tabs above Notes, once
-- there's one more or James named the first), 'notes:' and a tab's id (the notes
-- on it), and from Google Calendar 'holidays',
-- 'hidden' (events James hid) and 'cal_read' (the last day every calendar was read).
CREATE TABLE pulse_try_kv (
    k           VARCHAR(40)  CHARACTER SET ascii NOT NULL,
    v           MEDIUMTEXT   NOT NULL,
    rev         BIGINT       NOT NULL,
    PRIMARY KEY (k)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first). This deletes the list, so
-- download it from Pulse's Settings before:
--
-- DROP TABLE pulse_lines, pulse_rules, pulse_changes, pulse_kv;
-- DROP TABLE pulse_try_lines, pulse_try_rules, pulse_try_changes, pulse_try_kv;
