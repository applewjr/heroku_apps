-- Blossom crowd word corrections: one-tap "Invalid" flags and the
-- "Blossom accepted a word that isn't listed?" box (routes/blossom.py,
-- "crowd corrections" section).
--
-- These are the tables as they stand on prod. The word lists came first
-- (/blossom_admin's own edits); the votes table and the word lists' `source`
-- came with the crowd corrections. All three are on prod: this file is for a
-- new database.
--
-- Run this BEFORE deploying the code that uses it. New tables, nothing
-- existing is touched, so it is safe to run live.

SET SESSION lock_wait_timeout = 5;

-- One row per (word, kind of vote, player). A "player" is an HMAC of the
-- visitor's IP (routes/blossom.py voter_hash), never the IP itself.
CREATE TABLE blossom_word_votes (
    id          INT          NOT NULL AUTO_INCREMENT,
    word        VARCHAR(50)  NOT NULL,
    vote        VARCHAR(16)  NOT NULL,   -- 'invalid' or 'missing'
    voter_hash  CHAR(32)     NOT NULL,
    puzzle      VARCHAR(8)   NULL,       -- center:sorted petals, e.g. 'f:egilnu'
    created_at  DATETIME     NOT NULL,   -- Pacific time, stamped in Python
    PRIMARY KEY (id),
    UNIQUE KEY uq_word_vote_voter (word, vote, voter_hash),
    KEY idx_vote_created (vote, created_at),
    KEY idx_voter_created (voter_hash, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Words taken out of Blossom's list. `source` says who decided: 'admin'
-- (/blossom_admin; every row from before the crowd) or 'crowd'. Admin rows
-- are never reversed by the crowd.
CREATE TABLE blossom_invalid_words (
    id          INT          NOT NULL AUTO_INCREMENT,
    word        VARCHAR(50)  NOT NULL,
    added_date  DATETIME     DEFAULT CURRENT_TIMESTAMP,
    source      VARCHAR(16)  NOT NULL DEFAULT 'admin',
    PRIMARY KEY (id),
    UNIQUE KEY word (word),
    KEY idx_word (word)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Words put into Blossom's list. Same shape and sources.
CREATE TABLE blossom_added_words (
    id          INT          NOT NULL AUTO_INCREMENT,
    word        VARCHAR(50)  NOT NULL,
    added_date  DATETIME     DEFAULT CURRENT_TIMESTAMP,
    source      VARCHAR(16)  NOT NULL DEFAULT 'admin',
    PRIMARY KEY (id),
    UNIQUE KEY word (word),
    KEY idx_word (word)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads these):
--
-- DROP TABLE blossom_word_votes;
--
-- Never the word lists: they hold every word change made since the start.
