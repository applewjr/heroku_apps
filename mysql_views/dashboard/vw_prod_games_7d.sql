CREATE OR REPLACE VIEW vw_prod_games_7d AS

-- Each of James's games over the last 7 complete days (today left out): an
-- average day's visits, people, uses and users, to one decimal, and
-- use_rate_pct, as in vw_prod_games_today. use_rate_prior_pct is the rate
-- over the 7 days before, and use_rate_change the difference in points.
-- The "all games" row counts each person once a day, however many games they
-- opened.
--
-- days is how many of the 7 the averages are over: all 7 once a game has
-- logged for a week, and fewer while it's new, counted from since, the day
-- of its first row on the live site (local and staging runs left out), so a
-- game that started logging midweek isn't averaged over days it couldn't
-- log, and a quiet start to the week doesn't shorten an older game's days.
-- That first day is partial (it shipped that day), so it reads a little low.
--
-- A use is a game started. For Umbra, Tilt Connect 4, Kintsugi and Thread it's
-- a '<page> (play)' row, logged by a page load's first move (routes/misc.py
-- GAME_PAGES, POST /game-play). For DogHorse it's a 'move' row in
-- doghorse_log, the first move of the day's game, so a reload after it
-- doesn't count again; players only (admin = 0: not test play, James's own
-- browser once it's opened test play, or a local or staging run). The four
-- other games logged nothing before 2026-12-06, not even visits.
--
-- The visitor id lasts a day (helpers.visitor_hash), so the distinct ids
-- over several days are each day's people added up: divided by days, people
-- per day. Same rows and filters as vw_prod_games_today.

WITH games AS (
    SELECT
     n.page_name
    -- Walks the (page_name, submit_time) index from the oldest row.
    ,(SELECT DATE(v.submit_time)
        FROM app_visits AS v
       WHERE v.page_name = n.page_name
         AND v.referrer NOT LIKE '%127.0.0.1:5000%'
         AND v.referrer NOT LIKE '%apple-apps-staging%'
       ORDER BY v.submit_time
       LIMIT 1) AS since
    FROM (
                  SELECT 'doghorse.html' AS page_name
        UNION ALL SELECT 'umbra.html'
        UNION ALL SELECT 'tilt_connect4.html'
        UNION ALL SELECT 'kintsugi.html'
        UNION ALL SELECT 'thread.html'
        ) AS n
    )
,rows_14d AS (
    SELECT
     REPLACE(page_name, ' (play)', '') AS page_name
    ,page_name LIKE '% (play)' AS is_use
    ,submit_time >= DATE(pst_now()) - INTERVAL 7 DAY AS recent
    ,visitor_hash
    FROM app_visits
    WHERE submit_time >= DATE(pst_now()) - INTERVAL 14 DAY
        AND submit_time < DATE(pst_now())
        AND page_name IN ('doghorse.html', 'umbra.html', 'tilt_connect4.html', 'kintsugi.html', 'thread.html',
                          'umbra.html (play)', 'tilt_connect4.html (play)', 'kintsugi.html (play)', 'thread.html (play)')
        AND user_agent <> 'jj-healthcheck'
        AND referrer NOT LIKE '%127.0.0.1:5000%'
        AND referrer NOT LIKE '%apple-apps-staging%'
        AND NOT (LOWER(user_agent) REGEXP 'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|preview|monitor|lighthouse')
    UNION ALL
    SELECT
     'doghorse.html'
    ,1
    ,logged_at >= DATE(pst_now()) - INTERVAL 7 DAY
    ,visitor
    FROM doghorse_log
    WHERE logged_at >= DATE(pst_now()) - INTERVAL 14 DAY
        AND logged_at < DATE(pst_now())
        AND kind = 'move'
        AND mode = 'daily'
        AND admin = 0
    )
,counts AS (
    SELECT
     g.page_name
    ,GROUPING(g.page_name) AS is_total
    ,LEAST(7, DATEDIFF(DATE(pst_now()), MIN(g.since))) AS days
    ,COALESCE(SUM(r.recent AND NOT r.is_use), 0) AS visits
    ,COUNT(DISTINCT CASE WHEN r.recent THEN r.visitor_hash END) AS people
    ,COALESCE(SUM(r.recent AND r.is_use), 0) AS uses
    ,COUNT(DISTINCT CASE WHEN r.recent AND r.is_use THEN r.visitor_hash END) AS users
    ,COUNT(DISTINCT CASE WHEN NOT r.recent THEN r.visitor_hash END) AS people_prior
    ,COUNT(DISTINCT CASE WHEN NOT r.recent AND r.is_use THEN r.visitor_hash END) AS users_prior
    FROM games AS g
    LEFT JOIN rows_14d AS r ON r.page_name = g.page_name
    GROUP BY g.page_name WITH ROLLUP
    )
SELECT
 CASE WHEN is_total = 1 THEN 'all games' ELSE REPLACE(page_name, '.html', '') END AS game
,days
,ROUND(visits / NULLIF(days, 0), 1) AS visits
,ROUND(people / NULLIF(days, 0), 1) AS people
,ROUND(uses / NULLIF(days, 0), 1) AS uses
,ROUND(users / NULLIF(days, 0), 1) AS users
,ROUND(100 * users / NULLIF(people, 0)) AS use_rate_pct
,ROUND(100 * users_prior / NULLIF(people_prior, 0)) AS use_rate_prior_pct
,ROUND(100 * users / NULLIF(people, 0))
    - ROUND(100 * users_prior / NULLIF(people_prior, 0)) AS use_rate_change
FROM counts
-- counts.: the totals, not the output columns of the same name.
ORDER BY counts.is_total, counts.visits / NULLIF(counts.days, 0) DESC, game
;
