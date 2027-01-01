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
--   family       the group of games the page's game belongs to, as the
--                solver pages' "More daily puzzle solvers" strip groups
--                them (templates/_related_solvers.html, by publisher: 'NYT',
--                'Hank Green'...); NULL for none. vw_prod_internal_flow
--                shows it as same_group when both pages share it.
--
-- Safe to rerun whole: the table is created only if missing, and each row is
-- added or brought up to date. A table made before family was added
-- (2026-12-20) needs the column once, before the rerun:
--   ALTER TABLE dash_pages ADD COLUMN family VARCHAR(40) NULL AFTER kind;

CREATE TABLE IF NOT EXISTS dash_pages (
     page_name   VARCHAR(100) NOT NULL
    ,page        VARCHAR(40)  NOT NULL
    ,url_segment VARCHAR(40)  NOT NULL
    ,kind        ENUM('solver', 'game') NOT NULL
    ,family      VARCHAR(40)  NULL
    ,PRIMARY KEY (page_name)
    ,UNIQUE KEY uq_dash_pages_page (page)
    ,UNIQUE KEY uq_dash_pages_url_segment (url_segment)
-- app_visits' collation, so a join on page_name can use its index.
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO dash_pages (page_name, page, url_segment, kind, family) VALUES
 ('smush.html',             'smush',         'smush',            'solver',   'Hank Green')
,('blossom.html',           'blossom',       'blossom',          'solver',   'Merriam-Webster')
,('chainle.html',           'chainle',       'chainle',          'solver',   NULL)
,('ribbit.html',            'ribbit',        'ribbit',           'solver',   'Puzzmo')
,('wordle_revamp.html',     'wordle',        'wordle',           'solver',   'NYT')
,('guess_the_phrase.html',  'gtp',           'guess_the_phrase', 'solver',   NULL)
,('wordiply.html',          'wordiply',      'wordiply',         'solver',   NULL)
,('antiwordle_revamp.html', 'antiwordle',    'antiwordle',       'solver',   NULL)
,('quordle.html',           'quordle',       'quordle',          'solver',   'Merriam-Webster')
,('circuits.html',          'circuits',      'circuits',         'solver',   'Puzzmo')
,('typeshift.html',         'typeshift',     'typeshift',        'solver',   'Puzzmo')
,('four_by_three.html',     'four_by_three', '4x3',              'solver',   'Hank Green')
,('four_by_six.html',       'four_by_six',   '4x6',              'solver',   'Hank Green')
,('firsts.html',            'firsts',        'firsts',           'solver',   NULL)
,('cube_clear.html',        'cube_clear',    'cube_clear',       'solver',   'Puzzmo')
,('spelltower.html',        'spelltower',    'spelltower',       'solver',   'Puzzmo')
,('bongo.html',             'bongo',         'bongo',            'solver',   'Puzzmo')
,('semantle.html',          'semantle',      'semantle',         'solver',   NULL)
,('connections.html',       'connections',   'connections',      'solver',   'NYT')
,('strands.html',           'strands',       'strands',          'solver',   'NYT')
,('waffle.html',            'waffle',        'waffle',           'solver',   NULL)
,('contexto.html',          'contexto',      'contexto',         'solver',   NULL)
,('weaver.html',            'weaver',        'weaver',           'solver',   NULL)
,('doghorse.html',          'doghorse',      'doghorse',         'game',     NULL)
,('umbra.html',             'umbra',         'umbra',            'game',     NULL)
,('tilt_connect4.html',     'tilt_connect4', 'tiltconnect4',     'game',     NULL)
,('kintsugi.html',          'kintsugi',      'kintsugi',         'game',     NULL)
,('thread.html',            'thread',        'thread',           'game',     NULL)
AS new
ON DUPLICATE KEY UPDATE page = new.page, url_segment = new.url_segment, kind = new.kind, family = new.family;
