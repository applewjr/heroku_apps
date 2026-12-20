"""Waffle: the /waffle page and its solves, today's boards, players' "not
it" marks, and /waffle_admin.

The solver (functions/waffle.py) finds the six words from the board's
letters and colors, using the site's five-letter list and ENABLE, and the
fewest swaps that put them in place. Nothing is fetched at runtime: the
solver never contacts the game.

The game's day. Waffle serves everyone a new daily puzzle at midnight GMT
by default (4 PM Pacific), and a setting in the game moves a player to
their own local midnight. The server can't tell which a player uses, so a
board a player logs counts for each day they could be on
(functions/waffle.py candidate_days: the UTC date, London's, the player's
own): `played_on` is the UTC date and `other_on` the other day, if any.
Each day then gets one board (assign_days): James's approval, else the
board the most networks logged while that day was one they could be on.
The page offers the boards of the days the player could be on, each with
its number, so they tap the one on their screen.

Today's boards. Only a starting board is logged (one the answer is exactly
10 swaps from, as every daily Waffle starts); a board from partway through
a game is solved but never logged. A board is its 21 letters and 21 colors.

Answers. The solver's grid, unless James approved one for the board; a
board partway through a game gets the answer of an offered board with the
same 21 letters, when it fits. A player who taps "Didn't match the game?"
marks that grid "not it"; a grid enough networks marked so goes last for
later players. Players are never told how many it takes.
"""

import hashlib
import json
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from data import df, word_pop, words
from extensions import (INTERACTIVE_LIMITS, auth, db_cursor, limiter, log_page_visit, log_solve,
                        pst_now_str)
from functions import waffle as wf
from helpers import ISO_DATE as _DATE
from helpers import ValidationError, json_object, make_schema_data, parse_iso_day, parse_played_on
from monitoring import alerts

bp = Blueprint('waffle', __name__)

PAGE = 'waffle.html'
PATH = '/waffle'
GAME = 'waffle'


def _utc_now():
    """Now, in UTC. A name of this module's own, so tests can set the clock."""
    return datetime.now(timezone.utc)


def _game_today():
    """The game's default day: the UTC date."""
    return _utc_now().date()


def puzzle_label(day):
    """'Waffle #1794, Sunday, December 20'."""
    return f"Waffle #{wf.puzzle_number(day)}, {day:%A}, {day:%B} {day.day}"


##### the word data #####

# A module memo, not SimpleCache (which pickles a copy on every read).
_static = {'lex': None, 'failed_at': 0.0}
_load_lock = threading.Lock()
# After a failed build, wait this long before trying again.
LOAD_RETRY_SECONDS = 300


def get_lexicon():
    """The solver's words (functions/waffle.py Lexicon): the five-letter
    list behind /wordle, then the rest of ENABLE's five-letter words, built
    once per process from lists already in memory (about 1 MB). None if it
    won't build."""
    if _static['lex'] is not None:
        return _static['lex']
    with _load_lock:
        if _static['lex'] is None and time.time() - _static['failed_at'] > LOAD_RETRY_SECONDS:
            try:
                _static['lex'] = wf.build_lexicon(zip(df['word'], df['popularity_score']), words, word_pop)
            except Exception as e:
                _static['failed_at'] = time.time()
                alerts.alert_throttled('waffle_data_failed', sev='crit', exc=type(e).__name__, msg=e)
    return _static['lex']


def page_context():
    """What the page template needs besides the SEO blob. Rendering the page
    never touches the database."""
    return {'data_ok': get_lexicon() is not None, 'puzzle_zero': wf.PUZZLE_ZERO.isoformat(),
            'max_marks': MAX_MARKS, 'start_swaps': wf.START_SWAPS, 'max_swaps': wf.MAX_SWAPS}


_versions = {}


def solver_version():
    """A short code for the solver as it stands (the engine's code and its
    words, each with its list and popularity), stored with each first pass.
    None if the words won't load."""
    lex = get_lexicon()
    if lex is None:
        return None
    if 'v' not in _versions:
        h = hashlib.sha1()
        with open(wf.__file__, 'rb') as fh:
            h.update(fh.read())
        for word in lex.words:
            tier, zipf = lex.info[word]
            h.update(f'{word}:{tier}:{zipf:.4f}\n'.encode())
        _versions['v'] = h.hexdigest()[:8]
    return _versions['v']


##### the page's requests #####

# "Not it" marks one board's row keeps: one per grid the player passed.
MAX_MARKS = 10


def _board_from(data):
    """(letters, colors) from a body, checked; ValidationError if not."""
    try:
        return wf.parse_board(data.get('letters'), data.get('colors'))
    except wf.BoardError as e:
        raise ValidationError(str(e))


def _is_grid(value):
    return isinstance(value, str) and len(value) == wf.SIZE and all('A' <= ch <= 'Z' for ch in value)


def _marks_from(data):
    """The grids a player marked "not it": a list of 21-letter strings, at
    most MAX_MARKS. ValidationError if not."""
    raw = data.get('marks')
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_MARKS or not all(_is_grid(g) for g in raw):
        raise ValidationError(f'marks must be a list of at most {MAX_MARKS} grids')
    return list(dict.fromkeys(raw))


def _local_day(data):
    """The player's own date, or None if it's missing or can't be today
    anywhere (a wrong clock). ValidationError if it isn't a date."""
    if data.get('played_on') is None:
        return None
    return parse_played_on(data.get('played_on'), _game_today())


# Solves, remembered so the many players of one board share them. A solve
# is about 1 ms, so no lock: the memo saves the work for repeat requests.
SOLVE_MEMO = 32
_solves = OrderedDict()
_solves_lock = threading.Lock()


def _solve(letters, colors, start=False):
    """functions/waffle.py solve() for the board, from the memo if there."""
    key = (letters, colors, bool(start))
    with _solves_lock:
        if key in _solves:
            _solves.move_to_end(key)
            return _solves[key]
    result = wf.solve(get_lexicon(), letters, colors, start=start)
    with _solves_lock:
        _solves[key] = result
        while len(_solves) > SOLVE_MEMO:
            _solves.popitem(last=False)
    return result


def _forget_solves():
    with _solves_lock:
        _solves.clear()


def _public(info, checked=False):
    return {'letters': info['letters'], 'words': info['words'], 'swaps': info['swaps'], 'checked': checked}


def arrange(lex, letters, colors, grids, first=None, checked=False, refused=()):
    """The grids in the order the page shows them: `first` (a known answer
    that fits the board) at the front, grids players marked "not it" at the
    back, at most GRIDS_SHOWN."""
    out = [g for g in grids if g['letters'] != first and g['letters'] not in refused]
    out += [g for g in grids if g['letters'] != first and g['letters'] in refused]
    if first is not None:
        info = next((g for g in grids if g['letters'] == first), None)
        if info is None:
            info = wf.grid_info(lex, letters, colors, first)
        out.insert(0, info)
    return [_public(g, checked and g['letters'] == first) for g in out[:wf.GRIDS_SHOWN]]


def _carried_answer(letters, colors, key):
    """(grid, checked) for a board partway through a game: the known answer
    of an offered board with the same 21 letters (James's, else its solver
    grid not marked "not it"), if it fits this board's colors; else None."""
    same = sorted(letters)
    for offer in _assignment().values():
        if offer['board'] == key or sorted(offer['letters']) != same:
            continue
        settled = answers_for(offer['board'])
        grid, checked = settled['checked'], settled['checked'] is not None
        if grid is None:
            result = _solve(offer['letters'], offer['colors'], True)
            tops = [g for g in result['grids'] if g['letters'] not in settled['refused']]
            grid = tops[0]['letters'] if tops else None
        if grid is not None and wf.colors_ok(letters, colors, grid):
            return grid, checked
    return None


def solve_request(data, live):
    """The JSON the page renders: functions/waffle.py solve() for the board,
    with what James and other players have settled about it when `live`.
    {'status', 'grids': [{'letters', 'words', 'swaps', 'checked'}], 'start'}"""
    letters, colors = _board_from(data)
    start = data.get('start') is True
    lex = get_lexicon()
    if lex is None:
        return jsonify(error='The solver is unavailable right now. Please try again in a few minutes.'), 503
    result = _solve(letters, colors, start)
    first, checked, refused = None, False, set()
    if live:
        key = wf.board_key(letters, colors)
        settled = answers_for(key)
        first, checked, refused = settled['checked'], settled['checked'] is not None, settled['refused']
        if first is None:
            carried = _carried_answer(letters, colors, key)
            # James's answer always goes first; another board's solver grid
            # doesn't, once this board's players turned it down.
            if carried is not None and (carried[1] or carried[0] not in refused):
                first, checked = carried
    grids = arrange(lex, letters, colors, result['grids'], first, checked, refused)
    status = 'ok' if grids else result['status']
    return jsonify(status=status, grids=grids,
                   start=bool(grids) and len(grids[0]['swaps']) == wf.START_SWAPS)


##### boards: shape and storage #####

# A board is served for a day once this many players (one per network) logged
# it while that day was one they could be on. Players are never told.
SERVE_NETWORKS = 2
# Rows one player can add on one (UTC) date: a few typo fixes.
BOARDS_PER_PLAYER_PER_DAY = 10
# 'typed' = entered by the player; 'edited' = loaded from today's boards,
# then changed. A board loaded and left as it is is never logged.
BOARD_SOURCES = ('typed', 'edited')
# A loaded board's row carries the player's marks only: it never counts
# toward serving its board.
LOADED = 'loaded'
# A grid goes last for later players once this many networks marked it
# "not it" (and James never approved it).
CONFIRM_NETWORKS = 3
# Live on /waffle from launch. False keeps logging boards and marks but offers
# none and serves no answers (except on /waffle_admin/board).
WAFFLE_BOARDS_LIVE = True
# James's approval: a row of its own, with this as its source and its voter
# hash (a real one is 32 hex characters). One a date. Never a player.
APPROVAL = 'admin'
# How long the day assignment, or a board's answers, are reused before
# they're read again. One gunicorn worker, so these memos are the only copies.
BOARDS_CACHE_SECONDS = 60
ANSWERS_CACHE_SECONDS = 60
ANSWERS_CACHE_MAX = 500
# After a failed read, how long before trying again.
READ_RETRY_SECONDS = 300
# How long a write waits for another of the same voter's to finish.
LOCK_SECONDS = 3
# The rows the day assignment reads: UTC today and these days around it.
WINDOW_BACK, WINDOW_AHEAD = 3, 2

# The columns every read of waffle_boards returns, in this order.
_COLUMNS = ('board, source, voter_hash, played_on, other_on, updated_at, prefix_hash, marks, answer, '
            'solver_top, solver_version')
(BOARD, SOURCE, VOTER, PLAYED_ON, OTHER_ON, UPDATED, PREFIX, MARKS, ANSWER, TOP, VERSION) = range(11)


def _fetch(sql, params):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def rows_with_board(key):
    """Every row for one board, any date."""
    return _fetch(f"SELECT {_COLUMNS} FROM waffle_boards WHERE board = %s", (key,))


def rows_logged_between(first, last):
    """Every row with a (UTC) date between these days."""
    return _fetch(f"SELECT {_COLUMNS} FROM waffle_boards WHERE played_on BETWEEN %s AND %s", (first, last))


def approved_rows(limit):
    """James's newest approvals, newest first."""
    return _fetch(
        f"SELECT {_COLUMNS} FROM waffle_boards WHERE source = %s ORDER BY updated_at DESC LIMIT %s",
        (APPROVAL, limit))


@contextmanager
def _one_at_a_time(cursor, voter, day):
    """Hold a database lock on one voter's rows for one date, so two of their
    requests can't both count the same rows and then both insert
    (routes/connections.py). Raises if another request keeps it
    LOCK_SECONDS."""
    name = f'{GAME}:{voter}:{day}'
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


def _under_cap(cursor, voter, day, key):
    cursor.execute(
        "SELECT COUNT(*) FROM waffle_boards WHERE voter_hash = %s AND played_on = %s AND board <> %s",
        (voter, day, key))
    return cursor.fetchone()[0] < BOARDS_PER_PLAYER_PER_DAY


def store_board(day, other, voter, prefix, key, source):
    """Log one player's board, replacing their earlier entry of it that date
    (their marks on it stay). Inline, not on the write-behind queue: a
    missing table there would drop the rest of its batch. Best-effort."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor), _one_at_a_time(cursor, voter, day):
            if not _under_cap(cursor, voter, day, key):
                return
            cursor.execute(
                """INSERT INTO waffle_boards (played_on, other_on, voter_hash, prefix_hash, board, source,
                       created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE other_on = new.other_on, source = new.source,
                       prefix_hash = new.prefix_hash, updated_at = new.updated_at""",
                (day, other, voter, prefix, key, source, now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('waffle_board_log_failed', exc=type(e).__name__, msg=e)


def store_marks(day, other, voter, prefix, key, marks):
    """Keep one player's "not it" marks on a board (a JSON list of grids), in
    place of their earlier ones. A board they haven't logged gets a 'loaded'
    row, which carries marks and never counts toward serving the board; a
    logged one keeps its source. Best-effort."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor), _one_at_a_time(cursor, voter, day):
            if not _under_cap(cursor, voter, day, key):
                return
            cursor.execute(
                """INSERT INTO waffle_boards (played_on, other_on, voter_hash, prefix_hash, board, source, marks,
                       created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE marks = new.marks, prefix_hash = new.prefix_hash,
                       updated_at = new.updated_at""",
                (day, other, voter, prefix, key, LOADED, marks, now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('waffle_board_log_failed', exc=type(e).__name__, msg=e)


def store_approval(day, key, answer, top, version):
    """Approve this board for `day`, with James's answer grid (or None for
    the board alone). One board a date: this takes the place of his approval
    of any other board that date. The first pass stays from the board's first
    approval. Both writes happen or neither. Returns how many other boards'
    approvals it replaced. Raises: the admin page says whether it worked."""
    now = pst_now_str()
    with db_cursor() as (conn, cursor), _one_at_a_time(cursor, APPROVAL, day):
        # The Heroku pool runs with autocommit on (config.py), so the two
        # writes need a transaction of their own to be one change.
        cursor.execute("START TRANSACTION")
        try:
            cursor.execute("DELETE FROM waffle_boards WHERE voter_hash = %s AND played_on = %s AND board <> %s",
                           (APPROVAL, day, key))
            replaced = cursor.rowcount
            cursor.execute(
                """INSERT INTO waffle_boards (played_on, voter_hash, board, source, answer, solver_top,
                       solver_version, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE answer = new.answer,
                       solver_top = COALESCE(waffle_boards.solver_top, new.solver_top),
                       solver_version = COALESCE(waffle_boards.solver_version, new.solver_version),
                       updated_at = new.updated_at""",
                (day, APPROVAL, key, APPROVAL, answer, top, version, now, now))
            conn.commit()
        except Exception:
            try:
                cursor.execute("ROLLBACK")
            except Exception:
                pass
            raise
    return replaced


def remove_approval(key):
    """Take back James's approvals of this board, every date; players' rows
    stay. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM waffle_boards WHERE board = %s AND voter_hash = %s", (key, APPROVAL))
        removed = cursor.rowcount
        conn.commit()
    return removed


def remove_board(key, day):
    """Delete every entry of this board that counts for `day` (its UTC
    date, or its other day), approvals too: test boards, or junk. Returns
    how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM waffle_boards WHERE board = %s AND (played_on = %s OR other_on = %s)",
                       (key, day, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


##### boards: what they add up to #####

def _networks(rows, sources=BOARD_SOURCES):
    """One row per network (crowd.one_per_network), from rows of `sources`."""
    return crowd.one_per_network([row for row in rows if row[SOURCE] in sources], VOTER, PREFIX, UPDATED)


def row_days(row):
    """The days a row's board could be: its date, and its other day."""
    return {row[PLAYED_ON]} | ({row[OTHER_ON]} if row[OTHER_ON] is not None else set())


def day_counts(rows):
    """{(board, day): (networks, pinned)} from players' rows: how many
    networks logged the board while `day` was one they could be on, and how
    many of those could only have been on `day`."""
    by_board = defaultdict(list)
    for row in rows:
        if row[SOURCE] in BOARD_SOURCES:
            by_board[row[BOARD]].append(row)
    out = {}
    for key, board_rows in by_board.items():
        for day in set().union(*(row_days(row) for row in board_rows)):
            nets = _networks([row for row in board_rows if day in row_days(row)])
            out[(key, day)] = (len(nets), sum(1 for row in nets.values() if row[OTHER_ON] is None))
    return out


def _approvals(rows):
    """{day: board} for James's approvals among `rows`, the newest a date."""
    newest = {}
    for row in rows:
        if row[SOURCE] == APPROVAL:
            mine = newest.get(row[PLAYED_ON])
            if mine is None or row[UPDATED] > mine[UPDATED]:
                newest[row[PLAYED_ON]] = row
    return {day: row[BOARD] for day, row in newest.items()}


def _offer(key, day, approved):
    letters, colors = wf.split_key(key)
    return {'board': key, 'letters': letters, 'colors': colors, 'day': day.isoformat(),
            'number': wf.puzzle_number(day), 'label': puzzle_label(day), 'approved': approved}


def assign(rows):
    """({day: offer}, counts): the board each day gets (functions/waffle.py
    assign_days), as the page's offers, and day_counts for the admin."""
    counts = day_counts(rows)
    assigned = wf.assign_days(counts, _approvals(rows), SERVE_NETWORKS)
    offers = {}
    for day, (key, _n, approved) in assigned.items():
        try:
            offers[day] = _offer(key, day, approved)
        except wf.BoardError:
            continue
    return offers, counts


# today -> (expires, {day: offer}): what _assignment last read, time.monotonic().
_boards_cache = {}
# Bumped by every admin change: a read that started before one is used by its
# own request but not kept.
_boards_gen = {'n': 0}
_boards_lock = threading.Lock()


def _forget_boards():
    """After an admin change: the next request reads boards and answers
    again, and solves again."""
    with _boards_lock:
        _boards_gen['n'] += 1
        _boards_cache.clear()
        _answers_cache.clear()
    _forget_solves()


def _assignment():
    """{day: offer} for the days around UTC today, as the page gets them:
    from the memo while fresh, else read again; never raises (stale boards
    are kept through a failed read, and read again after
    READ_RETRY_SECONDS)."""
    today = _game_today()
    with _boards_lock:
        now = time.monotonic()
        entry = _boards_cache.get(today)
        if entry is not None and now < entry[0]:
            return entry[1]
        if entry is not None:
            entry = _boards_cache[today] = (now + 15, entry[1])
        gen = _boards_gen['n']
    ok = False
    try:
        rows = rows_logged_between(today - timedelta(days=WINDOW_BACK), today + timedelta(days=WINDOW_AHEAD))
        offers = assign(rows)[0]
        expires = time.monotonic() + BOARDS_CACHE_SECONDS
        ok = True
    except Exception as e:
        alerts.alert_throttled('waffle_board_read_failed', exc=type(e).__name__, msg=e)
        offers = entry[1] if entry is not None else {}
        expires = time.monotonic() + READ_RETRY_SECONDS
    with _boards_lock:
        if _boards_gen['n'] == gen and (ok or _boards_cache.get(today) is entry):
            _boards_cache[today] = (expires, offers)
        for old in [d for d in list(_boards_cache) if d != today]:
            _boards_cache.pop(old, None)
    return offers


def offers_for(days, assignment):
    """The offers for these days, the UTC date's first, then newest first,
    each board once."""
    today = _game_today()
    out, seen = [], set()
    for day in sorted(days, key=lambda d: (d != today, -d.toordinal())):
        offer = assignment.get(day)
        if offer is not None and offer['board'] not in seen:
            seen.add(offer['board'])
            out.append(offer)
    return out


def first_paint_boards():
    """{date: offer} for UTC today and the days either side, from what a
    lookup in this process found, for the page to draw its offer as it
    arrives; None if there are none. Never reads the database: the page
    still asks for the newest."""
    if not WAFFLE_BOARDS_LIVE:
        return None
    today = _game_today()
    with _boards_lock:
        entry = _boards_cache.get(today)
    if entry is None:
        return None
    days = {day.isoformat(): offer for day, offer in entry[1].items() if abs((day - today).days) <= 1}
    return days or None


def todays_reply(data, serve_dark=False):
    """The `todays_boards` action: the boards of the days the player could
    be on."""
    days = wf.candidate_days(_utc_now(), _local_day(data))
    if not (serve_dark or WAFFLE_BOARDS_LIVE):
        return jsonify(boards=[], days=[d.isoformat() for d in days])
    return jsonify(boards=offers_for(days, _assignment()), days=[d.isoformat() for d in days])


def _is_starting(letters, colors):
    """Whether some grid that fits the board is exactly 10 swaps away, as
    every daily Waffle starts."""
    result = _solve(letters, colors)
    return any(len(g['swaps']) == wf.START_SWAPS for g in result['grids'])


def _days_for_row(data):
    """(played_on, other_on) for a row logged now: the UTC date, and the
    other day the player could be on, or None."""
    now = _utc_now()
    today = now.date()
    days = wf.candidate_days(now, _local_day(data))
    return today, next((d for d in days if d != today), None)


def log_board(data):
    """A board a player uses, sent once per version of it. Only a starting
    board is kept. Always the same reply, stored or not."""
    letters, colors = _board_from(data)
    source = data.get('source')
    if source not in BOARD_SOURCES:
        raise ValidationError('source must be typed or edited')
    day, other = _days_for_row(data)
    if get_lexicon() is None or not _is_starting(letters, colors):
        return jsonify(status='success')
    key = wf.board_key(letters, colors)
    if source == 'edited' and key in [o['board'] for o in _assignment().values()]:
        # Changed and then changed back: still a board on offer, which can't
        # vote for itself.
        return jsonify(status='success')
    store_board(day, other, crowd.player_hash(GAME), crowd.prefix_hash(GAME), key, source)
    return jsonify(status='success')


def save_marks(data):
    """A player's "not it" marks on a board, all of them, each time they
    change. Always the same reply, stored or not."""
    letters, colors = _board_from(data)
    marks = _marks_from(data)
    day, other = _days_for_row(data)
    store_marks(day, other, crowd.player_hash(GAME), crowd.prefix_hash(GAME), wf.board_key(letters, colors),
                json.dumps(marks, separators=(',', ':')))
    return jsonify(status='success')


##### answers: James's, and what players' marks add up to #####

def _parse_marks(text):
    """The grids in a row's marks; [] if it has none or they're damaged."""
    try:
        raw = json.loads(text) if text else []
        return [g for g in raw if _is_grid(g)] if isinstance(raw, list) else []
    except (ValueError, TypeError):
        return []


def not_it_counts(rows):
    """{grid: networks that marked it "not it"} from one board's rows: each
    network's latest row, approvals left out."""
    counts = Counter()
    for row in _networks(rows, BOARD_SOURCES + (LOADED,)).values():
        for grid in set(_parse_marks(row[MARKS])):
            counts[grid] += 1
    return counts


def crowd_answers(rows, key):
    """What one board's rows (any date) settle: {'checked': James's newest
    answer grid, if it fits the board, else None; 'refused': grids
    CONFIRM_NETWORKS networks marked "not it"}."""
    letters, colors = wf.split_key(key)
    approvals = [row for row in rows if row[SOURCE] == APPROVAL and row[ANSWER]]
    checked = None
    if approvals:
        grid = max(approvals, key=lambda row: row[UPDATED])[ANSWER]
        if wf.colors_ok(letters, colors, grid):
            checked = grid
    refused = {g for g, n in not_it_counts(rows).items() if n >= CONFIRM_NETWORKS and g != checked}
    return {'checked': checked, 'refused': refused}


# board -> (expires, answers): what answers_for last read.
_answers_cache = {}


def answers_for(key):
    """crowd_answers for one board, from the memo while fresh; never raises
    (routes/connections.py answers_for)."""
    with _boards_lock:
        now = time.monotonic()
        entry = _answers_cache.get(key)
        if entry is not None and now < entry[0]:
            return entry[1]
        gen = _boards_gen['n']
    ok = False
    try:
        value = crowd_answers(rows_with_board(key), key)
        expires = time.monotonic() + ANSWERS_CACHE_SECONDS
        ok = True
    except Exception as e:
        alerts.alert_throttled('waffle_board_read_failed', exc=type(e).__name__, msg=e)
        value = entry[1] if entry is not None else {'checked': None, 'refused': set()}
        expires = time.monotonic() + READ_RETRY_SECONDS
    with _boards_lock:
        if _boards_gen['n'] == gen and (ok or _answers_cache.get(key) is entry):
            if len(_answers_cache) >= ANSWERS_CACHE_MAX:
                expired = [k for k, (until, _v) in list(_answers_cache.items()) if until < now]
                for old in expired or list(_answers_cache):
                    _answers_cache.pop(old, None)
            _answers_cache[key] = (expires, value)
    return value


##### the page #####

def handle_action(data, serve_dark=False):
    """A JSON body posted with an `action`: a board to log, a player's marks,
    or today's boards. `serve_dark` (only /waffle_admin/board) offers boards
    even while WAFFLE_BOARDS_LIVE is off."""
    action = data.get('action')
    if action == 'log_board':
        return log_board(data)
    if action == 'marks':
        return save_marks(data)
    if action == 'todays_boards':
        return todays_reply(data, serve_dark)
    raise ValidationError('unknown action')


TITLE = "Waffle Answers & Hints Today - Daily Waffle Solver"
DESCRIPTION = ("Stuck on today's Waffle? Load or type the board for hints word by word, or the answer "
               "grid and the 10 swaps that solve it, one at a time.")


@bp.route(PATH, methods=['GET', 'POST'])
@limiter.limit(INTERACTIVE_LIMITS)
def run_waffle():
    """The page, a solve, or an `action` (a board to log, marks, today's
    boards)."""
    if request.method == 'POST':
        data = json_object()
        if 'action' in data:
            return handle_action(data)
        response = solve_request(data, WAFFLE_BOARDS_LIVE)
        log_solve(PAGE, data)
        return response
    schema_data = make_schema_data(TITLE, DESCRIPTION, "https://www.jamesapplewhite.com/waffle")
    log_page_visit(PAGE)
    # The default day's boards go in the HTML itself (search engines read
    # the number there); the page adds the player's own day's as it arrives.
    first_boards = first_paint_boards()
    now = _utc_now()
    todays = offers_for(wf.candidate_days(now), {date.fromisoformat(d): o for d, o in (first_boards or {}).items()})
    return render_template(PAGE, schema_data=schema_data, title=TITLE, description=DESCRIPTION,
                           boards_on=WAFFLE_BOARDS_LIVE, first_boards=first_boards, todays_boards=todays,
                           today_label=puzzle_label(now.date()), post_url=PATH, approve=False, **page_context())


##### admin #####

ADMIN = '/waffle_admin'
ADMIN_TABS = ('boards', 'accuracy')
# The dates the Boards tab shows: UTC today, the two before, and tomorrow.
ADMIN_DAYS_BACK = 2
# The Accuracy tab's window.
ACCURACY_DAYS = 60


def _back(**message):
    """Back to /waffle_admin as the admin left it, with a message."""
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


def _is_key(value):
    try:
        wf.split_key(value)
        return True
    except wf.BoardError:
        return False


def _first_pass(letters, colors):
    """The solver's own top grid for a board (nothing settled), or None."""
    if get_lexicon() is None:
        return None
    result = _solve(letters, colors)
    return result['grids'][0]['letters'] if result['grids'] else None


def _picture(key):
    """A board as five rows for the admin page: [[(letter, color)]], holes
    as None."""
    letters, colors = wf.split_key(key)
    rows = [[None] * 5 for _ in range(5)]
    for t, (r, c) in enumerate(wf.SQUARES):
        rows[r][c] = (letters[t], colors[t])
    return rows


def _admin_days():
    """(days, error): the Boards tab, newest date first. Each day lists every
    board some player could have been on that day, with its networks for
    the day, and which board the day got."""
    today = _game_today()
    first, last = today - timedelta(days=ADMIN_DAYS_BACK), today + timedelta(days=1)
    try:
        rows = rows_logged_between(first - timedelta(days=1), last + timedelta(days=1))
    except Exception as e:
        print(f"Error loading Waffle admin boards: {e}")
        return [], f'{type(e).__name__}: {e}'
    offers, counts = assign(rows)
    approvals = _approvals(rows)
    by_board = defaultdict(list)
    for row in rows:
        by_board[row[BOARD]].append(row)
    served_day = {offer['board']: d for d, offer in offers.items()}
    days = []
    day = last
    while day >= first:
        # Each player's newest board that day; their earlier tries fold away.
        newest = {}
        for row in rows:
            if day in row_days(row) and row[SOURCE] in BOARD_SOURCES + (LOADED,):
                mine = newest.get(row[VOTER])
                if mine is None or row[UPDATED] > mine[UPDATED]:
                    newest[row[VOTER]] = row
        newest_keys = {row[BOARD] for row in newest.values()}
        groups = []
        for key, board_rows in by_board.items():
            on_day = [row for row in board_rows if day in row_days(row)]
            if not on_day:
                continue
            try:
                letters, colors = wf.split_key(key)
            except wf.BoardError:
                continue
            networks, pinned = counts.get((key, day), (0, 0))
            approved = approvals.get(day) == key
            served = offers.get(day, {}).get('board') == key
            why = None
            if served:
                pass
            elif key in served_day:
                why = f"served on {served_day[key]:%m-%d}"
            elif not any(row[SOURCE] in BOARD_SOURCES for row in on_day):
                why = 'only marks so far'
            elif networks < SERVE_NETWORKS:
                short = SERVE_NETWORKS - networks
                why = f'needs {short} more player{"s" if short != 1 else ""}'
            else:
                why = 'another board has more players this day'
            known = crowd_answers(board_rows, key)
            top = None
            try:
                top = _first_pass(letters, colors)
            except Exception as e:
                print(f"Error solving a Waffle board for the admin: {type(e).__name__}: {e}")
            groups.append({
                'board': key, 'picture': _picture(key), 'networks': networks, 'pinned': pinned,
                'approved': approved, 'served': served, 'why': why,
                'answer': wf.words_of(known['checked']) if known['checked'] else None,
                'first_pass': wf.words_of(top) if top else None,
                'not_it': [(wf.words_of(g), n) for g, n in not_it_counts(board_rows).most_common()],
                'earlier': not (approved or served or key in newest_keys),
                'last_update': max(row[UPDATED] for row in on_day),
            })
        groups.sort(key=lambda g: (not g['served'], not g['approved'], -g['networks'], g['board']))
        if groups:
            days.append({'day': day, 'label': puzzle_label(day),
                         'groups': [g for g in groups if not g['earlier']],
                         'earlier': [g for g in groups if g['earlier']]})
        day -= timedelta(days=1)
    return days, None


def _accuracy():
    """(boards, totals, error): each board James answered for a date in the
    last ACCURACY_DAYS, against the solver's first pass from just before he
    first answered it, and which of the solver's coloring rules give the
    board's colors from his answer."""
    since = _game_today() - timedelta(days=ACCURACY_DAYS)
    try:
        rows = approved_rows(1000)
    except Exception as e:
        print(f"Error loading Waffle approvals: {e}")
        return [], None, f'{type(e).__name__}: {e}'
    by_board = defaultdict(list)
    for row in rows:
        by_board[row[BOARD]].append(row)
    boards = []
    totals = {'right': [0, 0], 'variants': Counter()}
    for key, key_rows in by_board.items():
        day = max(row[PLAYED_ON] for row in key_rows)
        answered = [row for row in key_rows if row[ANSWER]]
        if day < since or not answered:
            continue
        try:
            letters, colors = wf.split_key(key)
        except wf.BoardError:
            continue
        answer = max(answered, key=lambda row: row[UPDATED])[ANSWER]
        if not wf.colors_ok(letters, colors, answer):
            continue
        entry = {'day': day, 'answer': wf.words_of(answer), 'top': None, 'right': None, 'version': None,
                 'variants': [v for v in wf.VARIANTS if wf.color_board(letters, answer, v) == colors]}
        for v in entry['variants']:
            totals['variants'][v] += 1
        firsts = [row for row in key_rows if row[TOP]]
        if firsts:
            first = min(firsts, key=lambda row: row[UPDATED])
            entry['top'] = wf.words_of(first[TOP]) if _is_grid(first[TOP]) else None
            entry['right'] = first[TOP] == answer
            entry['version'] = first[VERSION]
            totals['right'][0] += entry['right']
            totals['right'][1] += 1
        boards.append(entry)
    boards.sort(key=lambda b: b['day'], reverse=True)
    totals['answered'] = len(boards)
    return boards, totals, None


@bp.route(ADMIN)
@auth.login_required
def waffle_admin():
    """Recent boards to approve and answer, and how the solver did."""
    tab = request.args.get('tab', 'boards')
    if tab not in ADMIN_TABS:
        tab = 'boards'
    days, load_error = [], None
    accuracy, totals, accuracy_error = [], None, None
    if tab == 'boards':
        days, load_error = _admin_days()
    else:
        accuracy, totals, accuracy_error = _accuracy()
    return render_template('waffle_admin.html', active_tab=tab, keep={'tab': tab},
                           days=days, load_error=load_error, accuracy=accuracy, totals=totals,
                           accuracy_error=accuracy_error, data_ok=page_context()['data_ok'],
                           boards_live=WAFFLE_BOARDS_LIVE, game_today=_game_today(),
                           serve_networks=SERVE_NETWORKS, confirm_networks=CONFIRM_NETWORKS,
                           accuracy_days=ACCURACY_DAYS, variants=wf.VARIANTS)


def editor_board(key, day=None):
    """What /waffle_admin/board opens with when James clicks a board on the
    Boards tab, or None if no row has it: {'letters', 'colors', 'grid' (his
    answer, or None), 'note'}."""
    every = rows_with_board(key)
    if not every:
        return None
    letters, colors = wf.split_key(key)
    known = crowd_answers(every, key)
    if known['checked'] is not None:
        saved = max(row[UPDATED] for row in every if row[SOURCE] == APPROVAL and row[ANSWER])
        return {'letters': letters, 'colors': colors, 'grid': known['checked'],
                'note': f"your answer from {saved:%m-%d %H:%M}"}
    rows = [row for row in every if day is None or day in row_days(row)] or every
    newest = max(rows, key=lambda row: row[UPDATED])
    return {'letters': letters, 'colors': colors, 'grid': None,
            'note': f"the board from {newest[UPDATED]:%m-%d %H:%M}"}


@bp.route(ADMIN + '/board', methods=['GET', 'POST'])
@auth.login_required
def waffle_admin_board():
    """James's board entry: /waffle's own editor and solver, with an Approve
    bar in place of logging. Its JSON posts are solves and today's boards; it
    never logs a board or a mark, so nothing here counts as a player. ?board=
    (from the Boards tab) starts it with that board, and ?day= is the Approve
    date."""
    if request.method == 'POST':
        data = json_object()
        if 'action' in data:
            if data.get('action') != 'todays_boards':
                raise ValidationError('only todays_boards here')
            return handle_action(data, serve_dark=True)
        return solve_request(data, True)
    preload, load_error = None, None
    key = request.args.get('board', '')
    day = parse_iso_day(request.args.get('day', ''))
    if key and not _is_key(key):
        load_error = "Not a board: open one from the Boards tab"
    elif key:
        try:
            preload = editor_board(key, day)
        except Exception as e:
            print(f"Error loading a Waffle board for the editor: {e}")
            load_error = "Couldn't read the boards"
        if preload is None and load_error is None:
            load_error = 'No board like that has been logged'
    return render_template(PAGE, schema_data=None, title=TITLE, description=DESCRIPTION, boards_on=True,
                           post_url=ADMIN + '/board', approve=True, approve_day=day or _game_today(),
                           preload=preload, load_error=load_error, first_boards=None, todays_boards=[],
                           today_label=None, **page_context())


def _answered_before(key):
    """Whether James has answered this board before, for any date: a first
    pass now would come after the solver saw his answer. True if the rows
    can't be read."""
    try:
        return any(row[SOURCE] == APPROVAL and row[ANSWER] for row in rows_with_board(key))
    except Exception as e:
        print(f"Error reading a Waffle board's approvals: {e}")
        return True


@bp.route(ADMIN + '/approve_typed_board', methods=['POST'])
@auth.login_required
def waffle_approve_typed_board():
    """Serve a board James entered on /waffle_admin/board for `played_on`,
    with his answer grid if he picked one (21 letters that fit the board).
    With his first answer to a board, the solver's own first pass on it is
    kept, for the Accuracy tab."""
    day = parse_iso_day(request.form.get('played_on', ''))
    try:
        letters, colors = wf.parse_board(request.form.get('letters', ''), request.form.get('colors', ''))
    except wf.BoardError:
        return _back(error='Not a board: check the 21 letters and their colors, then approve again')
    if day is None:
        return _back(error='Pick a date')
    key = wf.board_key(letters, colors)
    grid = request.form.get('grid', '').strip().upper() or None
    if grid is not None and not wf.colors_ok(letters, colors, grid):
        return _back(error="That answer doesn't fit the board's letters and colors")
    top, version = None, None
    if grid is not None and not _answered_before(key):
        # Only for the Accuracy tab: a first pass that fails is left out,
        # never a reason to lose the approval.
        try:
            top = _first_pass(letters, colors)
            version = solver_version() if top else None
        except Exception as e:
            print(f"Error keeping the Waffle first pass: {type(e).__name__}: {e}")
            top, version = None, None
    try:
        replaced = store_approval(day, key, grid, top, version)
    except Exception as e:
        print(f"Error approving Waffle board: {e}")
        return _back(error='Database error')
    _forget_boards()
    what = 'your board and answer' if grid else 'your board (no answer)'
    instead = ', in place of your earlier board that date' if replaced else ''
    return _back(success=f"Approved {what} for {day:%m-%d}: it's served now{instead}")


@bp.route(ADMIN + '/unapprove_board', methods=['POST'])
@auth.login_required
def waffle_unapprove_board():
    """Undo James's approval of a board, every date's: the players' boards
    and marks decide again, and none of them is touched."""
    key = request.form.get('board', '')
    if not _is_key(key):
        return _back(error='Not a board')
    try:
        removed = remove_approval(key)
    except Exception as e:
        print(f"Error undoing Waffle approval: {e}")
        return _back(error='Database error')
    if not removed:
        return _back(error='That board was not approved')
    _forget_boards()
    return _back(success="Approval undone: the players' boards and marks decide again")


@bp.route(ADMIN + '/remove_board', methods=['POST'])
@auth.login_required
def waffle_remove_board():
    """Delete one date's entries of a board, approvals too: test boards, or junk."""
    key = request.form.get('board', '')
    played_on = request.form.get('played_on', '')
    if not (_is_key(key) and _DATE.fullmatch(played_on)):
        return _back(error='Not a board')
    try:
        removed = remove_board(key, date.fromisoformat(played_on))
    except Exception as e:
        print(f"Error removing Waffle board: {e}")
        return _back(error='Database error')
    _forget_boards()
    return _back(success=f"Removed {removed} entr{'y' if removed == 1 else 'ies'} of that board on {played_on}")
