"""SpellTower: the /spelltower page and its solves, today's boards, word
reports, and /spelltower_admin.

The solver (functions/spelltower.py) works on the word list already in memory
(data.words) with SpellTower's own crowd corrections, ranked by
data.word_pop. Nothing is fetched at runtime: the solver never contacts
Puzzmo or Yahoo.

Two real boards a day. Puzzmo has a daily SpellTower (the newspapers that
carry the game show Puzzmo's board), and Yahoo Games, powered by Puzzmo, has
its own (checked 2026-12-31). So James approves one board a day for each
(SITE_NAMES), and players pick theirs, as on /ribbit.

Today's boards. A board is 117 tiles to type, so the first players each day
do it for the players after them, as on /cube_clear (whose rules these copy).
A full board is logged once a player solves it; once enough players (one per
network) have entered the same board that day, later players are offered it.
Nothing is guessed: every board served was typed by players, or by James, who
approves boards on /spelltower_admin or enters his own on
/spelltower_admin/board. A board from partway through a game solves but is
never logged. Unlike /cube_clear, a board seen on an earlier day isn't held
back: Yahoo has repeated Puzzmo's boards on other days (routes/ribbit.py), so
each day's own players decide.

The day is Puzzmo's: the date in America/Chicago, for every player, so a new
board starts at midnight Central everywhere, on Yahoo too (both sites' puzzles
start at 06:00 UTC in winter). For the first YESTERDAY_HOURS of a day,
yesterday's boards are offered too.

Solves are a search with a time budget (SOLVE_SECONDS), one at a time; their
results are kept in a small memo, so the day's boards are worked out once.
James's approval searches for longer (ADMIN_SOLVE_SECONDS) and stores the
route it finds with the board, so a restart doesn't lose it: every later solve
starts from the best route known (_known).

Memory: the packed word list sits in a file (Lexicon.on_disk), a plan is kept
as text, and one full search runs at a time. Measured on Linux 2026-12-31:
about 3 MB kept, and 1 to 4 MB more while a search runs. A junk board of a few
repeated letters takes up to 20 (st.MAX_PATHS sees to that).

Word reports work as on /cube_clear (crowd.py): a ✗ on a word SpellTower
refused, and "add it" for a word a player traced that the list lacks. The
corrections are SpellTower's own (the spelltower_* tables), never another
game's.
"""

import itertools
import json
import os
import re
import threading
from collections import Counter, OrderedDict, defaultdict
from datetime import datetime, timedelta

import pytz
from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from data import data_folder, word_pop, words
from extensions import (INTERACTIVE_LIMITS, auth, db_cursor, limiter, log_page_visit, log_solve, named_lock,
                        pst_now_str, transaction)
from functions import spelltower as st
from helpers import ISO_DATE as _DATE
from helpers import ValidationError, json_object, make_schema_data, parse_iso_day, release_memory
from memo import DayMemo, days_around
from monitoring import alerts

bp = Blueprint('spelltower', __name__)

PAGE = 'spelltower.html'
PATH = '/spelltower'

# Puzzmo's calendar (see the module docstring).
GAME_TZ = pytz.timezone('America/Chicago')

# Which game an approval's board is from, in its `site` column.
SITE_NAMES = {'puzzmo': 'Puzzmo', 'yahoo': 'Yahoo'}


def _game_now():
    """The time now in Puzzmo's calendar. A name of this module's own, so
    tests can set the clock."""
    return datetime.now(GAME_TZ)


def _game_today():
    """Today's date in Puzzmo's calendar."""
    return _game_now().date()


##### the word list #####

# The word list with SpellTower's corrections (st.Lexicon), as
# CrowdList.corrected keeps it: read again every 12 hours, or straight after
# a change.
_lexicon = {'value': None, 'expires': 0.0}
# Bumped by every change to the corrections, and a number for every build, as
# on /cube_clear (whose notes say what each guards against).
_words_gen = {'n': 0}
_builds = itertools.count(1)
# Where the packed list's file goes: on the dyno's own disk, beside the other
# solvers' mapped data (functions/mapped.py). Gitignored.
LEXICON_FOLDER = os.path.join(data_folder, '.mapped', 'spelltower')


class _Built(st.Lexicon):
    """A built list carrying its build number, so a plan's memo key always
    names the list the plan was worked out on. A plain st.Lexicon (tests put
    one in place) counts as build 0."""

    __slots__ = ('serial',)


def _forget_words():
    """Make the next get_lexicon() re-read the corrections. The plans go too:
    the memo keys on the list's build, so they could never be served again."""
    _words_gen['n'] += 1
    _lexicon['expires'] = 0.0
    _forget_plans()


SPELLTOWER_CROWD = crowd.CrowdList('spelltower', on_change=_forget_words)


def _build_lexicon(invalid, added):
    """data.words minus the removed words plus the added ones, packed. In a
    file if the disk takes it, else in memory (about 3 MB)."""
    source = (w for w in words if w not in invalid) if invalid else words
    lexicon = _Built.build(itertools.chain(source, added), word_pop)
    try:
        lexicon = lexicon.on_disk(LEXICON_FOLDER)
    except OSError as e:
        print(f'spelltower: word list kept in memory instead ({type(e).__name__}: {e})', flush=True)
    lexicon.serial = next(_builds)
    release_memory()
    return lexicon


def get_lexicon():
    """The full word list with SpellTower's own corrections applied. The raw
    list if the DB has never been reachable (crowd.CrowdList.corrected)."""
    gen = _words_gen['n']
    lexicon = SPELLTOWER_CROWD.corrected(_lexicon, _build_lexicon)
    if _words_gen['n'] != gen:
        _lexicon['expires'] = 0.0
    return lexicon


def page_context():
    """What the page template needs besides the SEO blob. Rendering the page
    never touches the database."""
    return {'data_ok': bool(words), 'width': st.WIDTH, 'height': st.HEIGHT, 'min_word': st.MIN_WORD,
            'row_letters': st.ROW_LETTERS, 'low_rows': st.LOW_ROWS, 'yesterday_hours': YESTERDAY_HOURS}


##### the page's requests #####

# Words a player has hidden with ✗, sent with each solve so it leaves them out.
MAX_EXCLUDE = 200
# Words a player has played on the page's board, sent with each solve.
MAX_PLAYED = st.MAX_WORDS
_WORD = re.compile(r'[a-z]{%d,%d}' % (st.MIN_WORD, st.CELLS))
# The page's modes, kept in the vote log only.
PAGE_MODES = ('help', 'solve')

# Seconds a player's solve may search, and James's approval (Heroku drops a
# request at 30).
SOLVE_SECONDS = 2.5
ADMIN_SOLVE_SECONDS = 15.0
# While another solve holds the search, a request waits this long, then gets
# a quick route of its own: the search's first run, not kept in the memo. The
# quick ones take turns too, so at most two searches hold memory at once.
WAIT_SECONDS = 0.5
# James's approval waits longer for its turn, but wait and search together
# must stay under Heroku's 30 seconds.
ADMIN_WAIT_SECONDS = 8.0
# Plans kept: the day's boards, as far as players have got with them.
PLAN_MEMO = 32
# Boards whose best route is remembered (see _known).
KNOWN_BOARDS = 12


def _board_from(data):
    """The board (functions/spelltower.py) from a POST body's `board` rows,
    or ValidationError."""
    try:
        board = st.parse_board(data.get('board'))
    except st.BoardError as e:
        raise ValidationError(str(e))
    return board


def _word_from(value, field='word'):
    word = value.strip().lower() if isinstance(value, str) else ''
    if not _WORD.fullmatch(word):
        raise ValidationError(f'{field} must be {st.MIN_WORD} or more letters')
    return word


def _exclude_from(data):
    raw = data.get('exclude')
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or len(raw) > MAX_EXCLUDE:
        raise ValidationError('exclude must list words')
    return frozenset(_word_from(w, 'exclude') for w in raw)


def _played_from(data):
    """The words played on the page's board, each a list of [row, column]
    cells on the board as it stood then: a list, checked for shape only."""
    raw = data.get('played')
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_PLAYED or not all(isinstance(p, list) for p in raw):
        raise ValidationError('played must list words, each a list of tiles')
    return raw


def _after_played(board, played):
    """The board after the played words: (board, [(word, points), ...]), or
    ValidationError if one isn't a path on the board as it stood."""
    done = []
    for cells in played:
        try:
            word, points, board = st.play(board, cells)
        except st.BoardError as e:
            raise ValidationError(f'played word {len(done) + 1}: {e}')
        done.append((word, points))
    return board, done


# (board text, played, excluded, list build) -> the plan as JSON text: a few
# KB each, where the same plan as Python lists is ten times that. Least
# recently used out first.
_plans = OrderedDict()
_plans_lock = threading.Lock()
# One full search at a time, and one quick one: a search uses a whole CPU,
# and the site runs one worker (Procfile).
_search_lock = threading.Lock()
_quick_lock = threading.Lock()
# board text -> {'saved': route, 'found': (rank, route)}: the best routes
# known from a starting board, each a list of words as [row, column] cells.
# 'saved' came with James's approval (its `route` column), 'found' is the
# best a solve here has met. Every search starts from them, so a plan never
# gets worse after a restart, or after a player plays the route's first word.
_known = OrderedDict()


def _forget_plans():
    """After a change to the word list. The routes found go with the plans:
    one with a word that's gone would outrank every route still good."""
    with _plans_lock:
        _plans.clear()
        for entry in _known.values():
            entry.pop('found', None)


def _played_text(played):
    return json.dumps(played, separators=(',', ':'))


def _plan_key(board, played, exclude, lexicon):
    return (st.board_text(board), _played_text(played), tuple(sorted(exclude)), getattr(lexicon, 'serial', 0))


def _remembered(key):
    with _plans_lock:
        text = _plans.get(key)
        if text is None:
            return None
        _plans.move_to_end(key)
    return json.loads(text)


def _remember(key, plan):
    with _plans_lock:
        _plans[key] = json.dumps(plan, separators=(',', ':')).encode()
        _plans.move_to_end(key)
        while len(_plans) > PLAN_MEMO:
            _plans.popitem(last=False)


def _known_from(text, played):
    """The routes known from this starting board that begin with the played
    words, without those words."""
    with _plans_lock:
        entry = _known.get(text, {})
        routes = [entry['saved']] if 'saved' in entry else []
        if 'found' in entry:
            routes.append(entry['found'][1])
    n = len(played)
    return [route[n:] for route in routes if len(route) > n and route[:n] == played]


def _learn(text, saved=None, found=None):
    """Remember a route from a starting board: the approval's, or one a solve
    found, as (rank, route), if it beats the last. The plans kept for the
    boards along a new route go, as they were worked out without it: a player
    following it could be told a lower score after a word than before it."""
    new = []
    with _plans_lock:
        entry = _known.setdefault(text, {})
        _known.move_to_end(text)
        if saved is not None and saved != entry.get('saved'):
            entry['saved'] = saved
            if saved != entry.get('found', (0, None))[1]:
                new = saved
        if found is not None and found[0] > entry.get('found', (-1,))[0]:
            entry['found'] = found
            new = found[1]
        if new:
            along = {_played_text(new[:n]) for n in range(len(new) + 1)}
            for key in [k for k in _plans if k[0] == text and k[1] in along]:
                del _plans[key]
        while len(_known) > KNOWN_BOARDS:
            _known.popitem(last=False)


def plan_for(start, played, exclude, seconds=None, deeper=False, lexicon=None, known=()):
    """The plan for the board after the played words: (plan, the played words
    as (word, points), the board now). From the memo, else worked out under
    the search lock (SOLVE_SECONDS, unless `seconds`); a request that can't
    get the lock within WAIT_SECONDS gets a quick plan, not kept. `deeper`
    (James's approval) searches again whatever the memo holds, and waits its
    turn. `known` is more routes from that board to start from."""
    seconds = SOLVE_SECONDS if seconds is None else seconds
    lexicon = get_lexicon() if lexicon is None else lexicon
    board, done = _after_played(start, played)
    text = st.board_text(start)
    key = _plan_key(start, played, exclude, lexicon)

    def routes():
        return _known_from(text, played) + list(known)

    plan = None if deeper else _remembered(key)
    if plan is not None:
        return plan, done, board
    if _search_lock.acquire(timeout=ADMIN_WAIT_SECONDS if deeper else WAIT_SECONDS):
        try:
            plan = None if deeper else _remembered(key)
            if plan is None:
                plan = st.plan(board, lexicon, word_pop, exclude, seconds, routes())
                if all(word in lexicon for word, _points in done):
                    words_played = done + [(step['word'], step['points']) for step in plan['route']]
                    _learn(text, found=(st.rank(words_played, plan['bonus'], word_pop),
                                        played + [step['path'] for step in plan['route']]))
                # After _learn, which drops the older plans along the route.
                _remember(key, plan)
        finally:
            _search_lock.release()
            release_memory()
    else:
        with _quick_lock:
            plan = st.plan(board, lexicon, word_pop, exclude, 0, routes(), st.PASSES[:1])
        plan['quick'] = True
    return plan, done, board


def known_plan(board):
    """The plan for a starting board with nothing hidden, if one is in the
    memo (the admin page shows it; it never searches)."""
    return _remembered(_plan_key(board, [], frozenset(), get_lexicon()))


def solve_request(data):
    """The JSON the page renders: the board now (after the words the player
    has played on the page), those words, and st.plan() for it."""
    start = _board_from(data)
    played = _played_from(data)
    exclude = _exclude_from(data)
    if SPELLTOWER_BOARDS_LIVE:
        # Today's approved routes come with today's boards (_learn), read at
        # most once a minute.
        _boards.get(_game_today())
    # One list for the plan and the listed marks.
    lexicon = get_lexicon()
    plan, done, board = plan_for(start, played, exclude, lexicon=lexicon)
    return jsonify(board=st.board_rows(board),
                   played=[{'word': w, 'points': p, 'listed': w in lexicon} for w, p in done],
                   plan=plan)


##### boards: shape and storage #####

# When players' boards are served: this many players (one per network)
# entering the same board that day. Players are never told the number.
SERVE_NETWORKS = 2
# The most boards one day offers: James's approvals first, then the players'.
TODAYS_BOARDS_MAX = 3
# Boards one player can log on one day: a few typo fixes, with room to spare.
BOARDS_PER_PLAYER_PER_DAY = 10
# 'typed' = entered by the player; 'edited' = loaded from today's boards,
# then changed. A board loaded and left as it is is never logged, so an
# offered board can't confirm itself.
BOARD_SOURCES = ('typed', 'edited')
# Live on /spelltower from launch. False keeps logging boards but offers none
# (except on /spelltower_admin/board).
SPELLTOWER_BOARDS_LIVE = True
# James's approval: a row of its own, with this as its source, and this and
# its site as its voter hash (a real one is 32 hex characters), so one board
# can be both sites' on a day. One a day for each site. Never a player. The
# first two approvals (2026-12-31) have no site in the hash, so an approval is
# always looked up by its source and site.
APPROVAL = 'admin'
# How long a day's boards are reused before they're read again, and how long
# a failed read waits. One gunicorn worker, so the memo is the only copy.
BOARDS_CACHE_SECONDS = 60
READ_RETRY_SECONDS = 60
# For this many hours after midnight Central, yesterday's boards are offered
# too, for players still finishing yesterday's puzzle (as on /typeshift).
YESTERDAY_HOURS = 3
# A board as stored: st.board_text, its rows top first with '/' between them.
# Capitals and small letters differ there (a small one is a star tile), so
# the column compares them exactly.
BOARD_LEN = st.CELLS + st.HEIGHT - 1

# The columns every read of spelltower_boards returns, in this order.
_COLUMNS = 'board, source, voter_hash, played_on, updated_at, prefix_hash, site, route'
(BOARD, SOURCE, VOTER, PLAYED_ON, UPDATED, PREFIX, SITE, ROUTE) = range(8)


def _rows(text):
    return text.split('/')


def _fetch(sql, params):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def rows_logged_between(first, last):
    """Every row logged between these days."""
    return _fetch(f"SELECT {_COLUMNS} FROM spelltower_boards WHERE played_on BETWEEN %s AND %s", (first, last))


# How long a write waits for another of the same voter's to finish.
LOCK_SECONDS = 3


def _one_at_a_time(cursor, voter, day):
    """One of a voter's writes for a date at a time, so two of their requests
    can't both count the same rows and then both insert. Raises if the other
    keeps the lock LOCK_SECONDS."""
    return named_lock(cursor, f'spelltower:{voter}:{day}', LOCK_SECONDS)


def store_board(day, voter, prefix, board, source):
    """Log one player's board; the same board again that day only updates
    their row. Inline, not on the write-behind queue: a missing table there
    would drop the rest of its batch, page visits included. Best-effort."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor), _one_at_a_time(cursor, voter, day):
            cursor.execute(
                "SELECT COUNT(*) FROM spelltower_boards "
                "WHERE voter_hash = %s AND played_on = %s AND board <> %s",
                (voter, day, board))
            if cursor.fetchone()[0] >= BOARDS_PER_PLAYER_PER_DAY:
                return
            cursor.execute(
                """INSERT INTO spelltower_boards (played_on, voter_hash, prefix_hash, board, source,
                       created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE source = new.source, prefix_hash = new.prefix_hash,
                       updated_at = new.updated_at""",
                (day, voter, prefix, board, source, now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('spelltower_board_log_failed', exc=type(e).__name__, msg=e)


def store_approval(day, board, site):
    """Approve this board for `day` as `site`'s. One board a day for each
    site: this takes the place of James's approval of any other board as that
    site's that day. Both writes happen or neither. Returns how many other
    boards' approvals it replaced. Raises: the admin page says whether it
    worked."""
    now = pst_now_str()
    with db_cursor() as (conn, cursor), _one_at_a_time(cursor, APPROVAL, day), transaction(conn, cursor):
        cursor.execute("DELETE FROM spelltower_boards WHERE source = %s AND played_on = %s "
                       "AND site = %s AND board <> %s", (APPROVAL, day, site, board))
        replaced = cursor.rowcount
        cursor.execute(
            """INSERT INTO spelltower_boards (played_on, voter_hash, board, source, site, created_at, updated_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s) AS new
               ON DUPLICATE KEY UPDATE updated_at = new.updated_at""",
            (day, f'{APPROVAL}:{site}', board, APPROVAL, site, now, now))
    return replaced


def store_route(day, board, route):
    """Keep the route the approval's long search found with the board's
    approvals that day. Raises."""
    with db_cursor() as (conn, cursor):
        cursor.execute("UPDATE spelltower_boards SET route = %s WHERE board = %s AND source = %s "
                       "AND played_on = %s", (json.dumps(route, separators=(',', ':')), board, APPROVAL, day))
        conn.commit()


def saved_routes(board):
    """The routes saved with this board's approvals, on any day. Raises."""
    rows = _fetch("SELECT route FROM spelltower_boards WHERE board = %s AND source = %s AND route IS NOT NULL",
                  (board, APPROVAL))
    return [route for route in (_saved_route(row[0]) for row in rows) if route]


def remove_approval(board, day, site):
    """Take back James's approval of this board for `day` as `site`'s;
    players' rows, the other site's approval, and his approvals of it on
    other days, stay. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM spelltower_boards WHERE board = %s AND source = %s AND played_on = %s "
                       "AND site = %s", (board, APPROVAL, day, site))
        removed = cursor.rowcount
        conn.commit()
    return removed


def remove_board(board, day):
    """Delete every entry of this board on `day`, approvals too: test boards,
    or junk. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM spelltower_boards WHERE board = %s AND played_on = %s", (board, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


##### boards: what they add up to #####

def _networks(rows):
    """One row per network (crowd.one_per_network), from players' rows."""
    return crowd.one_per_network([row for row in rows if row[SOURCE] in BOARD_SOURCES], VOTER, PREFIX, UPDATED)


def _saved_route(text):
    """An approval's stored route as a list of words of [row, column] cells,
    or None. Its words are checked against the board when it's used
    (st.plan), so only the shape matters here."""
    try:
        route = json.loads(text) if text else None
    except ValueError:
        return None
    return route if isinstance(route, list) and all(isinstance(path, list) for path in route) else None


def consensus(rows):
    """What one board's rows from one day add up to: board, rows, players
    (networks), why (None when settled by an approval or SERVE_NETWORKS
    players), approved, sites (the SITE_NAMES keys it's approved for), site
    (their names, None without one), route (saved with an approval, or None),
    last_update."""
    approvals = [row for row in rows if row[SOURCE] == APPROVAL]
    sites = [site for site in SITE_NAMES if any(row[SITE] == site for row in approvals)]
    players = len(_networks(rows))
    short = SERVE_NETWORKS - players
    why = None if approvals or short <= 0 else f'needs {short} more player{"s" if short != 1 else ""}'
    if _text_board(rows[0][BOARD]) != rows[0][BOARD]:
        # A damaged row (only a hand edit could store one): shown on the
        # admin page to remove, never offered.
        why = 'not a full board'
    return {
        'board': rows[0][BOARD],
        'rows': _rows(rows[0][BOARD]),
        'players': players,
        'why': why,
        'approved': bool(approvals),
        'sites': sites,
        'site': ' and '.join(SITE_NAMES[site] for site in sites) or None,
        'route': next(filter(None, (_saved_route(row[ROUTE]) for row in approvals)), None),
        'last_update': max(row[UPDATED] for row in rows),
    }


def todays_boards(rows, day):
    """The boards to offer on `day`, and what the admin page shows about it.

    rows -- the spelltower_boards rows logged on `day` (others are ignored).

    James's approvals come first, in the order of SITE_NAMES, then the
    players' boards, most players first, at most TODAYS_BOARDS_MAX.

    Returns (boards, groups): boards is a list of {'rows', 'approved',
    'site'} for the page; groups is every board logged that day with its
    consensus and 'served', most players first.
    """
    by_board = defaultdict(list)
    for row in rows:
        if row[PLAYED_ON] == day:
            by_board[row[BOARD]].append(row)
    groups = [dict(consensus(board_rows), served=False) for board_rows in by_board.values()]
    groups.sort(key=lambda g: (-g['players'], g['board']))

    ready = [g for g in groups if g['why'] is None]
    names = list(SITE_NAMES)
    offered = (sorted((g for g in ready if g['approved']),
                      key=lambda g: names.index(g['sites'][0]) if g['sites'] else len(names))
               + [g for g in ready if not g['approved']])
    boards = crowd.serve_top(offered, TODAYS_BOARDS_MAX,
                             lambda g: {'rows': g['rows'], 'approved': g['approved'], 'site': g['site']})
    return boards, groups


def _read_boards(day):
    """The boards offered on `day`, for the memo. The routes saved with
    James's approvals are learned on the way."""
    boards, groups = todays_boards(rows_logged_between(day, day), day)
    for g in groups:
        if g['route'] and g['why'] is None:
            _learn(g['board'], saved=g['route'])
    return boards


# The boards offered for a day, as the page gets them: read at most once a
# minute, and a failed read keeps the last boards (memo.py).
_boards = DayMemo(_read_boards, 'spelltower_board_read_failed', BOARDS_CACHE_SECONDS, READ_RETRY_SECONDS,
                  prune=days_around(2))


def _forget_boards():
    """After an admin change: the next request reads the boards again."""
    _boards.forget()


def _reply(today, todays, yesterdays):
    """The `todays_boards` reply from today's boards and (an empty list
    after YESTERDAY_HOURS) yesterday's, leaving out any of yesterday's that
    is also today's."""
    offered = {'/'.join(b['rows']) for b in todays}
    return {'boards': todays, 'yesterday': [b for b in yesterdays if '/'.join(b['rows']) not in offered],
            'day': today.isoformat(), 'yesterday_day': (today - timedelta(days=1)).isoformat()}


def todays_reply(serve_dark=False):
    """The `todays_boards` action: the boards for Puzzmo's today and, in the
    first YESTERDAY_HOURS after midnight Central, yesterday's; plus today's
    date."""
    now = _game_now()
    today = now.date()
    if not (serve_dark or SPELLTOWER_BOARDS_LIVE):
        return jsonify(boards=[], yesterday=[], day=today.isoformat())
    todays = _boards.get(today)
    yesterdays = _boards.get(today - timedelta(days=1)) if now.hour < YESTERDAY_HOURS else []
    return jsonify(**_reply(today, todays, yesterdays))


def first_paint_reply():
    """The `todays_boards` reply as the last lookups in this process found
    the boards, fresh or not, for the page to draw its offer as it arrives
    (an offer that came later would push the board down, a layout shift);
    None until today's (and, early in the day, yesterday's) have been looked
    up. Never reads the database: the page still asks for the newest."""
    if not SPELLTOWER_BOARDS_LIVE:
        return None
    now = _game_now()
    today = now.date()
    todays = _boards.peek(today)
    if todays is None:
        return None
    yesterdays = []
    if now.hour < YESTERDAY_HOURS:
        yesterdays = _boards.peek(today - timedelta(days=1))
        if yesterdays is None:
            return None
    return _reply(today, todays, yesterdays)


def _board_day(value):
    """The day a logged board belongs to: the page's `day` (Puzzmo's date
    when the player started the board) if that is today or yesterday in
    Puzzmo's calendar, else today. Never a reason to refuse a log."""
    today = _game_today()
    day = parse_iso_day(value)
    return day if day is not None and today - timedelta(days=1) <= day <= today else today


def log_board(data):
    """A board a player uses, sent once per version of it. Always the same
    reply, stored or not: only a full starting board is kept."""
    board = _board_from(data)
    source = data.get('source')
    if source not in BOARD_SOURCES:
        raise ValidationError('source must be typed or edited')
    if not st.is_start(board):
        return jsonify(status='success')
    day = _board_day(data.get('day'))
    text = st.board_text(board)
    if source == 'edited' and text in {'/'.join(b['rows']) for b in _boards.get(day)}:
        # Changed and then changed back: still the board on offer, which
        # can't vote for itself.
        return jsonify(status='success')
    store_board(day, crowd.player_hash('spelltower'), crowd.prefix_hash('spelltower'), text, source)
    return jsonify(status='success')


##### word reports #####

VOTE_ACTIONS = ('reject', 'restore', 'suggest_missing')


def puzzle_tag(board):
    """Which board a vote came from: its rows top first, a colon between
    them (the colon is what makes the admin search look at boards)."""
    return ':'.join(st.board_rows(board))


def _fits_letters(word, board):
    """Are the word's letters all on the board, as many times as it uses
    them? Blocks junk; the word itself was on a route this board showed."""
    have = Counter(''.join(st.board_rows(board)).lower())
    return all(have[ch] >= n for ch, n in Counter(word).items())


def handle_vote(data):
    """A crowd vote posted to /spelltower. Every reply is the same whether or
    not the vote changed the list (see crowd.py)."""
    action = data.get('action')
    start = _board_from(data)
    tag = puzzle_tag(start)
    mode = data.get('mode') if data.get('mode') in PAGE_MODES else None

    if action == 'reject':
        word = _word_from(data.get('word'))
        # Only a word the list has and the board's letters allow: anything
        # else is not a result this player could have been shown.
        if _fits_letters(word, start) and word in get_lexicon():
            SPELLTOWER_CROWD.record_vote(word, 'invalid', tag, mode)
        return jsonify(status='success')

    if action == 'restore':
        # Tapping a hidden word back: takes back this player's ✗, if it
        # counted.
        SPELLTOWER_CROWD.retract_vote(_word_from(data.get('word')), 'invalid', tag, mode)
        return jsonify(status='success')

    # suggest_missing: a word the player traced on the board as it stands
    # after the words before it, so it can only be a path on this board.
    board, _done = _after_played(start, _played_from(data))
    try:
        word, _points, _after = st.play(board, data.get('path'))
    except st.BoardError as e:
        raise ValidationError(str(e))
    if word in get_lexicon():
        return jsonify(status='success', result='already_listed', word=word)
    if len(word) <= st.MAX_WORD:
        # The packed list holds none longer, so adding one would do nothing.
        SPELLTOWER_CROWD.record_vote(word, 'missing', tag, mode)
    return jsonify(status='success', result='recorded', word=word)


def handle_action(data, serve_dark=False):
    """A JSON body posted with an `action`: a board to log, today's boards,
    or a crowd vote. `serve_dark` (only /spelltower_admin/board) offers
    boards even while SPELLTOWER_BOARDS_LIVE is off."""
    action = data.get('action')
    if action == 'log_board':
        return log_board(data)
    if action == 'todays_boards':
        return todays_reply(serve_dark)
    if action in VOTE_ACTIONS:
        return handle_vote(data)
    raise ValidationError('unknown action')


@bp.route(PATH, methods=['GET', 'POST'])
@limiter.limit(INTERACTIVE_LIMITS)
def run_spelltower():
    """The page, a solve, or an `action` (a board to log, today's boards, a
    word report)."""
    if request.method == 'POST':
        data = json_object()
        if 'action' in data:
            return handle_action(data)
        response = solve_request(data)
        log_solve(PAGE, data)
        return response
    schema_data = make_schema_data(
        "SpellTower Answers & Hints Today - Puzzmo & Yahoo SpellTower Solver",
        "Stuck on SpellTower from Puzzmo or Yahoo Games? Load or enter today's tower for hints, or a "
        "high-scoring route word by word.",
        "https://www.jamesapplewhite.com/spelltower"
    )
    log_page_visit(PAGE)
    return render_template(PAGE, schema_data=schema_data, boards_on=SPELLTOWER_BOARDS_LIVE,
                           first_reply=first_paint_reply(), post_url=PATH, approve=False, **page_context())


##### admin #####

ADMIN = '/spelltower_admin'
ADMIN_TABS = ('boards', 'reports', 'invalid', 'added')
# The days the Today's Boards tab shows: the game's today, the two before,
# and tomorrow (approved ahead).
ADMIN_DAYS_BACK = 2


def _back(**message):
    """Back to /spelltower_admin as the admin left it, with a message."""
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


def _text_board(value):
    """A full starting board from a form or a link (rows joined by '/'), as
    stored, or None."""
    if not isinstance(value, str) or len(value) != BOARD_LEN:
        return None
    try:
        board = st.parse_board(value.split('/'))
    except st.BoardError:
        return None
    return st.board_text(board) if st.is_start(board) else None


def _site(value):
    """A SITE_NAMES key as a form sends it, else None."""
    return value if value in SITE_NAMES else None


def _admin_days():
    """(days, error): the Today's Boards tab, newest day first."""
    today = _game_today()
    first, last = today - timedelta(days=ADMIN_DAYS_BACK), today + timedelta(days=1)
    try:
        rows = rows_logged_between(first, last)
    except Exception as e:
        print(f"Error loading spelltower admin boards: {e}")
        return [], f'{type(e).__name__}: {e}'
    days = []
    day = last
    while day >= first:
        _boards_offered, groups = todays_boards(rows, day)
        for g in groups:
            plan = known_plan(st.parse_board(g['rows'])) if g['why'] != 'not a full board' else None
            g['plan'] = ({'total': plan['points'] + plan['bonus'], 'bonus': plan['bonus'], 'left': plan['left'],
                          'words': [s['word'] for s in plan['route']]} if plan else None)
        if groups:
            days.append({'day': day, 'groups': groups})
        day -= timedelta(days=1)
    return days, None


@bp.route(ADMIN)
@auth.login_required
def spelltower_admin():
    """Recent boards to approve, what players have reported, and
    SpellTower's corrected word list."""
    args = request.args.to_dict()
    args.setdefault('tab', 'boards')
    try:
        view, crowd_error = SPELLTOWER_CROWD.admin_view(args, request.path, tabs=ADMIN_TABS), None
    except Exception as e:
        print(f"Error loading spelltower admin word lists: {e}")
        view = SPELLTOWER_CROWD.empty_view(ADMIN, args['tab'] if args['tab'] in ADMIN_TABS else 'boards')
        crowd_error = f'{type(e).__name__}: {e}'
    days, load_error = _admin_days()
    return render_template('spelltower_admin.html', **view,
                           crowd_error=crowd_error, days=days, load_error=load_error,
                           boards_live=SPELLTOWER_BOARDS_LIVE, game_today=_game_today(),
                           serve_networks=SERVE_NETWORKS, todays_boards_max=TODAYS_BOARDS_MAX,
                           yesterday_hours=YESTERDAY_HOURS, sites=SITE_NAMES,
                           admin_seconds=int(ADMIN_SOLVE_SECONDS))


@bp.route(ADMIN + '/board', methods=['GET', 'POST'])
@auth.login_required
def spelltower_admin_board():
    """James's board entry: /spelltower's own editor and solver, with an
    Approve bar in place of logging. Its JSON posts are solves and today's
    boards; it never logs a board or a vote, so nothing here counts as a
    player. ?board= (from /spelltower_admin) starts it with that board, and
    ?day= is the Approve date."""
    if request.method == 'POST':
        data = json_object()
        if 'action' in data:
            if data.get('action') != 'todays_boards':
                raise ValidationError('only todays_boards here')
            return handle_action(data, serve_dark=True)
        return solve_request(data)
    preload, load_error = None, None
    raw = request.args.get('board', '')
    if raw:
        preload = _text_board(raw)
        if preload is None:
            load_error = 'Not a board: open one from the admin page'
    day = parse_iso_day(request.args.get('day', ''))
    return render_template(PAGE, schema_data=None, boards_on=True, first_reply=None, post_url=ADMIN + '/board',
                           approve=True, approve_day=day or _game_today(), sites=SITE_NAMES,
                           preload=_rows(preload) if preload else None, load_error=load_error, **page_context())


def _warm(day, text):
    """Work out an approved board's route with the admin budget, for players
    to get from the memo, and store it with the approval. It starts from the
    routes saved with this board before, so it never stores a worse one.
    Returns the plan."""
    plan, _done, _board = plan_for(st.parse_board(_rows(text)), [], frozenset(),
                                   seconds=ADMIN_SOLVE_SECONDS, deeper=True, known=saved_routes(text))
    if plan['route'] and not plan.get('quick'):
        store_route(day, text, [step['path'] for step in plan['route']])
    return plan


def _plan_note(plan):
    if not plan['route']:
        return 'no word fits the board'
    note = f"{plan['points'] + plan['bonus']:,} points in {len(plan['route'])} words"
    if plan.get('quick'):
        note += ' (another solve was running, so this is a quick one: approve again for the full search)'
    return note


@bp.route(ADMIN + '/approve_typed_board', methods=['POST'])
@auth.login_required
def spelltower_approve_typed_board():
    """Serve this board to players on `played_on` as one site's: one James
    entered on /spelltower_admin/board, or Approve on a player's board. Works
    out its route too, with the admin budget."""
    day = parse_iso_day(request.form.get('played_on', ''))
    board = _text_board(request.form.get('board', ''))
    site = _site(request.form.get('site'))
    if board is None:
        return _back(error=f'Not a board: check the {st.CELLS} tiles, then approve again')
    if day is None:
        return _back(error='Pick a date')
    if site is None:
        return _back(error='Approve it for Puzzmo or for Yahoo')
    try:
        replaced = store_approval(day, board, site)
    except Exception as e:
        print(f"Error approving spelltower board: {e}")
        return _back(error='Database error')
    _forget_boards()
    instead = f', in place of your earlier {SITE_NAMES[site]} board that day' if replaced else ''
    try:
        note = _plan_note(_warm(day, board))
    except Exception as e:
        print(f"Error working out the approved spelltower board: {e}")
        note = "couldn't be worked out or saved"
    # Read again with the route in place.
    _forget_boards()
    return _back(success=f"Approved the {SITE_NAMES[site]} board for {day:%m-%d}: it's served now{instead}. "
                         f"Route: {note}")


@bp.route(ADMIN + '/unapprove_board', methods=['POST'])
@auth.login_required
def spelltower_unapprove_board():
    """Undo James's approval of a board for one day, as one site's: the
    players' boards decide again, and none of them is touched."""
    board = _text_board(request.form.get('board', ''))
    played_on = request.form.get('played_on', '')
    day = parse_iso_day(played_on) if _DATE.fullmatch(played_on) else None
    site = _site(request.form.get('site'))
    if board is None or day is None or site is None:
        return _back(error='Not a board')
    try:
        removed = remove_approval(board, day, site)
    except Exception as e:
        print(f"Error undoing spelltower approval: {e}")
        return _back(error='Database error')
    if not removed:
        return _back(error=f'That board was not approved for {SITE_NAMES[site]} that day')
    _forget_boards()
    return _back(success=f"{SITE_NAMES[site]} approval undone: the players' boards decide again")


@bp.route(ADMIN + '/remove_board', methods=['POST'])
@auth.login_required
def spelltower_remove_board():
    """Delete one day's entries of a board, approvals too: test boards, or
    junk. Takes the board as stored, so a damaged row can go too."""
    board = request.form.get('board')
    played_on = request.form.get('played_on', '')
    day = parse_iso_day(played_on) if _DATE.fullmatch(played_on) else None
    if day is None or board is None or len(board) > BOARD_LEN:
        return _back(error='Not a board')
    try:
        removed = remove_board(board, day)
    except Exception as e:
        print(f"Error removing spelltower board: {e}")
        return _back(error='Database error')
    _forget_boards()
    return _back(success=f"Removed {removed} entr{'y' if removed == 1 else 'ies'} of that board on {day}")


@bp.route(ADMIN + '/add_word', methods=['POST'])
@auth.login_required
def spelltower_add_word():
    """Remove a word from SpellTower's list ('invalid') or add one ('missing')."""
    return crowd.admin_add_word(SPELLTOWER_CROWD, _back)


@bp.route(ADMIN + '/remove_word', methods=['POST'])
@auth.login_required
def spelltower_remove_word():
    """Undo an entry in either list, and reset that word's votes."""
    return crowd.admin_undo_word(SPELLTOWER_CROWD, _back)
