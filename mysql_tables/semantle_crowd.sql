-- Semantle crowd word corrections: the ✗ on a word /semantle suggested
-- ("Semantle didn't know this word"), and James's Remove and Allow on
-- /semantle_admin (routes/semantle.py, "word reports"; mechanics in
-- crowd.py). Semantle's own tables: no other game's corrections reach
-- Semantle, and these reach no other game. Same four-table shape as
-- cube_clear_crowd.sql.
--
-- Run this BEFORE deploying the code that uses it, with semantle_boards.sql.
-- Four new tables, nothing existing is touched, so it is safe to run live
-- and the current code never notices. Prod and staging share the JawsDB;
-- both are fine.
--
-- Code deployed without these tables fails safe: /semantle solves with no
-- words removed (retrying every 5 minutes), votes are lost behind a
-- `semantle_vote_failed` alert, and /semantle_admin's word tabs show the
-- error (its Today's Word tab still works).

SET SESSION lock_wait_timeout = 5;

-- One row per (word, kind of vote, player). A "player" is an HMAC of the
-- visitor's IP (crowd.player_hash), never the IP itself.
CREATE TABLE semantle_word_votes (
    id          INT           NOT NULL AUTO_INCREMENT,
    word        VARCHAR(50)   NOT NULL,
    vote        VARCHAR(16)   NOT NULL,   -- 'invalid' or 'missing'
    voter_hash  CHAR(32)      NOT NULL,
    puzzle      VARCHAR(120)  NULL,       -- Semantle's game number that day, e.g. '1765'
    created_at  DATETIME      NOT NULL,   -- Pacific time, stamped in Python
    PRIMARY KEY (id),
    UNIQUE KEY uq_word_vote_voter (word, vote, voter_hash),
    KEY idx_vote_created (vote, created_at),
    KEY idx_voter_created (voter_hash, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Words the solver never suggests or names. source: 'admin'
-- (/semantle_admin, never reversed by players) or 'crowd'.
CREATE TABLE semantle_invalid_words (
    id          INT          NOT NULL AUTO_INCREMENT,
    word        VARCHAR(50)  NOT NULL,
    added_date  DATETIME     DEFAULT CURRENT_TIMESTAMP,
    source      VARCHAR(16)  NOT NULL DEFAULT 'admin',
    PRIMARY KEY (id),
    UNIQUE KEY uq_word (word)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Words kept in whatever the reports say (Allow). Same shape and sources.
CREATE TABLE semantle_added_words (
    id          INT          NOT NULL AUTO_INCREMENT,
    word        VARCHAR(50)  NOT NULL,
    added_date  DATETIME     DEFAULT CURRENT_TIMESTAMP,
    source      VARCHAR(16)  NOT NULL DEFAULT 'admin',
    PRIMARY KEY (id),
    UNIQUE KEY uq_word (word)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Append-only history of every vote and every list change, for calibrating
-- the thresholds later. Same events as crowd_vote_log.sql's tables (vote,
-- repeat_vote, capped, retract, crowd_applied, crowd_reverted, admin_set,
-- admin_remove). Nothing on the live path reads it.
CREATE TABLE semantle_vote_log (
    id          INT           NOT NULL AUTO_INCREMENT,
    event       VARCHAR(16)   NOT NULL,
    word        VARCHAR(50)   NOT NULL,
    vote        VARCHAR(16)   NULL,      -- 'invalid' or 'missing'
    voter_hash  CHAR(32)      NULL,      -- NULL for admin and crowd events
    puzzle      VARCHAR(120)  NULL,      -- as in semantle_word_votes
    players     SMALLINT      NULL,      -- counted players for (word, vote) right after the event
    needed      TINYINT       NULL,      -- players that change needed at that moment
    popularity  DECIMAL(4,2)  NULL,      -- data.word_pop (Zipf) when it happened
    mode        VARCHAR(16)   NULL,      -- what the page showed the word as: 'guess' or 'hint'
    detail      VARCHAR(32)   NULL,      -- votes an admin or crowd change cleared, 'crossing_off'
    created_at  DATETIME      NOT NULL,  -- Pacific time, stamped in Python
    PRIMARY KEY (id),
    KEY idx_word (word),
    KEY idx_created (created_at),
    KEY idx_event_created (event, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads these):
--
-- DROP TABLE semantle_vote_log;
-- DROP TABLE semantle_added_words;
-- DROP TABLE semantle_invalid_words;
-- DROP TABLE semantle_word_votes;
