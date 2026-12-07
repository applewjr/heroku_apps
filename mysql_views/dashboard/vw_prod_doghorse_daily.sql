CREATE OR REPLACE VIEW vw_prod_doghorse_daily AS

-- DogHorse, a row a day (the players' own dates), newest first, from
-- doghorse_log (mysql_tables/doghorse_log.sql): how many games loaded the
-- puzzle, made a move, locked in each round and pressed Share; each round's
-- average score and the average total of the games that finished (all five
-- rounds logged, so a game missing an earlier round's row isn't one); and how
-- many games came from a browser that had played an earlier day, or
-- yesterday too (played_before), which is how returning players are counted
-- while the log's ids last a day.
--
-- A game is one browser's game on one day (the page's `play` id), so a reload
-- counts once; a row without one counts by its visitor id. Players only:
-- admin rows (James's test play and browser, local and staging runs) are left
-- out. Run doghorse_log.sql first.
--
-- Rounds score 0-20 and a day 0-100 since scoring version 3 (five rounds).
-- Days played before it were three rounds of 0-100: their round 1-3 averages
-- are out of 100, and none of their games count as finished here.

WITH games AS (
    SELECT
     play_day
    ,COALESCE(play, visitor) AS game
    ,MAX(kind = 'load') AS loaded
    ,MAX(kind = 'move') AS moved
    ,MAX(kind = 'round' AND round_no = 1) AS round_1
    ,MAX(kind = 'round' AND round_no = 2) AS round_2
    ,MAX(kind = 'round' AND round_no = 3) AS round_3
    ,MAX(kind = 'round' AND round_no = 4) AS round_4
    ,MAX(kind = 'round' AND round_no = 5) AS round_5
    ,MAX(kind = 'share') AS shared
    ,MAX(CASE WHEN kind = 'round' AND round_no = 1 THEN score END) AS score_1
    ,MAX(CASE WHEN kind = 'round' AND round_no = 2 THEN score END) AS score_2
    ,MAX(CASE WHEN kind = 'round' AND round_no = 3 THEN score END) AS score_3
    ,MAX(CASE WHEN kind = 'round' AND round_no = 4 THEN score END) AS score_4
    ,MAX(CASE WHEN kind = 'round' AND round_no = 5 THEN score END) AS score_5
    ,MAX(played_before) AS played_before
    FROM doghorse_log
    WHERE mode = 'daily'
        AND admin = 0
        AND COALESCE(play, visitor) IS NOT NULL
    GROUP BY play_day, COALESCE(play, visitor)
)

SELECT
 play_day
,SUM(loaded) AS loaded
,SUM(moved) AS moved
,SUM(round_1) AS round_1
,SUM(round_2) AS round_2
,SUM(round_1 AND round_2 AND round_3 AND round_4 AND round_5) AS finished
,SUM(shared) AS shared
,ROUND(AVG(score_1), 1) AS avg_round_1
,ROUND(AVG(score_2), 1) AS avg_round_2
,ROUND(AVG(score_3), 1) AS avg_round_3
,ROUND(AVG(score_4), 1) AS avg_round_4
,ROUND(AVG(score_5), 1) AS avg_round_5
,ROUND(AVG(CASE WHEN round_1 AND round_2 AND round_3 AND round_4 AND round_5
                THEN score_1 + score_2 + score_3 + score_4 + score_5 END), 1) AS avg_total
,COALESCE(SUM(played_before >= 1), 0) AS played_before
,COALESCE(SUM(played_before = 2), 0) AS played_yesterday
FROM games
GROUP BY play_day
ORDER BY play_day DESC;
