CREATE OR REPLACE VIEW vw_prod_weekly_landings AS

-- Human landings per solver per week (Monday to Sunday): this week, which is
-- partial, and the 7 before it, newest first. One row per week and page:
-- landings, and total, the week's landings on every solver together. The
-- /etl_dash panel turns the pages into columns, as it does for
-- vw_prod_word_solver_page_visits. Same pages and filters as that view.

SELECT
     DATE_FORMAT(DATE(v.submit_time) - INTERVAL WEEKDAY(v.submit_time) DAY, '%Y-%m-%d') AS week_of
    ,p.page
    ,COUNT(*) AS landings
    ,SUM(COUNT(*)) OVER (PARTITION BY DATE_FORMAT(DATE(v.submit_time) - INTERVAL WEEKDAY(v.submit_time) DAY, '%Y-%m-%d')) AS total
-- A scan of app_visits: the solvers are most of its rows here, and walking
-- the (page_name, submit_time) index a page at a time took twice as long on
-- prod (2026-12-08).
FROM app_visits AS v IGNORE INDEX (idx_app_visits_page_name_submit_time)
INNER JOIN dash_pages AS p ON p.page_name = v.page_name AND p.kind = 'solver'
WHERE v.submit_time >= DATE(pst_now()) - INTERVAL WEEKDAY(pst_now()) DAY - INTERVAL 7 WEEK
    AND v.user_agent <> 'jj-healthcheck'
    AND v.referrer NOT LIKE '%127.0.0.1:5000%'
    AND v.referrer NOT LIKE '%apple-apps-staging%'
    AND NOT (LOWER(v.user_agent) REGEXP 'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|preview|monitor|lighthouse')
GROUP BY week_of, p.page
ORDER BY week_of DESC, landings DESC, p.page
;
