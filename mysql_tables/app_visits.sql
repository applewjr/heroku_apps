-- Page visits: one row per public page view, and the '(solve)' and '(play)'
-- rows solvers and games log for a use (extensions.py APP_VISITS_SQL, written
-- behind the request by the log drain). vw_prod_traffic_today and the other
-- traffic views read it.
--
-- This is the table as it stands on prod: it was made by hand long before
-- this folder, and visitor_hash came later (2026-10-31). This file is for a
-- new database.
--
-- No IP addresses. visitor_hash is helpers.visitor_hash, which changes at
-- midnight Pacific time: one person on one day.
--
-- Run this BEFORE deploying the code that writes it. Without the table every
-- write-behind batch that holds a visit fails (log_drain_failed), though no
-- page notices.

SET SESSION lock_wait_timeout = 5;

CREATE TABLE app_visits (
    id            INT           NOT NULL AUTO_INCREMENT,
    submit_time   TIMESTAMP     NULL DEFAULT CURRENT_TIMESTAMP,   -- Pacific time, stamped in Python (pst_now_str)
    page_name     VARCHAR(255)  NULL,
    referrer      VARCHAR(255)  NULL,
    user_agent    VARCHAR(255)  NULL,
    visitor_hash  CHAR(16)      NULL,   -- helpers.visitor_hash; NULL on rows from before 2026-10-31
    PRIMARY KEY (id),
    KEY idx_app_visits_submit_time (submit_time),
    KEY idx_app_visits_page_name_submit_time (page_name, submit_time)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback: none. Every page logs here; never drop it.
