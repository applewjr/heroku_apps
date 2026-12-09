CREATE OR REPLACE VIEW vw_scratch_example AS

-- A scratch view, ready to copy. /etl_dash's Scratch sheet shows every view
-- named vw_scratch_<name>, one panel each, titled by the name, up to 200
-- rows. Copy this, rename it, put your SELECT in place of the one below and
-- run it in Workbench: it shows at once, with no YAML entry and no deploy.
-- DROP VIEW takes it off the sheet.

SELECT 1 AS ready
;
