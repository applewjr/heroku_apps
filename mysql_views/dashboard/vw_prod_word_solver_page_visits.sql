CREATE OR REPLACE VIEW vw_prod_word_solver_page_visits AS

-- Human landings per solver per day, last 14 days, newest first; today is
-- partial. One row per day and page: landings, and total, the day's landings
-- on every solver together. The /etl_dash panel turns the pages into columns
-- (pivot in datasets/etl_dash_queries.yaml), so a new solver is a new column
-- with no change here: it only needs its dash_pages row
-- (mysql_tables/dash_pages.sql). A page with no landings that day has no row,
-- and shows 0 on the dashboard.
--
-- blossom_bee.html, wordle.html, wordle_example.html, antiwordle.html and
-- quordle_mobile.html are deliberately absent - nothing has logged them since
-- the revamp. Their historical rows are still in app_visits.
--
-- vw_prod_weekly_landings, vw_prod_search_sources and vw_prod_internal_flow
-- use the same pages and the same filters, so their numbers agree, as does
-- vw_prod_traffic_today's visits column. A solver's '<page> (solve)' rows
-- (extensions.log_solve) are uses, not landings: only vw_prod_traffic_today
-- and vw_prod_solver_use_7d count them.

SELECT
     DATE(v.submit_time) AS date
    ,p.page
    ,COUNT(*) AS landings
    ,SUM(COUNT(*)) OVER (PARTITION BY DATE(v.submit_time)) AS total
-- A scan of app_visits: the solvers are most of its rows here, and walking
-- the (page_name, submit_time) index a page at a time took twice as long on
-- prod (2026-12-08).
FROM app_visits AS v IGNORE INDEX (idx_app_visits_page_name_submit_time)
INNER JOIN dash_pages AS p ON p.page_name = v.page_name AND p.kind = 'solver'
WHERE v.submit_time >= DATE(pst_now()) - INTERVAL 13 DAY
    AND v.referrer NOT LIKE '%127.0.0.1:5000%'
    AND v.referrer NOT LIKE '%apple-apps-staging%'
    -- run_checks fetches /blossom, /smush, /wordle, /guess_the_phrase,
    -- /chainle, /circuits, /typeshift, /4x3 and /4x6 every hour, and those GETs
    -- write app_visits rows like any other. Counting them would add 24 a day to
    -- nine of these pages and quietly overstate real usage.
    AND v.user_agent <> 'jj-healthcheck'
    -- Crawlers, link previews and scripts aren't people either.
    AND NOT (LOWER(v.user_agent) REGEXP 'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|preview|monitor|lighthouse')
GROUP BY DATE(v.submit_time), p.page
ORDER BY date DESC, landings DESC, p.page
;
