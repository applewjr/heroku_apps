CREATE OR REPLACE VIEW vw_prod_games_by_day AS

-- James's games, by day for the last 14 days, newest first; today is
-- partial. One row per day and game: game_visits, that game's visits (page
-- loads), then all the games together: visits, people (different visitors to
-- any of them), uses (games started) and users (people who started one), so
-- a day's players can be read beside its visits. The /etl_dash panel turns
-- the games into columns (pivot in datasets/etl_dash_queries.yaml), so a new
-- game is a new column with no change here. A day with nothing logged has no
-- row.
--
-- A use is a game started. For Umbra, Tilt Connect 4, Kintsugi and Thread it's
-- a '<page> (play)' row, logged by a page load's first move (routes/misc.py
-- GAME_PAGES, POST /game-play). For DogHorse it's a 'move' row in
-- doghorse_log, the first move of the day's game, so a reload after it
-- doesn't count again; players only (admin = 0: not test play, James's own
-- browser once it's opened test play, or a local or staging run). The four
-- other games logged nothing before 2026-12-06, not even visits.
--
-- Same games (dash_pages), rows and filters as vw_prod_games_today.

WITH logged AS (
              SELECT page_name AS logged_as, page FROM dash_pages WHERE kind = 'game'
    -- DogHorse's plays come from doghorse_log, below.
    UNION ALL SELECT CONCAT(page_name, ' (play)'), page FROM dash_pages WHERE kind = 'game' AND page_name <> 'doghorse.html'
    )
,rows_14d AS (
    SELECT
     l.page
    ,v.page_name LIKE '% (play)' AS is_use
    ,DATE(v.submit_time) AS day
    ,v.visitor_hash
    FROM app_visits AS v
    INNER JOIN logged AS l ON l.logged_as = v.page_name
    WHERE v.submit_time >= DATE(pst_now()) - INTERVAL 13 DAY
        AND v.user_agent <> 'jj-healthcheck'
        AND v.referrer NOT LIKE '%127.0.0.1:5000%'
        AND v.referrer NOT LIKE '%apple-apps-staging%'
        AND NOT (LOWER(v.user_agent) REGEXP 'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|preview|monitor|lighthouse')
    UNION ALL
    SELECT
     'doghorse'
    ,1
    ,DATE(logged_at)
    ,visitor
    FROM doghorse_log
    WHERE logged_at >= DATE(pst_now()) - INTERVAL 13 DAY
        AND kind = 'move'
        AND mode = 'daily'
        AND admin = 0
    )
,per_day AS (
    SELECT
     day
    ,SUM(NOT is_use) AS visits
    ,COUNT(DISTINCT visitor_hash) AS people
    ,SUM(is_use) AS uses
    ,COUNT(DISTINCT CASE WHEN is_use THEN visitor_hash END) AS users
    FROM rows_14d
    GROUP BY day
    )
SELECT
 r.day AS date
,r.page
,SUM(NOT r.is_use) AS game_visits
,d.visits
,d.people
,d.uses
,d.users
FROM rows_14d AS r
INNER JOIN per_day AS d ON d.day = r.day
GROUP BY r.day, r.page, d.visits, d.people, d.uses, d.users
ORDER BY date DESC, game_visits DESC, r.page
;
