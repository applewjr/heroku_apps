CREATE OR REPLACE VIEW vw_prod_games_by_day AS

-- James's games, a row a day for the last 14 days, newest first; today is
-- partial. Each game's visits (page loads), then all five together: visits,
-- people (different visitors to any of them), uses (games started) and users
-- (people who started one), so a day's players can be read beside its
-- visits. A day with nothing logged has no row.
--
-- A use is a game started. For Umbra, Tilt Connect 4, Kintsugi and Thread it's
-- a '<page> (play)' row, logged by a page load's first move (routes/misc.py
-- GAME_PAGES, POST /game-play). For DogHorse it's a 'move' row in
-- doghorse_log, the first move of the day's game, so a reload after it
-- doesn't count again; players only (admin = 0: not test play, James's own
-- browser once it's opened test play, or a local or staging run). The four
-- other games logged nothing before 2026-12-06, not even visits.
--
-- Same rows and filters as vw_prod_games_today.

WITH rows_14d AS (
    SELECT
     REPLACE(page_name, ' (play)', '') AS page_name
    ,page_name LIKE '% (play)' AS is_use
    ,DATE(submit_time) AS day
    ,visitor_hash
    FROM app_visits
    WHERE submit_time >= DATE(pst_now()) - INTERVAL 13 DAY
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
    ,DATE(logged_at)
    ,visitor
    FROM doghorse_log
    WHERE logged_at >= DATE(pst_now()) - INTERVAL 13 DAY
        AND kind = 'move'
        AND mode = 'daily'
        AND admin = 0
    )
SELECT
 day AS date
,SUM(page_name = 'doghorse.html' AND NOT is_use) AS doghorse
,SUM(page_name = 'umbra.html' AND NOT is_use) AS umbra
,SUM(page_name = 'tilt_connect4.html' AND NOT is_use) AS tilt_connect4
,SUM(page_name = 'kintsugi.html' AND NOT is_use) AS kintsugi
,SUM(page_name = 'thread.html' AND NOT is_use) AS thread
,SUM(NOT is_use) AS visits
,COUNT(DISTINCT visitor_hash) AS people
,SUM(is_use) AS uses
,COUNT(DISTINCT CASE WHEN is_use THEN visitor_hash END) AS users
FROM rows_14d
GROUP BY day
ORDER BY day DESC
;
