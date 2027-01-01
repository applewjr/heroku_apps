-- Espresso's shot log (routes/espresso.py): the bags, the machine's pressure
-- profiles and every shot pulled, logged on /espresso. It replaces the Google
-- Form and its three sheets, and copies over the history they collected.
--
-- It copies the history once, from the nightly copies of the sheets
-- (espresso_data, espresso_bean, espresso_profile). A shot sent to the form
-- after that is left behind, so in this order:
--
-- 1. Stop the Google Form taking responses.
-- 2. Let the nightly import run once more, then check nothing is missing:
--    this should match the form's newest response and its count (they were
--    2025-02-22 07:33:37 and 234 on 2026-12-10).
--      SELECT MAX(STR_TO_DATE(`Timestamp`, '%c/%e/%Y %H:%i:%s')), COUNT(*) FROM espresso_data;
-- 3. Run this, once. The old tables are only read, so it is safe to run live
--    and the current code never notices. Prod and staging share the JawsDB;
--    both are fine.
-- 4. Deploy the code that uses it.
--
-- Code deployed without it fails: the espresso pages answer 500.
--
-- These are the tables as they stand on prod, with every later change
-- folded in (espresso_shots' columns in prod's order).

SET SESSION lock_wait_timeout = 5;

-- One row per bag of beans. More than one can be open at a time.
CREATE TABLE espresso_bags (
    id              INT           NOT NULL AUTO_INCREMENT,
    roaster         VARCHAR(60)   NOT NULL,
    name            VARCHAR(80)   NOT NULL,   -- roaster + name is the bean: another bag of it has the same two
    roast           VARCHAR(12)   NOT NULL,   -- 'Light', 'Medium', 'Medium Dark' or 'Dark': James's own call, by eye
    roast_label     VARCHAR(40)   NOT NULL DEFAULT '',   -- the roast as the bag puts it ('Omni', 'filter'). This and the next four are what the bag says, as it says it: '' if it doesn't
    origin          VARCHAR(80)   NOT NULL DEFAULT '',
    process         VARCHAR(60)   NOT NULL DEFAULT '',
    variety         VARCHAR(80)   NOT NULL DEFAULT '',
    altitude        VARCHAR(40)   NOT NULL DEFAULT '',   -- as printed: '1,900-2,100 masl'
    decaf           TINYINT       NOT NULL DEFAULT 0,
    roast_date      DATE          NULL,       -- NULL: not printed on the bag
    frozen          DATE          NULL,       -- went in the freezer, still sealed; NULL: never frozen
    thawed          DATE          NULL,       -- came out of the freezer; NULL: still in there, or never frozen
    opened          DATE          NULL,       -- NULL only while it waits in the freezer
    finished        DATE          NULL,       -- NULL while it's open
    size_g          SMALLINT      NULL,
    notes           VARCHAR(255)  NOT NULL DEFAULT '',   -- tasting notes
    general_notes   VARCHAR(255)  NOT NULL DEFAULT '',   -- anything else
    green_g         SMALLINT      NULL,       -- these four are for beans James roasted (roaster 'Self'), whose size_g is the roasted yield
    first_crack_s   SMALLINT      NULL,       -- seconds into the roast that the pops started coming together, not a lone early one
    roast_s         SMALLINT      NULL,       -- seconds the whole roast took
    roast_notes     VARCHAR(255)  NOT NULL DEFAULT '',
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- One row per version of a pressure profile. The machine holds one version
-- per letter: programming a new one into a letter turns the old one off.
-- Rows are never changed or deleted, so each shot keeps what it was pulled on.
CREATE TABLE espresso_profiles (
    id              INT           NOT NULL AUTO_INCREMENT,
    version         VARCHAR(8)    NOT NULL,   -- 'E5': letter E, fifth version
    letter          CHAR(1)       NOT NULL,
    label           VARCHAR(60)   NOT NULL,
    t1              DECIMAL(4,1)  NOT NULL,   -- up to five steps: t seconds at p bar. The machine holds the last pressure until it's turned off, so the last steps' seconds aren't how long they ran
    p1              DECIMAL(3,1)  NOT NULL,
    t2              DECIMAL(4,1)  NOT NULL DEFAULT 0,
    p2              DECIMAL(3,1)  NOT NULL DEFAULT 0,
    t3              DECIMAL(4,1)  NOT NULL DEFAULT 0,
    p3              DECIMAL(3,1)  NOT NULL DEFAULT 0,
    t4              DECIMAL(4,1)  NOT NULL DEFAULT 0,
    p4              DECIMAL(3,1)  NOT NULL DEFAULT 0,
    t5              DECIMAL(4,1)  NOT NULL DEFAULT 0,
    p5              DECIMAL(3,1)  NOT NULL DEFAULT 0,
    active          TINYINT       NOT NULL DEFAULT 1,   -- on the machine, and all right to suggest
    PRIMARY KEY (id),
    UNIQUE KEY uq_version (version)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- One row per shot.
CREATE TABLE espresso_shots (
    id              INT           NOT NULL AUTO_INCREMENT,
    pulled_at       DATETIME      NOT NULL,   -- Pacific time, stamped in Python
    bag_id          INT           NOT NULL,   -- espresso_bags.id
    profile_id      INT           NOT NULL,   -- espresso_profiles.id
    grind           DECIMAL(4,1)  NOT NULL,   -- the Niche's dial: lower is finer
    grind_era       SMALLINT      NOT NULL,   -- goes up one each time the grinder is re-zeroed: grind means nothing across eras
    dose_g          DECIMAL(4,1)  NOT NULL,   -- ground coffee in
    out_g           DECIMAL(5,1)  NOT NULL,   -- espresso out
    temp_f          DECIMAL(4,1)  NOT NULL,
    total_s         SMALLINT      NULL,       -- pump on to pump off: from 2026-12-10, tapped on the page; before, read off the machine
    flow_s          SMALLINT      NULL,       -- from 2026-12-10, first drip to pump off, tapped on the page; before, first drip to last drip, read off the scale
    taste           DECIMAL(3,1)  NULL,       -- 1 to 10: whole numbers from 2026-12-12, in halves before; NULL not tasted (the shot still says how the beans ran)
    balance         TINYINT       NULL,       -- the first scale, no longer read: -2 sour, -1 a bit sour, 0 balanced, 1 a bit bitter, 2 bitter; NULL not said
    bad             TINYINT       NOT NULL DEFAULT 0,   -- channeled, gushed or otherwise went wrong: left out of the model
    prep            VARCHAR(255)  NULL,       -- the espresso_prep ids used, as FIND_IN_SET reads them ('1,4'); '' none; NULL not asked (before prep was logged, or none listed yet)
    pick           VARCHAR(4)    NULL,       -- 'next' or 'safe': pulled as that suggestion said; '' the taster's own settings; NULL before there were suggestions, or if they were for someone else
    notes           VARCHAR(255)  NOT NULL DEFAULT '',
    form_id         CHAR(16)      NULL,       -- made by the page with each form, so a form sent twice saves one shot
    taster          VARCHAR(20)   NOT NULL DEFAULT 'James',   -- whose taste and balance these are: each taster's suggestions come from their own
    sour            TINYINT       NULL,       -- 0 not sour, 1 a bit, 2 very; NULL not said
    bitter          TINYINT       NULL,       -- the same for bitter: a shot can be both
    shown           VARCHAR(500)  NULL,       -- the suggestions the page showed, as JSON ({"who", "next", "safe"}), so pick can be worked out again; NULL before 2026-12, or none shown
    PRIMARY KEY (id),
    UNIQUE KEY uq_form (form_id),
    KEY ix_pulled_at (pulled_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Not read any more: the re-zeros are in espresso_upkeep, and this stays as it
-- was. One row per time the grinder was re-zeroed.
CREATE TABLE espresso_rezeros (
    id              INT           NOT NULL AUTO_INCREMENT,
    zeroed_at       DATETIME      NOT NULL,   -- Pacific time, stamped in Python
    notes           VARCHAR(255)  NOT NULL DEFAULT '',
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- One row per prep tool or habit a shot can say it used (WDT, a puck
-- screen), listed on Setup. Rows are never deleted, so each shot keeps what
-- it used.
CREATE TABLE espresso_prep (
    id              INT           NOT NULL AUTO_INCREMENT,
    name            VARCHAR(40)   NOT NULL,
    state           VARCHAR(9)    NOT NULL DEFAULT 'usual',   -- 'usual': on the shot form, ticked to start; 'sometimes': on it, not ticked; 'compare': on it, ticked when it's its turn; 'off': not on it
    linked          INT           NULL,       -- the same number on prep a shot uses one of and never two (a naked or a spouted portafilter): the lowest of their ids; NULL: on its own
    place           INT           NULL,       -- where it is on the shot form, 1 first; NULL (never put in order) goes last
    PRIMARY KEY (id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- The kinds of upkeep for the machine and grinder, listed on Setup. Never
-- deleted, so what was done keeps its name.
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

-- One row each time something was done. A new shot's grind_era is the last
-- shot's, plus one if the grinder was re-zeroed since that shot.
CREATE TABLE espresso_upkeep (
    id              INT           NOT NULL AUTO_INCREMENT,
    kind_id         INT           NOT NULL,   -- espresso_upkeep_kinds.id
    done_at         DATETIME      NOT NULL,   -- Pacific time, stamped in Python; noon when only the day is known
    moved           DECIMAL(4,1)  NULL,       -- a re-zero only: the old grind number less the new one for the same grind (4.5 when what was 13 is 8.5 now); NULL not said
    notes           VARCHAR(255)  NOT NULL DEFAULT '',
    PRIMARY KEY (id),
    KEY ix_kind_done (kind_id, done_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- One row per pour off the scale, sent by James's PC. Most old shots never had
-- one, and a pour may have no shot, so both sides are optional.
CREATE TABLE espresso_pours (
    id              INT           NOT NULL AUTO_INCREMENT,
    shot_id         INT           NULL,       -- espresso_shots.id; NULL: no shot found for it yet
    dripped_at      DATETIME(1)   NOT NULL,   -- the first drip, Pacific time like pulled_at
    ended_at        DATETIME(1)   NOT NULL,   -- the last drops
    out_g           DECIMAL(5,1)  NOT NULL,   -- what landed, by the scale
    gap             TINYINT       NOT NULL DEFAULT 0,   -- 1: over a second is missing somewhere in it
    readings        TEXT          NOT NULL,   -- JSON: [[seconds since the first drip, grams], ...], about 9 a second, from 5 seconds before the first drip to 5 after the end. The grams are as the scale showed them: a cup that wasn't tared is still in there
    PRIMARY KEY (id),
    UNIQUE KEY uq_shot (shot_id),
    UNIQUE KEY uq_dripped (dripped_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO espresso_upkeep_kinds (name, every_days, rezero)
VALUES ('Backflush', 21, 0)
      ,('Machine deep clean', 180, 0)
      ,('Water filter', 90, 0)
      ,('Grinder deep clean', 180, 0)
      ,('Grinder re-zero', NULL, 1);


-- ---------------------------------------------------------------------------
-- The history. All 46 bags ('UNK' and 'TBD' dates become NULL):

INSERT INTO espresso_bags (roaster, name, roast, decaf, roast_date, opened, finished, size_g, notes)
SELECT TRIM(brand)
      ,TRIM(style)
      ,roast
      ,decaf = '1'
      ,CASE WHEN roast_date LIKE '%/%/%' THEN STR_TO_DATE(roast_date, '%c/%e/%Y') END
      ,STR_TO_DATE(opened, '%c/%e/%Y')
      ,CASE WHEN finished LIKE '%/%/%' THEN STR_TO_DATE(finished, '%c/%e/%Y') END
      ,size_grams
      ,TRIM(notes)
FROM espresso_bean
ORDER BY STR_TO_DATE(opened, '%c/%e/%Y');

-- The 12 real profile versions (E1 was a placeholder, never pulled). The
-- five with no end date are the ones on the machine.
INSERT INTO espresso_profiles (version, letter, label, t1, p1, t2, p2, t3, p3, t4, p4, t5, p5, active)
SELECT profile_set
      ,rocket_profile
      ,CASE WHEN notes LIKE '%6 bar tail%' THEN CONCAT(profile_use, ', 6 bar tail') ELSE profile_use END
      ,t1, p1, t2, p2, t3, p3, t4, p4, t5, p5
      ,profile_stop_date >= '2099'
FROM espresso_profile
WHERE CAST(t1 AS DECIMAL(4,1)) > 0
ORDER BY profile_start_date, profile_set;

-- All 233 double shots. The one single stays in espresso_data, and so do the
-- old form's scores other than taste. Each gets the bag of its bean that was
-- open that day (or the newest opened by two days after), and the profile
-- version its letter held that day. The grinder was re-zeroed once, on
-- 2023-12-19.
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
    WHERE e.`Number of Shots` = '2'
) d
INNER JOIN espresso_profile p
    ON p.rocket_profile = d.`Rocket Profile [Profile]`
    AND d.pulled_at BETWEEN p.profile_start_date AND p.profile_stop_date
INNER JOIN espresso_profiles v
    ON v.version = p.profile_set
ORDER BY d.pulled_at;

-- The one re-zero the shots show (the first shot of grind era 2).
INSERT INTO espresso_rezeros (zeroed_at, notes)
SELECT MIN(pulled_at), 'From the shot log'
FROM espresso_shots
WHERE grind_era > 1
GROUP BY grind_era
ORDER BY MIN(pulled_at);

INSERT INTO espresso_upkeep (kind_id, done_at, notes)
SELECT k.id
      ,r.zeroed_at
      ,r.notes
FROM espresso_rezeros r
INNER JOIN espresso_upkeep_kinds k ON k.rezero = 1;

-- Check it: should say 46, 12, 233, 233, 1.
SELECT (SELECT COUNT(*) FROM espresso_bags) AS bags
      ,(SELECT COUNT(*) FROM espresso_profiles) AS profiles
      ,(SELECT COUNT(*) FROM espresso_shots) AS shots
      ,(SELECT COUNT(*)
        FROM espresso_shots s
        INNER JOIN espresso_bags g ON g.id = s.bag_id
        INNER JOIN espresso_profiles v ON v.id = s.profile_id) AS shots_with_a_bag_and_profile
      ,(SELECT COUNT(*) FROM espresso_rezeros) AS rezeros;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads these). This
-- loses any shot logged on /espresso since:
--
-- DROP TABLE espresso_pours;
-- DROP TABLE espresso_upkeep;
-- DROP TABLE espresso_upkeep_kinds;
-- DROP TABLE espresso_prep;
-- DROP TABLE espresso_rezeros;
-- DROP TABLE espresso_shots;
-- DROP TABLE espresso_bags;
-- DROP TABLE espresso_profiles;
