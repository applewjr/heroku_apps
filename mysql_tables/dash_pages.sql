-- dash_pages: the pages the /etl_dash views count, one row each. A new
-- solver or game is one row here: add it below, rerun this file on prod, and
-- every dashboard view picks it up, with no view to edit.
-- tests/test_etl_dash.py fails until each solver and game the app logs has
-- its row in this file.
--
--   page_name    as app_visits logs the page ('smush.html'). Its solve rows
--                are '<page_name> (solve)' (extensions.log_solve), a game's
--                plays '<page_name> (play)' (routes/misc.py GAME_PAGES).
--   page         the short name the dashboard shows.
--   url_segment  the first part of the page's URL path, which is how a
--                referrer names it (vw_prod_internal_flow).
--   kind         solver or game.
--
-- Safe to rerun whole: the table is created only if missing, and each row is
-- added or brought up to date.

CREATE TABLE IF NOT EXISTS dash_pages (
     page_name   VARCHAR(100) NOT NULL
    ,page        VARCHAR(40)  NOT NULL
    ,url_segment VARCHAR(40)  NOT NULL
    ,kind        ENUM('solver', 'game') NOT NULL
    ,PRIMARY KEY (page_name)
    ,UNIQUE KEY uq_dash_pages_page (page)
    ,UNIQUE KEY uq_dash_pages_url_segment (url_segment)
-- app_visits' collation, so a join on page_name can use its index.
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO dash_pages (page_name, page, url_segment, kind) VALUES
 ('smush.html',             'smush',         'smush',            'solver')
,('blossom.html',           'blossom',       'blossom',          'solver')
,('chainle.html',           'chainle',       'chainle',          'solver')
,('ribbit.html',            'ribbit',        'ribbit',           'solver')
,('wordle_revamp.html',     'wordle',        'wordle',           'solver')
,('guess_the_phrase.html',  'gtp',           'guess_the_phrase', 'solver')
,('wordiply.html',          'wordiply',      'wordiply',         'solver')
,('antiwordle_revamp.html', 'antiwordle',    'antiwordle',       'solver')
,('quordle.html',           'quordle',       'quordle',          'solver')
,('circuits.html',          'circuits',      'circuits',         'solver')
,('typeshift.html',         'typeshift',     'typeshift',        'solver')
,('four_by_three.html',     'four_by_three', '4x3',              'solver')
,('four_by_six.html',       'four_by_six',   '4x6',              'solver')
,('firsts.html',            'firsts',        'firsts',           'solver')
,('cube_clear.html',        'cube_clear',    'cube_clear',       'solver')
,('semantle.html',          'semantle',      'semantle',         'solver')
,('connections.html',       'connections',   'connections',      'solver')
,('strands.html',           'strands',       'strands',          'solver')
,('waffle.html',            'waffle',        'waffle',           'solver')
,('doghorse.html',          'doghorse',      'doghorse',         'game')
,('umbra.html',             'umbra',         'umbra',            'game')
,('tilt_connect4.html',     'tilt_connect4', 'tiltconnect4',     'game')
,('kintsugi.html',          'kintsugi',      'kintsugi',         'game')
,('thread.html',            'thread',        'thread',           'game')
AS new
ON DUPLICATE KEY UPDATE page = new.page, url_segment = new.url_segment, kind = new.kind;
