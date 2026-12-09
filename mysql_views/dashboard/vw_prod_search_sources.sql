CREATE OR REPLACE VIEW vw_prod_search_sources AS

-- Where each page's human landings come from: the last 7 days against the 7
-- before. google is any google.* referrer; other_search is Bing, DuckDuckGo,
-- Yahoo, Ecosia, Brave Search or Yandex; direct is no referrer at all
-- (bookmarks, typed URLs, apps, and browsers that hide it). The rest are
-- links from this site and other sites. google_change is the change in Google
-- landings, the number to watch after a page's title or description changes.
-- Same pages (dash_pages' solvers) and filters as
-- vw_prod_word_solver_page_visits.

WITH visits AS (
    SELECT
     p.page
    ,v.submit_time >= pst_now() - INTERVAL 7 DAY AS recent
    ,CASE
        WHEN v.referrer LIKE '%google.%' THEN 'google'
        WHEN v.referrer REGEXP 'bing\\.|duckduckgo|yahoo\\.|ecosia|search\\.brave|yandex' THEN 'other_search'
        WHEN v.referrer = 'No referrer' OR v.referrer = '' THEN 'direct'
        ELSE 'other'
        END AS source
    -- A scan of app_visits: the solvers are most of its rows here, and walking
    -- the (page_name, submit_time) index a page at a time took twice as long on
    -- prod (2026-12-08).
    FROM app_visits AS v IGNORE INDEX (idx_app_visits_page_name_submit_time)
    INNER JOIN dash_pages AS p ON p.page_name = v.page_name AND p.kind = 'solver'
    WHERE v.submit_time >= pst_now() - INTERVAL 14 DAY
        AND v.user_agent <> 'jj-healthcheck'
        AND v.referrer NOT LIKE '%127.0.0.1:5000%'
        AND v.referrer NOT LIKE '%apple-apps-staging%'
        AND NOT (LOWER(v.user_agent) REGEXP 'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|preview|monitor|lighthouse')
    )
SELECT
 page
,SUM(recent) AS landings_7d
,SUM(NOT recent) AS prior_7d
,SUM(recent AND source = 'google') - SUM(NOT recent AND source = 'google') AS google_change
,ROUND(100 * SUM(recent AND source = 'google') / NULLIF(SUM(recent), 0)) AS google_pct
,ROUND(100 * SUM(NOT recent AND source = 'google') / NULLIF(SUM(NOT recent), 0)) AS google_pct_prior
,ROUND(100 * SUM(recent AND source = 'other_search') / NULLIF(SUM(recent), 0)) AS other_search_pct
,ROUND(100 * SUM(recent AND source = 'direct') / NULLIF(SUM(recent), 0)) AS direct_pct
FROM visits
GROUP BY page
ORDER BY landings_7d DESC
;
