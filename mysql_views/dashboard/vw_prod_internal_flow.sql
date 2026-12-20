CREATE OR REPLACE VIEW vw_prod_internal_flow AS

-- Visits that came from one solver's page to another's: the last 7 days
-- against the 7 before, one row per from -> to pair. from_page is the solver
-- the referrer names, by the first path segment of its URL (dash_pages'
-- url_segment: /4x3 is four_by_three); to_page is the solver landed on. Both
-- use dash_pages' short names, as vw_prod_search_sources does. A page's own
-- reloads and result pages (from_page = to_page) are left out, and so is
-- every other page of the site: the front page (home, left out since
-- 2026-12-08), the admin pages and the rest.
--
-- same_group names the group of games both pages belong to (dash_pages'
-- family: 'NYT', 'Hank Green'...), the sister games each solver page lists
-- first; blank when they don't share one.
--
-- It scores the "More daily puzzle solvers" cards at the bottom of every
-- solver page (templates/_related_solvers.html). A move made from the cards
-- or the menu looks the same here, so read it against the weeks before the
-- cards. Same pages and filters as vw_prod_word_solver_page_visits.
--
-- The referrer has to start with this site's own address: a search engine's
-- redirect URL can carry it further along (google.com/url?...).

WITH visits AS (
    SELECT
     t.page AS to_page
    ,t.family AS to_family
    ,SUBSTRING_INDEX(SUBSTRING_INDEX(SUBSTRING_INDEX(SUBSTRING_INDEX(v.referrer, '/', 4), '/', -1), '?', 1), '#', 1) AS segment
    ,v.submit_time >= pst_now() - INTERVAL 7 DAY AS recent
    -- A scan of app_visits: the solvers are most of its rows here, and walking
    -- the (page_name, submit_time) index a page at a time took twice as long on
    -- prod (2026-12-08).
    FROM app_visits AS v IGNORE INDEX (idx_app_visits_page_name_submit_time)
    INNER JOIN dash_pages AS t ON t.page_name = v.page_name AND t.kind = 'solver'
    WHERE v.submit_time >= pst_now() - INTERVAL 14 DAY
        AND v.referrer REGEXP '^https://(www\\.)?jamesapplewhite\\.com([/?#]|$)'
        AND v.user_agent <> 'jj-healthcheck'
        AND v.referrer NOT LIKE '%127.0.0.1:5000%'
        AND v.referrer NOT LIKE '%apple-apps-staging%'
        AND NOT (LOWER(v.user_agent) REGEXP 'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|preview|monitor|lighthouse')
    )
SELECT
 f.page AS from_page
,visits.to_page
,CASE WHEN f.family = visits.to_family THEN f.family END AS same_group
,SUM(visits.recent) AS moves_7d
,SUM(NOT visits.recent) AS prior_7d
,SUM(visits.recent) - SUM(NOT visits.recent) AS moves_change
FROM visits
INNER JOIN dash_pages AS f ON f.url_segment = visits.segment AND f.kind = 'solver'
WHERE f.page <> visits.to_page
GROUP BY f.page, visits.to_page, f.family, visits.to_family
ORDER BY moves_7d DESC, prior_7d DESC
;
