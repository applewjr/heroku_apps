"""Cube Clear: the /cube_clear page and its solves, today's boards, word
reports, and /cube_clear_admin.

The solver (functions/cube_clear.py) works on the word list already in
memory (data.words) with Cube Clear's own crowd corrections, ranked by
data.word_pop. Nothing is fetched at runtime: the solver never contacts
Puzzmo.

Today's boards. A Cube Clear board is 36 letters to type, so the first
players each day do it for the players after them, as on /typeshift (whose
day rules these copy) and /4x6 (whose one-approval-a-day rules these copy).
A full 6x6 board is logged once a player solves it; once enough players
(one per network) have entered the same board, later players are offered
it. Nothing is guessed: every board served was typed by players, or by
James, who approves boards on /cube_clear_admin or enters his own on
/cube_clear_admin/board. A board from partway through a game solves but is
never logged.

The day is Puzzmo's: the date in America/Chicago, for every player (Puzzmo's
own page code works "today" out in that zone, checked for /circuits
2026-11-19), so a new board starts at midnight Central everywhere. For the
first YESTERDAY_HOURS of a day, yesterday's board is offered too.

Solves are a search with a time budget (SOLVE_SECONDS), one at a time; their
results are kept in a small memo, so the day's board is worked out once.
James's approval works it out with a longer budget (ADMIN_SOLVE_SECONDS), so
the day's route is the proven one before players arrive.

Word reports work as on /typeshift (crowd.py): a ✗ on a word Cube Clear
refused, and "add it" for a word a player traced that the list lacks. The
corrections are Cube Clear's own (the cube_clear_* tables), never another
game's.
"""

import itertools
import json
import re
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytz
from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from data import word_pop, words
from extensions import (INTERACTIVE_LIMITS, auth, db_cursor, limiter, log_page_visit, log_solve,
                        pst_now_str)
from functions import cube_clear as cc
from helpers import ISO_DATE as _DATE
from helpers import ValidationError, json_object, make_schema_data, parse_iso_day, release_memory
from monitoring import alerts

bp = Blueprint('cube_clear', __name__)

PAGE = 'cube_clear.html'
PATH = '/cube_clear'

# Puzzmo's calendar (see the module docstring).
GAME_TZ = pytz.timezone('America/Chicago')


def _game_now():
    """The time now in Puzzmo's calendar. A name of this module's own, so
    tests can set the clock."""
    return datetime.now(GAME_TZ)


def _game_today():
    """Today's date in Puzzmo's calendar."""
    return _game_now().date()


##### the word list #####

# The word list with Cube Clear's corrections (cc.Lexicon), as
# CrowdList.corrected keeps it: read again every 12 hours, or straight after
# a change. A module memo, not SimpleCache, which would pickle a copy on
# every read.
_lexicon = {'value': None, 'expires': 0.0}
# Bumped by every change to the corrections. A rebuild already reading when
# one lands can store a list from before it: if this moved while
# get_lexicon ran, the next request builds again.
_words_gen = {'n': 0}
# Every build gets a number of its own, so the plan memo never serves a route
# from an older list.
_builds = itertools.count(1)


class _Built(cc.Lexicon):
    """A built list carrying its build number, so a plan's memo key always
    names the list the plan was worked out on. A module-wide counter could
    name another request's build: two can build at once, and corrected()
    hands a caller a list it doesn't keep when a change overtakes the read.
    A plain cc.Lexicon (tests put one in place) counts as build 0."""

    __slots__ = ('serial',)


def _forget_words():
    """Make the next get_lexicon() re-read the corrections. The plans go
    too: the memo keys on the list's build, so they could never be served
    again, only take room."""
    _words_gen['n'] += 1
    _lexicon['expires'] = 0.0
    _forget_plans()


CUBE_CLEAR_CROWD = crowd.CrowdList('cube_clear', on_change=_forget_words)


def _build_lexicon(invalid, added):
    """data.words minus the removed words plus the added ones. It filters as
    it goes, so no corrected copy of the whole set is held."""
    source = (w for w in words if w not in invalid) if invalid else words
    lexicon = _Built.build(itertools.chain(source, added))
    lexicon.serial = next(_builds)
    release_memory()
    return lexicon


def get_lexicon():
    """The full word list with Cube Clear's own corrections applied. The raw
    list if the DB has never been reachable (crowd.CrowdList.corrected)."""
    gen = _words_gen['n']
    lexicon = CUBE_CLEAR_CROWD.corrected(_lexicon, _build_lexicon)
    if _words_gen['n'] != gen:
        _lexicon['expires'] = 0.0
    return lexicon


def page_context():
    """What the page template needs besides the SEO blob. Rendering the page
    never touches the database."""
    return {'data_ok': bool(words), 'width': cc.WIDTH, 'height': cc.HEIGHT, 'min_word': cc.MIN_WORD,
            'neighbour_min': cc.NEIGHBOUR_MIN, 'row_letters': ''.join(sorted(cc.ROW_LETTERS)).upper(),
            'yesterday_hours': YESTERDAY_HOURS}


##### the page's requests #####

# Words a player has hidden with ✗, sent with each solve so it leaves them out.
MAX_EXCLUDE = 200
# Words a player has played on the page's board, sent with each solve.
MAX_PLAYED = cc.MAX_WORDS * 3
_WORD = re.compile(r'[a-z]{%d,%d}' % (cc.MIN_WORD, cc.WIDTH * cc.HEIGHT))
# The page's modes, kept in the vote log only.
PAGE_MODES = ('help', 'solve')

# Seconds a player's solve may search, and James's approval. A plan that
# runs out keeps the best route found and says it isn't proven.
SOLVE_SECONDS = 2.5
ADMIN_SOLVE_SECONDS = 20.0
# While another solve holds the search, a request waits this long, then
# gets a quick route of its own (QUICK_SECONDS, not kept in the memo).
WAIT_SECONDS = 0.5
QUICK_SECONDS = 0.3
# Plans kept: the day's board (with and without the words players hid) and
# the boards players are on.
PLAN_MEMO = 32


def _board_from(data):
    """(height, columns) from a POST body's `board` rows, or ValidationError.
    The page always sends 6 rows of 6."""
    rows = data.get('board')
    if not isinstance(rows, list) or len(rows) != cc.HEIGHT:
        raise ValidationError(f'board must be {cc.HEIGHT} rows')
    try:
        height, columns = cc.parse_board(rows)
    except cc.BoardError as e:
        raise ValidationError(str(e))
    if len(columns) != cc.WIDTH:
        raise ValidationError(f'every row needs {cc.WIDTH} squares')
    return height, columns


def _word_from(value, field='word'):
    word = value.strip().lower() if isinstance(value, str) else ''
    if not _WORD.fullmatch(word):
        raise ValidationError(f'{field} must be {cc.MIN_WORD} or more letters')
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


def _after_played(height, columns, played):
    """The board after the played words: (columns, [word, ...]), or
    ValidationError if one isn't a path on the board as it stood."""
    played_words = []
    for cells in played:
        try:
            word, columns = cc.play(height, columns, cells)
        except cc.BoardError as e:
            raise ValidationError(f'played word {len(played_words) + 1}: {e}')
        played_words.append(word)
    return columns, played_words


# (board text, played, excluded, list build) -> plan. Least recently used
# out first.
_plans = OrderedDict()
_plans_lock = threading.Lock()
# One search at a time: a plan uses a whole CPU for its budget, and the site
# runs one worker (Procfile).
_search_lock = threading.Lock()


def _forget_plans():
    with _plans_lock:
        _plans.clear()


def _plan_key(height, columns, played, exclude, lexicon=None):
    """The memo key, for plans worked out on `lexicon` (get_lexicon() if
    None)."""
    lexicon = get_lexicon() if lexicon is None else lexicon
    return (cc.board_text(height, columns), json.dumps(played, separators=(',', ':')),
            tuple(sorted(exclude)), getattr(lexicon, 'serial', 0))


def _remembered(key):
    with _plans_lock:
        plan = _plans.get(key)
        if plan is not None:
            _plans.move_to_end(key)
        return plan


def _remember(key, plan):
    with _plans_lock:
        _plans[key] = plan
        _plans.move_to_end(key)
        while len(_plans) > PLAN_MEMO:
            _plans.popitem(last=False)


def plan_for(height, start, played, exclude, seconds=None, wait=None, deeper=False, lexicon=None):
    """The plan for the board after the played words: (plan, played words,
    columns now). From the memo, else worked out under the search lock
    (SOLVE_SECONDS, unless `seconds`); a request that can't get the lock
    within `wait` (WAIT_SECONDS) gets a quick plan, not kept. `deeper`
    (James's approval) works it out again unless the memo's plan is
    already proven the fewest words. `lexicon`: the list to plan on
    (get_lexicon() if None)."""
    seconds = SOLVE_SECONDS if seconds is None else seconds
    wait = WAIT_SECONDS if wait is None else wait
    lexicon = get_lexicon() if lexicon is None else lexicon
    columns, played_words = _after_played(height, start, played)
    key = _plan_key(height, start, played, exclude, lexicon)

    def usable(plan):
        return plan is not None and not (deeper and plan['status'] != 'fewest')

    plan = _remembered(key)
    if usable(plan):
        return plan, played_words, columns
    if _search_lock.acquire(timeout=wait):
        try:
            plan = _remembered(key)
            if not usable(plan):
                plan = cc.plan(height, columns, lexicon, word_pop, exclude, seconds)
                _remember(key, plan)
        finally:
            _search_lock.release()
            release_memory()
    else:
        plan = dict(cc.plan(height, columns, lexicon, word_pop, exclude, QUICK_SECONDS), quick=True)
    return plan, played_words, columns


def known_plan(height, columns):
    """The plan for a starting board with nothing hidden, if one is in the
    memo (the admin page shows it; it never searches)."""
    return _remembered(_plan_key(height, columns, [], frozenset()))


def solve_request(data):
    """The JSON the page renders: the board now (after the words the player
    has played on the page), those words, and plan() for it."""
    height, start = _board_from(data)
    played = _played_from(data)
    exclude = _exclude_from(data)
    # One list for the plan and the listed marks.
    lexicon = get_lexicon()
    plan, played_words, columns = plan_for(height, start, played, exclude, lexicon=lexicon)
    return jsonify(board=cc.board_rows(height, columns),
                   played=[{'word': w, 'listed': w in lexicon} for w in played_words],
                   plan=plan)


##### boards: shape and storage #####

# When players' boards are served: this many players (one per network)
# entering the same board that day. Players are never told the number.
SERVE_NETWORKS = 2
# A board this many networks entered on an earlier day was that day's
# puzzle: not served as a later day's unless James approves it for that day.
PAST_MIN_NETWORKS = 2
# The most boards one day offers: James's approval first, then the players'.
TODAYS_BOARDS_MAX = 2
# Boards one player can log on one day: a few typo fixes, with room to spare.
BOARDS_PER_PLAYER_PER_DAY = 10
# 'typed' = entered by the player; 'edited' = loaded from today's boards,
# then changed. A board loaded and left as it is is never logged, so an
# offered board can't confirm itself.
BOARD_SOURCES = ('typed', 'edited')
# Live on /cube_clear from launch. False keeps logging boards but offers
# none (except on /cube_clear_admin/board).
CUBE_CLEAR_BOARDS_LIVE = True
# James's approval: a row of its own, with this as its source and its voter
# hash (a real one is 32 hex characters). One a day. Never a player.
APPROVAL = 'admin'
# How long a day's boards are reused before they're read again, and how long
# a failed read waits. One gunicorn worker, so the memo is the only copy.
BOARDS_CACHE_SECONDS = 60
READ_RETRY_SECONDS = 300
# For this many hours after midnight Central, yesterday's boards are offered
# too, for players still finishing yesterday's puzzle (as on /typeshift).
YESTERDAY_HOURS = 3
# A board as stored: its rows top first, upper case, '/' between them.
BOARD_LEN = cc.WIDTH * cc.HEIGHT + cc.HEIGHT - 1

# The columns every read of cube_clear_boards returns, in this order.
_COLUMNS = 'board, source, voter_hash, played_on, updated_at, prefix_hash'
(BOARD, SOURCE, VOTER, PLAYED_ON, UPDATED, PREFIX) = range(6)


def board_text(height, columns):
    """A starting board as stored and as the page gets it back."""
    return cc.board_text(height, columns).upper()


def _rows(text):
    return text.split('/')


def _fetch(sql, params):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def rows_with_board(board):
    """Every row for one board, any date."""
    return _fetch(f"SELECT {_COLUMNS} FROM cube_clear_boards WHERE board = %s", (board,))


def rows_logged_between(first, last):
    """Every row, any date, for each board logged between these days."""
    return _fetch(
        f"SELECT {_COLUMNS} FROM cube_clear_boards WHERE board IN "
        "(SELECT board FROM cube_clear_boards WHERE played_on BETWEEN %s AND %s)",
        (first, last))


# How long a write waits for another of the same voter's to finish.
LOCK_SECONDS = 3


@contextmanager
def _one_at_a_time(cursor, voter, day):
    """Hold a database lock on one voter's rows for one date, so two of their
    requests (or James's two approvals) can't both count the same rows, or
    both find none, and then both insert. A lock by name, since there may be
    no row yet to lock (routes/four_by_six.py). Raises if another request
    keeps it LOCK_SECONDS."""
    name = f'cube_clear:{voter}:{day}'
    cursor.execute("SELECT GET_LOCK(%s, %s)", (name, LOCK_SECONDS))
    got = cursor.fetchone()
    if not got or got[0] != 1:
        raise RuntimeError('another write for the same voter and date is still running')
    try:
        yield
    finally:
        try:
            cursor.execute("SELECT RELEASE_LOCK(%s)", (name,))
            cursor.fetchone()
        except Exception:
            pass


def store_board(day, voter, prefix, board, source):
    """Log one player's board; the same board again that day only updates
    their row. Inline, not on the write-behind queue: a missing table there
    would drop the rest of its batch, page visits included. Best-effort."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor), _one_at_a_time(cursor, voter, day):
            cursor.execute(
                "SELECT COUNT(*) FROM cube_clear_boards "
                "WHERE voter_hash = %s AND played_on = %s AND board <> %s",
                (voter, day, board))
            if cursor.fetchone()[0] >= BOARDS_PER_PLAYER_PER_DAY:
                return
            cursor.execute(
                """INSERT INTO cube_clear_boards (played_on, voter_hash, prefix_hash, board, source,
                       created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE source = new.source, prefix_hash = new.prefix_hash,
                       updated_at = new.updated_at""",
                (day, voter, prefix, board, source, now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('cube_clear_board_log_failed', exc=type(e).__name__, msg=e)


def store_approval(day, board):
    """Approve this board for `day`. One board a day: this takes the place
    of James's approval of any other board that day. Both writes happen or
    neither. Returns how many other boards' approvals it replaced. Raises:
    the admin page says whether it worked."""
    now = pst_now_str()
    with db_cursor() as (conn, cursor), _one_at_a_time(cursor, APPROVAL, day):
        # The Heroku pool runs with autocommit on (config.py), so the two
        # writes need a transaction of their own to be one change.
        cursor.execute("START TRANSACTION")
        try:
            cursor.execute("DELETE FROM cube_clear_boards WHERE voter_hash = %s AND played_on = %s "
                           "AND board <> %s", (APPROVAL, day, board))
            replaced = cursor.rowcount
            cursor.execute(
                """INSERT INTO cube_clear_boards (played_on, voter_hash, board, source, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE updated_at = new.updated_at""",
                (day, APPROVAL, board, APPROVAL, now, now))
            conn.commit()
        except Exception:
            try:
                cursor.execute("ROLLBACK")
            except Exception:
                pass
            raise
    return replaced


def remove_approval(board, day):
    """Take back James's approval of this board for `day`; players' rows,
    and his approvals of it on other days, stay. Returns how many rows
    went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM cube_clear_boards WHERE board = %s AND voter_hash = %s AND played_on = %s",
                       (board, APPROVAL, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


def remove_board(board, day):
    """Delete every entry of this board on `day`, approvals too: test boards,
    or junk. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM cube_clear_boards WHERE board = %s AND played_on = %s", (board, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


##### boards: what they add up to #####

def _networks(rows):
    """One row per network (crowd.one_per_network), from players' rows."""
    return crowd.one_per_network([row for row in rows if row[SOURCE] in BOARD_SOURCES], VOTER, PREFIX, UPDATED)


def consensus(rows):
    """What one board's rows (one day's, or all) add up to: board, players
    (networks), why (None when settled by an approval or SERVE_NETWORKS
    players), approved, last_update."""
    approved = any(row[SOURCE] == APPROVAL for row in rows)
    players = len(_networks(rows))
    short = SERVE_NETWORKS - players
    return {
        'board': rows[0][BOARD],
        'rows': _rows(rows[0][BOARD]),
        'players': players,
        'why': None if approved or short <= 0 else f'needs {short} more player{"s" if short != 1 else ""}',
        'approved': approved,
        'last_update': max(row[UPDATED] for row in rows),
    }


def first_seen(rows):
    """The first day this board was a day's puzzle: the earliest James
    approved it for, or that PAST_MIN_NETWORKS networks entered it on. None
    if neither yet."""
    by_day = defaultdict(list)
    for row in rows:
        by_day[row[PLAYED_ON]].append(row)
    for day in sorted(by_day):
        day_rows = by_day[day]
        if any(row[SOURCE] == APPROVAL for row in day_rows) or len(_networks(day_rows)) >= PAST_MIN_NETWORKS:
            return day
    return None


def todays_boards(rows, day):
    """The boards to offer on `day`, and what the admin page shows about it.

    rows -- every cube_clear_boards row (any date) for each board logged on
            `day`.

    Only `day`'s own entries count: James's approval for that day, and the
    players who entered the board then. A past puzzle (first seen before
    `day`: an archive replay, or a tab left open past midnight) is offered
    only if approved for `day`. His approval comes first, then the players'
    boards, most players first, at most TODAYS_BOARDS_MAX.

    Returns (boards, groups): boards is a list of {'rows', 'approved'} for
    the page; groups is every board logged that day with its consensus,
    'first_seen' and 'served', most players first.
    """
    by_board = defaultdict(list)
    for row in rows:
        by_board[row[BOARD]].append(row)

    groups = []
    for board, board_rows in by_board.items():
        on_day = [row for row in board_rows if row[PLAYED_ON] == day]
        if not on_day:
            continue
        result = consensus(on_day)
        seen = first_seen(board_rows)
        result['first_seen'] = seen or min(row[PLAYED_ON] for row in board_rows)
        if _text_board(board) != board:
            # A damaged row (only a hand edit could store one): shown on the
            # admin page to remove, never offered.
            result['why'] = 'not a full board'
        elif seen is not None and seen < day and not result['approved']:
            result['why'] = f"a past puzzle, first seen {seen:%m-%d}"
        result['served'] = False
        groups.append(result)
    groups.sort(key=lambda g: (-g['players'], g['board']))

    ready = [g for g in groups if g['why'] is None]
    offered = [g for g in ready if g['approved']] + [g for g in ready if not g['approved']]
    for g in offered[TODAYS_BOARDS_MAX:]:
        g['why'] = 'past the limit of boards a day'
    boards = []
    for g in offered[:TODAYS_BOARDS_MAX]:
        g['served'] = True
        boards.append({'rows': g['rows'], 'approved': g['approved']})
    return boards, groups


# day -> (expires, boards): what _boards_for last offered, time.monotonic().
_boards_cache = {}
# Bumped by every admin change: a read that started before one is used by
# its own request but not kept, since it may predate the change.
_boards_gen = {'n': 0}
_boards_lock = threading.Lock()


def _forget_boards():
    """After an admin change: the next request reads the boards again."""
    with _boards_lock:
        _boards_gen['n'] += 1
        _boards_cache.clear()


def _boards_for(day):
    """The boards offered for `day`, as the page gets them. From the memo
    while fresh, else read again; never raises. When an entry goes stale,
    the first request pushes it out 15 seconds before reading and the others
    keep the stale boards meanwhile; a failed read keeps them too, and waits
    READ_RETRY_SECONDS to try again (routes/typeshift.py). A failed read
    is kept only if no other request stored a read meanwhile: two can read
    at once (the first lookup of a day, or a read slower than 15 seconds),
    and one's failure must not hide the other's boards."""
    with _boards_lock:
        now = time.monotonic()
        entry = _boards_cache.get(day)
        if entry is not None and now < entry[0]:
            return entry[1]
        if entry is not None:
            entry = _boards_cache[day] = (now + 15, entry[1])
        gen = _boards_gen['n']
    ok = False
    try:
        boards = todays_boards(rows_logged_between(day, day), day)[0]
        expires = time.monotonic() + BOARDS_CACHE_SECONDS
        ok = True
    except Exception as e:
        alerts.alert_throttled('cube_clear_board_read_failed', exc=type(e).__name__, msg=e)
        boards = entry[1] if entry is not None else []
        expires = time.monotonic() + READ_RETRY_SECONDS
    with _boards_lock:
        if _boards_gen['n'] == gen and (ok or _boards_cache.get(day) is entry):
            _boards_cache[day] = (expires, boards)
        for old in [d for d in list(_boards_cache) if abs((d - day).days) > 2]:
            _boards_cache.pop(old, None)
    return boards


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
    if not (serve_dark or CUBE_CLEAR_BOARDS_LIVE):
        return jsonify(boards=[], yesterday=[], day=today.isoformat())
    todays = _boards_for(today)
    yesterdays = _boards_for(today - timedelta(days=1)) if now.hour < YESTERDAY_HOURS else []
    return jsonify(**_reply(today, todays, yesterdays))


def first_paint_reply():
    """The `todays_boards` reply as the last lookups in this process found
    the boards, fresh or not, for the page to draw its offer as it arrives
    (an offer that came later would push the board down, a layout shift);
    None until today's (and, early in the day, yesterday's) have been looked
    up. Never reads the database: the page still asks for the newest."""
    if not CUBE_CLEAR_BOARDS_LIVE:
        return None
    now = _game_now()
    today = now.date()
    todays = _boards_cache.get(today)
    if todays is None:
        return None
    yesterdays = []
    if now.hour < YESTERDAY_HOURS:
        entry = _boards_cache.get(today - timedelta(days=1))
        if entry is None:
            return None
        yesterdays = entry[1]
    return _reply(today, todays[1], yesterdays)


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
    height, columns = _board_from(data)
    source = data.get('source')
    if source not in BOARD_SOURCES:
        raise ValidationError('source must be typed or edited')
    if not cc.is_start(height, columns):
        return jsonify(status='success')
    day = _board_day(data.get('day'))
    board = board_text(height, columns)
    if source == 'edited' and board in {'/'.join(b['rows']) for b in _boards_for(day)}:
        # Changed and then changed back: still the board on offer, which
        # can't vote for itself.
        return jsonify(status='success')
    store_board(day, crowd.player_hash('cube_clear'), crowd.prefix_hash('cube_clear'), board, source)
    return jsonify(status='success')


##### word reports #####

VOTE_ACTIONS = ('reject', 'restore', 'suggest_missing')


def puzzle_tag(height, columns):
    """Which board a vote came from: its rows top first, a colon between
    them (the colon is what makes the admin search look at boards)."""
    return ':'.join(cc.board_rows(height, columns))


def _fits_letters(word, height, columns):
    """Are the word's letters all on the board, as many times as it uses
    them? Blocks junk; the word itself was on a route this board showed."""
    have = Counter(ch for col in columns for ch in col)
    return all(have[ch] >= n for ch, n in Counter(word).items())


def handle_vote(data):
    """A crowd vote posted to /cube_clear. Every reply is the same whether or
    not the vote changed the list (see crowd.py)."""
    action = data.get('action')
    height, start = _board_from(data)
    tag = puzzle_tag(height, start)
    mode = data.get('mode') if data.get('mode') in PAGE_MODES else None

    if action == 'reject':
        word = _word_from(data.get('word'))
        # Only a word the list has and the board's letters allow: anything
        # else is not a result this player could have been shown.
        if _fits_letters(word, height, start) and word in get_lexicon():
            CUBE_CLEAR_CROWD.record_vote(word, 'invalid', tag, mode)
        return jsonify(status='success')

    if action == 'restore':
        # Tapping a hidden word back: takes back this player's ✗, if it
        # counted.
        CUBE_CLEAR_CROWD.retract_vote(_word_from(data.get('word')), 'invalid', tag, mode)
        return jsonify(status='success')

    # suggest_missing: a word the player traced on the board as it stands
    # after the words before it, so it can only be a path on this board.
    columns, _played_words = _after_played(height, start, _played_from(data))
    try:
        word, _after = cc.play(height, columns, data.get('path'))
    except cc.BoardError as e:
        raise ValidationError(str(e))
    if word in get_lexicon():
        return jsonify(status='success', result='already_listed', word=word)
    CUBE_CLEAR_CROWD.record_vote(word, 'missing', tag, mode)
    return jsonify(status='success', result='recorded', word=word)


def handle_action(data, serve_dark=False):
    """A JSON body posted with an `action`: a board to log, today's boards,
    or a crowd vote. `serve_dark` (only /cube_clear_admin/board) offers
    boards even while CUBE_CLEAR_BOARDS_LIVE is off."""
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
def run_cube_clear():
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
        "Cube Clear Answers & Hints Today - Puzzmo Cube Clear Solver",
        "Stuck on Puzzmo's Cube Clear? Enter the board for hints, or the fewest words that clear all 36 "
        "tiles, word by word.",
        "https://www.jamesapplewhite.com/cube_clear"
    )
    log_page_visit(PAGE)
    return render_template(PAGE, schema_data=schema_data, boards_on=CUBE_CLEAR_BOARDS_LIVE,
                           first_reply=first_paint_reply(), post_url=PATH, approve=False, **page_context())


##### admin #####

ADMIN = '/cube_clear_admin'
ADMIN_TABS = ('boards', 'reports', 'invalid', 'added')
# The days the Today's Boards tab shows: the game's today, the two before,
# and tomorrow (approved ahead).
ADMIN_DAYS_BACK = 2


def _back(**message):
    """Back to /cube_clear_admin as the admin left it, with a message."""
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


def _text_board(value):
    """A full starting board from a form or a link (rows joined by '/', any
    case), as stored, or None."""
    if not isinstance(value, str) or len(value) > BOARD_LEN + 10:
        return None
    try:
        height, columns = cc.parse_board(value.split('/'))
    except cc.BoardError:
        return None
    return board_text(height, columns) if cc.is_start(height, columns) else None


def _admin_days():
    """(days, error): the Today's Boards tab, newest day first."""
    today = _game_today()
    first, last = today - timedelta(days=ADMIN_DAYS_BACK), today + timedelta(days=1)
    try:
        rows = rows_logged_between(first, last)
    except Exception as e:
        print(f"Error loading cube clear admin boards: {e}")
        return [], f'{type(e).__name__}: {e}'
    days = []
    day = last
    while day >= first:
        _boards, groups = todays_boards(rows, day)
        for g in groups:
            try:
                plan = known_plan(*cc.parse_board(g['rows']))
            except cc.BoardError:
                plan = None
            g['plan'] = ({'words': plan['words'], 'status': plan['status'],
                          'route': [s['word'] for s in plan['route']]} if plan else None)
        if groups:
            days.append({'day': day, 'groups': groups})
        day -= timedelta(days=1)
    return days, None


@bp.route(ADMIN)
@auth.login_required
def cube_clear_admin():
    """Recent boards to approve, what players have reported, and Cube
    Clear's corrected word list."""
    args = request.args.to_dict()
    args.setdefault('tab', 'boards')
    try:
        view, crowd_error = CUBE_CLEAR_CROWD.admin_view(args, request.path, tabs=ADMIN_TABS), None
    except Exception as e:
        print(f"Error loading cube clear admin word lists: {e}")
        view = CUBE_CLEAR_CROWD.empty_view(ADMIN, args['tab'] if args['tab'] in ADMIN_TABS else 'boards')
        crowd_error = f'{type(e).__name__}: {e}'
    days, load_error = _admin_days()
    return render_template('cube_clear_admin.html', **view,
                           crowd_error=crowd_error, days=days, load_error=load_error,
                           boards_live=CUBE_CLEAR_BOARDS_LIVE, game_today=_game_today(),
                           serve_networks=SERVE_NETWORKS, todays_boards_max=TODAYS_BOARDS_MAX,
                           yesterday_hours=YESTERDAY_HOURS)


@bp.route(ADMIN + '/board', methods=['GET', 'POST'])
@auth.login_required
def cube_clear_admin_board():
    """James's board entry: /cube_clear's own editor and solver, with an
    Approve bar in place of logging. Its JSON posts are solves and today's
    boards; it never logs a board or a vote, so nothing here counts as a
    player. ?board= (from /cube_clear_admin) starts it with that board, and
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
                           approve=True, approve_day=day or _game_today(),
                           preload=_rows(preload) if preload else None, load_error=load_error, **page_context())


def _warm(board):
    """Work out the day's plan with the admin budget, so players get the
    proven route from the memo. Returns the plan."""
    height, columns = cc.parse_board(_rows(board))
    plan, _words, _cols = plan_for(height, columns, [], frozenset(), seconds=ADMIN_SOLVE_SECONDS,
                                   wait=ADMIN_SOLVE_SECONDS, deeper=True)
    return plan


def _plan_note(plan):
    if plan.get('quick'):
        return 'another solve was running, so open the board to work it out'
    if plan['status'] == 'fewest':
        return f"fewest {plan['words']} words, proven"
    if plan['status'] == 'found':
        return f"clears in {plan['words']} words, not proven fewest"
    return 'no full clear found'


@bp.route(ADMIN + '/approve_typed_board', methods=['POST'])
@auth.login_required
def cube_clear_approve_typed_board():
    """Serve this board to players on `played_on`: one James entered on
    /cube_clear_admin/board, or Approve on a player's board. Works out its
    plan too, with the admin budget."""
    day = parse_iso_day(request.form.get('played_on', ''))
    board = _text_board(request.form.get('board', ''))
    if board is None:
        return _back(error='Not a board: check the 36 letters, then approve again')
    if day is None:
        return _back(error='Pick a date')
    try:
        replaced = store_approval(day, board)
    except Exception as e:
        print(f"Error approving cube clear board: {e}")
        return _back(error='Database error')
    _forget_boards()
    instead = ', in place of your earlier board that day' if replaced else ''
    try:
        note = _plan_note(_warm(board))
    except Exception as e:
        print(f"Error working out the approved cube clear board: {e}")
        note = "its route couldn't be worked out"
    return _back(success=f"Approved the board for {day:%m-%d}: it's served now{instead}. Route: {note}")


@bp.route(ADMIN + '/unapprove_board', methods=['POST'])
@auth.login_required
def cube_clear_unapprove_board():
    """Undo James's approval of a board for one day: the players' boards
    decide again, and none of them is touched."""
    board = _text_board(request.form.get('board', ''))
    played_on = request.form.get('played_on', '')
    day = parse_iso_day(played_on) if _DATE.fullmatch(played_on) else None
    if board is None or day is None:
        return _back(error='Not a board')
    try:
        removed = remove_approval(board, day)
    except Exception as e:
        print(f"Error undoing cube clear approval: {e}")
        return _back(error='Database error')
    if not removed:
        return _back(error='That board was not approved that day')
    _forget_boards()
    return _back(success="Approval undone: the players' boards decide again")


@bp.route(ADMIN + '/remove_board', methods=['POST'])
@auth.login_required
def cube_clear_remove_board():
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
        print(f"Error removing cube clear board: {e}")
        return _back(error='Database error')
    _forget_boards()
    return _back(success=f"Removed {removed} entr{'y' if removed == 1 else 'ies'} of that board on {day}")


@bp.route(ADMIN + '/add_word', methods=['POST'])
@auth.login_required
def cube_clear_add_word():
    """Remove a word from Cube Clear's list ('invalid') or add one ('missing')."""
    return crowd.admin_add_word(CUBE_CLEAR_CROWD, _back)


@bp.route(ADMIN + '/remove_word', methods=['POST'])
@auth.login_required
def cube_clear_remove_word():
    """Undo an entry in either list, and reset that word's votes."""
    return crowd.admin_undo_word(CUBE_CLEAR_CROWD, _back)
