CREATE OR REPLACE VIEW vw_prod_games_today AS

-- James's own games today, as vw_prod_traffic_today shows the solvers: people
-- (different visitors), uses (games started), users (people who started one)
-- and use_rate_pct (users as a share of people). Then visits (page loads)
-- against the usual by this time of day (the last 7 days' average up to the
-- same clock time), vs_usual_pct the difference, the usual full day, and
-- minutes since the latest visit. Every game has a row, at 0 until it has
-- logged something. The "all games" row at the bottom counts each person
-- once, however many games they opened.
--
-- A use is a game started. For Umbra, Tilt Connect 4, Kintsugi and Thread it's
-- a '<page> (play)' row, logged by a page load's first move (routes/misc.py
-- GAME_PAGES, POST /game-play). For DogHorse it's a 'move' row in
-- doghorse_log, the first move of the day's game, so a reload after it
-- doesn't count again; players only (admin = 0: not test play, James's own
-- browser once it's opened test play, or a local or staging run). The four
-- other games logged nothing before 2026-12-06, not even visits.
--
-- people and users count the visitor id that only lasts the day
-- (helpers.visitor_hash); doghorse_log.visitor is the same id, so a DogHorse
-- player is one person and one user. Human traffic only, with
-- vw_prod_traffic_today's filters (doghorse_log never holds a bot's row).
--
-- The games are dash_pages' kind = 'game' rows (mysql_tables/dash_pages.sql),
-- which also give each its short name. logged lists each game's page_name
-- values, its page and its play rows, so the join matches
-- app_visits.page_name exactly and can use its index.

WITH games AS (
    SELECT page_name, page FROM dash_pages WHERE kind = 'game'
    )
,logged AS (
              SELECT page_name AS logged_as, page_name FROM games
    -- DogHorse's plays come from doghorse_log, below.
    UNION ALL SELECT CONCAT(page_name, ' (play)'), page_name FROM games WHERE page_name <> 'doghorse.html'
    )
,rows_7d AS (
    SELECT
     l.page_name
    ,v.page_name LIKE '% (play)' AS is_use
    ,v.submit_time >= DATE(pst_now()) AS is_today
    ,v.visitor_hash
    ,v.submit_time
    FROM app_visits AS v
    INNER JOIN logged AS l ON l.logged_as = v.page_name
    WHERE v.submit_time >= DATE(pst_now()) - INTERVAL 7 DAY
        AND v.user_agent <> 'jj-healthcheck'
        AND v.referrer NOT LIKE '%127.0.0.1:5000%'
        AND v.referrer NOT LIKE '%apple-apps-staging%'
        AND NOT (LOWER(v.user_agent) REGEXP 'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|preview|monitor|lighthouse')
    UNION ALL
    SELECT
     'doghorse.html'
    ,1
    ,logged_at >= DATE(pst_now())
    ,visitor
    ,logged_at
    FROM doghorse_log
    WHERE logged_at >= DATE(pst_now()) - INTERVAL 7 DAY
        AND kind = 'move'
        AND mode = 'daily'
        AND admin = 0
    )
,counts AS (
    SELECT
     g.page
    ,GROUPING(g.page) AS is_total
    ,COALESCE(SUM(r.is_today AND NOT r.is_use), 0) AS visits
    ,COUNT(DISTINCT CASE WHEN r.is_today THEN r.visitor_hash END) AS people
    ,COALESCE(SUM(r.is_today AND r.is_use), 0) AS uses
    ,COUNT(DISTINCT CASE WHEN r.is_today AND r.is_use THEN r.visitor_hash END) AS users
    ,COALESCE(SUM(NOT r.is_today AND NOT r.is_use AND TIME(r.submit_time) <= TIME(pst_now())), 0) / 7 AS usual_by_now
    ,COALESCE(SUM(NOT r.is_today AND NOT r.is_use), 0) / 7 AS per_day_7d
    ,MAX(CASE WHEN NOT r.is_use THEN r.submit_time END) AS last_visit
    FROM games AS g
    LEFT JOIN rows_7d AS r ON r.page_name = g.page_name
    GROUP BY g.page WITH ROLLUP
    )
SELECT
 CASE WHEN is_total = 1 THEN 'all games' ELSE counts.page END AS game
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
-- counts.: the unrounded averages, not the output columns of the same name.
ORDER BY counts.is_total, counts.per_day_7d DESC, counts.visits DESC, game
;
