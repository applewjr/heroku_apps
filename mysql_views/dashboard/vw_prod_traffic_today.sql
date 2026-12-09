CREATE OR REPLACE VIEW vw_prod_traffic_today AS

-- Each solver today: visits (page loads), people (different visitors), uses
-- (page loads that ran the solver), users (different visitors who ran it) and
-- use_rate_pct, users as a share of people. Then visits against their usual
-- by this time of day (the average of the last 7 days up to the same clock
-- time), the difference in percent, the usual full day, and minutes since the
-- latest visit. A page with nothing logged in the last 7 days drops out. The
-- "all games" row at the bottom counts each person once, however many
-- solvers they used.
--
-- people and users count visitor_hash, an id that only lasts the day
-- (helpers.visitor_hash): a refresh, or a phone reloading a background tab,
-- is the same person. People on one network with identical phones share an
-- id, and a phone that changes networks mid-visit gets a second one. A use is
-- a '<page> (solve)' row, logged by the first solve request of a page load
-- (extensions.log_solve). people counts the ids on both kinds of row, so
-- someone solving today in a tab opened yesterday is a person as well as a
-- user, and use_rate_pct can't pass 100. Rows from before the column existed
-- have no id, so the day it shipped reads low on people.
--
-- Read use_rate_pct against the page's own week (vw_prod_solver_use_7d), not
-- against other pages: wordle, antiwordle and quordle show opening picks, and
-- blossom and smush today's board and its hints, before any solve, so some
-- visitors get what they came for without one.
--
-- Human traffic only, as in vw_prod_word_solver_page_visits: not the hourly
-- health probe, not a local or staging run, and not a bot user agent.
--
-- The solvers are dash_pages' kind = 'solver' rows (mysql_tables/
-- dash_pages.sql), which also give each its short name. logged lists each
-- solver's two page_name values, its page and its solve rows.

WITH logged AS (
              SELECT page_name AS logged_as, page FROM dash_pages WHERE kind = 'solver'
    UNION ALL SELECT CONCAT(page_name, ' (solve)'), page FROM dash_pages WHERE kind = 'solver'
    )
,rows_7d AS (
    SELECT
     l.page
    ,v.page_name LIKE '% (solve)' AS is_use
    ,v.submit_time >= DATE(pst_now()) AS is_today
    ,v.visitor_hash
    ,v.submit_time
    -- A scan of app_visits: the solvers are most of its rows here, and walking
    -- the (page_name, submit_time) index a page at a time took twice as long on
    -- prod (2026-12-08).
    FROM app_visits AS v IGNORE INDEX (idx_app_visits_page_name_submit_time)
    INNER JOIN logged AS l ON l.logged_as = v.page_name
    WHERE v.submit_time >= DATE(pst_now()) - INTERVAL 7 DAY
        AND v.user_agent <> 'jj-healthcheck'
        AND v.referrer NOT LIKE '%127.0.0.1:5000%'
        AND v.referrer NOT LIKE '%apple-apps-staging%'
        AND NOT (LOWER(v.user_agent) REGEXP 'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|preview|monitor|lighthouse')
    )
,counts AS (
    SELECT
     page
    ,GROUPING(page) AS is_total
    ,SUM(is_today AND NOT is_use) AS visits
    ,COUNT(DISTINCT CASE WHEN is_today THEN visitor_hash END) AS people
    ,SUM(is_today AND is_use) AS uses
    ,COUNT(DISTINCT CASE WHEN is_today AND is_use THEN visitor_hash END) AS users
    ,SUM(NOT is_today AND NOT is_use AND TIME(submit_time) <= TIME(pst_now())) / 7 AS usual_by_now
    ,SUM(NOT is_today AND NOT is_use) / 7 AS per_day_7d
    ,MAX(CASE WHEN NOT is_use THEN submit_time END) AS last_visit
    FROM rows_7d
    GROUP BY page WITH ROLLUP
    )
SELECT
 CASE WHEN is_total = 1 THEN 'all games' ELSE counts.page END AS page
,people
,uses
,users
,ROUND(100 * users / NULLIF(people, 0)) AS use_rate_pct
,visits
,ROUND(usual_by_now) AS usual_by_now
,ROUND(100 * (visits / NULLIF(usual_by_now, 0) - 1)) AS vs_usual_pct
,ROUND(per_day_7d) AS per_day_7d
,TIMESTAMPDIFF(MINUTE, last_visit, pst_now()) AS min_since_last
FROM counts
-- counts.: the unrounded average, not the output column of the same name.
ORDER BY counts.is_total, counts.per_day_7d DESC, counts.visits DESC
;
