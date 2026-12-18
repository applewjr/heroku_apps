-- Admin settings: small values James sets from the admin pages. For now one
-- row, name 'hub_layout': his outline of /jj_admin (admin_pages.py), the
-- groups, sub groups and order of its cards, saved from the page's "Edit
-- layout" box (routes/misc.py, jj_admin_layout).
--
-- Run this BEFORE deploying the code that uses it. One new table, nothing
-- existing is touched, so it is safe to run live. Prod and staging share
-- the JawsDB; both are fine.
--
-- Code deployed without it fails safe: /jj_admin shows the built-in layout
-- with a note, reads raise `admin_layout_read_failed`, and Save shows an
-- error (`admin_layout_save_failed`) and keeps what was typed.

SET SESSION lock_wait_timeout = 5;

CREATE TABLE admin_settings (
    name        VARCHAR(40)   NOT NULL,   -- which setting: 'hub_layout'
    value       TEXT          NOT NULL,   -- the setting; for hub_layout the outline as typed ('' = the built-in layout)
    updated_at  DATETIME      NOT NULL,   -- Pacific time, stamped in Python
    PRIMARY KEY (name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;


-- ---------------------------------------------------------------------------
-- Rollback (deploy the previous code first; it never reads this):
--
-- DROP TABLE admin_settings;
