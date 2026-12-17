"""Strands: the /strands page and its solves, today's boards, players' marks,
and /strands_admin.

The solver (functions/strands.py) traces the board's words with the site's
ENABLE list plus datasets/strands_lexicon.npz, and ranks them with Chainle's
word vectors (shared with /chainle, /firsts and /connections, loaded once per
process). Nothing is fetched at runtime: the solver never contacts the game.

A new Strands puzzle comes out at each player's own midnight, as with
Connections and Wordle. So every board is logged and served by the player's
own date (`played_on`), checked to be within a day of Pacific's
(helpers.parse_played_on). There is no game day on the server.

Today's boards. The first players each day type the 48 letters (and the
theme, and how many theme words the game says) for the players after them.
A board is its 48 letters in reading order; its theme and count are what
James approved, else what most of its players typed.

Answers. James approves a day's board on /strands_admin/board, with its theme
words if he has them: every player of that board sees them as checked.
Players mark words the game took ("found it") or refused ("not a theme
word"); a word enough players (one per network) marked found is served to
later players of the board as confirmed by players, and one enough marked
refused is never suggested. Players are never told how many it takes.
"""

import hashlib
import json
import os
import threading
import time
from collections import Counter, OrderedDict, defaultdict
from contextlib import contextmanager
from datetime import date, timedelta

from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from data import data_folder, word_pop, words
from extensions import (INTERACTIVE_LIMITS, auth, db_cursor, limiter, log_page_visit, log_solve,
                        pst_now_str)
from functions import phrase_solver as ps
from functions import strands as st
# _pacific_today is a name of this module's own so tests can set the day.
from helpers import ISO_DATE as _DATE
from helpers import (ValidationError, json_object, make_schema_data, parse_iso_day, parse_played_on,
                     release_memory)
from helpers import pacific_today as _pacific_today
from monitoring import alerts

bp = Blueprint('strands', __name__)

PAGE = 'strands.html'
PATH = '/strands'
GAME = 'strands'


##### the word data #####

# A module memo, not SimpleCache (which pickles a copy on every read).
_static = {'lex': None, 'failed_at': 0.0, 'blocklist': None, 'blocklist_failed_at': 0.0}
_load_lock = threading.Lock()
# After a failed load, wait this long before trying again.
LOAD_RETRY_SECONDS = 300


def get_lexicon():
    """The solver's words (functions/strands.py Lexicon), read once per
    process (~0.1 s; the extra keys are memory-mapped, and the ENABLE tuple
    shares data.words' strings). None if it won't load."""
    if _static['lex'] is not None:
        return _static['lex']
    with _load_lock:
        if _static['lex'] is None and time.time() - _static['failed_at'] > LOAD_RETRY_SECONDS:
            try:
                _static['lex'] = st.Lexicon.from_file(words, os.path.join(data_folder, 'strands_lexicon.npz'))
                release_memory()
            except Exception as e:
                _static['failed_at'] = time.time()
                alerts.alert_throttled('strands_data_failed', sev='crit', exc=type(e).__name__, msg=e)
    return _static['lex']


def get_vectors():
    """Numberbatch vectors from Chainle's data, shared with /firsts; None if
    they won't load."""
    from routes import firsts
    return firsts.get_vectors()


def _blocklist():
    """Guess The Phrase's offensive-term hashes, to keep such words out of
    the hint words. None while the file won't load (tried again after
    LOAD_RETRY_SECONDS): no hint words are shown until it does."""
    if _static['blocklist'] is None and time.time() - _static['blocklist_failed_at'] > LOAD_RETRY_SECONDS:
        try:
            _static['blocklist'] = ps.load_blocklist(os.path.join(data_folder, 'phrase_blocklist.txt'))
        except Exception as e:
            _static['blocklist_failed_at'] = time.time()
            alerts.alert_throttled('strands_blocklist_failed', exc=type(e).__name__, msg=e)
    return _static['blocklist']


def blocked(word):
    """An offensive word; every word is, while the list won't load."""
    blocklist = _blocklist()
    return blocklist is None or ps.blocklist_hash(word.upper()) in blocklist


def page_context():
    """What the page template needs besides the SEO blob. Rendering the page
    never touches the database."""
    return {'data_ok': get_lexicon() is not None and get_vectors() is not None,
            'theme_max': THEME_MAX, 'max_marks': MAX_MARKS, 'mark_tiles': MARK_TILES,
            'counts': list(COUNTS), 'puzzle_zero': date.fromordinal(st.PUZZLE_ZERO_ORDINAL).isoformat()}


_versions = {}


def solver_version():
    """A short code for the solver as it stands: the engine's code, its word
    lists, Chainle's data and the weights. Stored with each approval, to tell
    which version made its first pass. None if the data won't load."""
    lex = get_lexicon()
    if lex is None:
        return None
    if 'v' not in _versions:
        from routes import chainle
        h = hashlib.sha1()
        with open(st.__file__, 'rb') as fh:
            h.update(fh.read())
        h.update(f'{lex.version} {len(lex.words)} {len(lex.keys)}'.encode())
        h.update(str(chainle.solver_version()).encode())
        h.update(json.dumps(st.DEFAULT_WEIGHTS, sort_keys=True).encode())
        _versions['v'] = h.hexdigest()[:8]
    return _versions['v']


##### the page's requests #####

# A theme as typed: the game's clues are a few words.
THEME_MAX = 60
# How many theme words a board can say it has (the game's "of N").
COUNTS = range(4, 13)
# Marks one board can carry: a board has 6 to 9 theme words, so this leaves
# room for words refused and marks undone.
MAX_MARKS = 16
# The longest word a player can mark (tiles).
MARK_TILES = 20
_KINDS = ('f', 's', 'x')


def _letters_from(data, field='letters'):
    try:
        return st.parse_grid(data.get(field))
    except st.BoardError as e:
        raise ValidationError(str(e))


def clean_theme(raw):
    """A theme as kept: spaces collapsed, at most THEME_MAX characters, '' if
    none. ValidationError if it isn't text."""
    if raw is None:
        return ''
    if not isinstance(raw, str):
        raise ValidationError('the theme must be text')
    text = ' '.join(''.join(ch for ch in ' '.join(raw.split()) if ch.isprintable()).split())
    return text[:THEME_MAX]


def _count_from(data):
    raw = data.get('count')
    if raw in (None, ''):
        return None
    if isinstance(raw, bool) or not isinstance(raw, int) or raw not in COUNTS:
        raise ValidationError(f'count must be {COUNTS[0]} to {COUNTS[-1]}')
    return raw


def _marks_from(data):
    """[(path, kind)] from a body's marks: [{'p': '3-4-10-17', 'k': 'f'|'s'|'x'}].
    ValidationError if not."""
    raw = data.get('marks')
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_MARKS:
        raise ValidationError(f'marks must be a list of at most {MAX_MARKS}')
    out = []
    for mark in raw:
        if not isinstance(mark, dict) or mark.get('k') not in _KINDS:
            raise ValidationError('each mark needs a path and a kind')
        try:
            path = st.parse_path(mark.get('p'))
        except st.BoardError as e:
            raise ValidationError(str(e))
        if len(path) > MARK_TILES:
            raise ValidationError(f'a marked word has at most {MARK_TILES} tiles')
        out.append((path, mark['k']))
    return out


# Solves: one at a time (they're CPU work, and one worker serves every
# page), remembered so the many players of one board share them. A memo entry
# is the reply alone (a few KB): the board's traced paths (~0.6 MB) go once
# the hint words are drawn from them.
SOLVE_MEMO = 32
# How long a solve waits for the one running; past that it runs a short
# search of its own.
SEARCH_WAIT = 3.0
QUICK_SECONDS = 0.4
_solves = OrderedDict()
_solves_lock = threading.Lock()
_search_lock = threading.Lock()


def _solve(letters, theme, count, marks, known, refused, lex, vectors, seconds=st.DEADLINE_SECONDS):
    """functions/strands.py solve(), public, with its hint words: from the
    memo, else searched (one search at a time). The time it may take is in
    the key: the admin's shorter first passes never stand in for a
    player's solve."""
    key = (letters, theme.lower(), count, tuple(marks), tuple(known), tuple(sorted(refused)), seconds)
    with _solves_lock:
        if key in _solves:
            _solves.move_to_end(key)
            return _solves[key]

    def run(deadline):
        """(reply, whether to keep it): one without the offensive-word list
        has no hint words and isn't kept, so the list is tried again."""
        result = st.solve(letters, lex, vectors, theme=theme or None, count=count, marks=marks, known=known,
                          refused=refused, popularity=word_pop, deadline_s=deadline)
        out = st.public(result)
        filtered = _blocklist() is not None
        out['hint_words'] = st.hint_words(result, word_pop, blocked) if filtered else []
        return out, filtered

    if _search_lock.acquire(timeout=SEARCH_WAIT):
        try:
            with _solves_lock:
                hit = _solves.get(key)
            result, keep = (hit, True) if hit is not None else run(seconds)
        finally:
            _search_lock.release()
            release_memory()
    else:
        return run(QUICK_SECONDS)[0]
    if not keep:
        return result
    with _solves_lock:
        _solves[key] = result
        while len(_solves) > SOLVE_MEMO:
            _solves.popitem(last=False)
    return result


def _forget_solves():
    with _solves_lock:
        _solves.clear()


def solve_request(data, live):
    """The JSON the page renders: functions/strands.py solve() for the board,
    its theme and count and the player's marks, with what James and other
    players have settled about this board when `live`; plus the hint words."""
    letters = _letters_from(data)
    theme = clean_theme(data.get('theme'))
    count = _count_from(data)
    marks = _marks_from(data)
    lex, vectors = get_lexicon(), get_vectors()
    if lex is None or vectors is None:
        return jsonify(error='The solver is unavailable right now. Please try again in a few minutes.'), 503
    known, refused, checked = [], set(), False
    if live:
        settled = answers_for(letters)
        if settled['checked'] is not None:
            checked = True
            known = [(path, sp, 'checked') for _word, path, sp in settled['checked']]
        else:
            known = [(path, sp, 'players') for path, sp in settled['players']]
        refused = settled['refused']
    out = dict(_solve(letters, theme, count, marks, known, refused, lex, vectors))
    if checked:
        # James's words as he typed them (WOOD LAND); the solve went by
        # their letters and tiles alone.
        typed = {tuple(path): word for word, path, _sp in settled['checked']}
        out['answer'] = [dict(s, word=typed.get(tuple(s['path']), s['word'])) for s in out['answer']]
    out['checked'] = checked
    return jsonify(out)


##### boards: shape and storage #####

# When players' boards are served: this many players (one per network)
# entering the same 48 letters on the same date. Players are never told.
SERVE_NETWORKS = 2
# A date counts toward a board's first_seen only once this many networks
# logged it then, so one device with a wrong clock can't date a board.
ARCHIVE_MIN_NETWORKS = 2
# The most boards one date offers: James's approval first, then the players'.
TODAYS_BOARDS_MAX = 3
# Rows one player can add on one date: a few typo fixes and archive replays.
BOARDS_PER_PLAYER_PER_DAY = 10
# 'typed' = entered by the player; 'edited' = loaded from today's boards,
# then changed. A board loaded and left as it is is never logged as a board.
BOARD_SOURCES = ('typed', 'edited')
# A loaded board's row carries the player's marks only: it never counts
# toward serving its board.
LOADED = 'loaded'
# A word is confirmed by players, or refused, once this many networks marked
# it so, and more of them did than said the opposite.
CONFIRM_NETWORKS = 3
# Live on /strands from launch. False keeps logging boards and marks but
# offers none, and serves no answers (except on /strands_admin/board).
STRANDS_BOARDS_LIVE = True
# James's approval: a row of its own, with this as its source and its voter
# hash (a real one is 32 hex characters). One a date. Never a player.
APPROVAL = 'admin'
# How long a date's boards, or a board's answers, are reused before they're
# read again. One gunicorn worker, so these memos are the only copies.
BOARDS_CACHE_SECONDS = 60
ANSWERS_CACHE_SECONDS = 60
ANSWERS_CACHE_MAX = 500
# After a failed read, how long before trying again.
READ_RETRY_SECONDS = 300
# How long a write waits for another of the same voter's to finish.
LOCK_SECONDS = 3

# The columns every read of strands_boards returns, in this order.
_COLUMNS = ('letters, theme, word_count, source, voter_hash, played_on, updated_at, prefix_hash, marks, '
            'answers, solver_top, solver_version')
(LETTERS, THEME, COUNT, SOURCE, VOTER, PLAYED_ON, UPDATED, PREFIX, MARKS, ANSWERS, TOP, VERSION) = range(12)


def _fetch(sql, params):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def rows_with_letters(letters):
    """Every row for one board, any date."""
    return _fetch(f"SELECT {_COLUMNS} FROM strands_boards WHERE letters = %s", (letters,))


def rows_logged_between(first, last):
    """Every row, any date, for each board logged between these days."""
    return _fetch(
        f"SELECT {_COLUMNS} FROM strands_boards WHERE letters IN "
        "(SELECT letters FROM strands_boards WHERE played_on BETWEEN %s AND %s)",
        (first, last))


def approved_rows(limit):
    """James's newest approvals, newest first."""
    return _fetch(
        f"SELECT {_COLUMNS} FROM strands_boards WHERE source = %s ORDER BY updated_at DESC LIMIT %s",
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


def _under_cap(cursor, voter, day, letters):
    cursor.execute(
        "SELECT COUNT(*) FROM strands_boards WHERE voter_hash = %s AND played_on = %s AND letters <> %s",
        (voter, day, letters))
    return cursor.fetchone()[0] < BOARDS_PER_PLAYER_PER_DAY


def store_board(day, voter, prefix, letters, theme, count, source):
    """Log one player's board, replacing their earlier entry of it that date
    (their marks on it stay). Inline, not on the write-behind queue: a
    missing table there would drop the rest of its batch. Best-effort."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor), _one_at_a_time(cursor, voter, day):
            if not _under_cap(cursor, voter, day, letters):
                return
            cursor.execute(
                """INSERT INTO strands_boards (played_on, voter_hash, prefix_hash, letters, theme, word_count,
                       source, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE theme = new.theme, word_count = new.word_count, source = new.source,
                       prefix_hash = new.prefix_hash, updated_at = new.updated_at""",
                (day, voter, prefix, letters, theme or None, count, source, now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('strands_board_log_failed', exc=type(e).__name__, msg=e)


def store_marks(day, voter, prefix, letters, marks):
    """Keep one player's marks on a board (a JSON list, see _marks_text), in
    place of their earlier ones. A board they haven't logged gets a 'loaded'
    row, which carries marks and never counts toward serving the board; a
    logged one keeps its source. Best-effort."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor), _one_at_a_time(cursor, voter, day):
            if not _under_cap(cursor, voter, day, letters):
                return
            cursor.execute(
                """INSERT INTO strands_boards (played_on, voter_hash, prefix_hash, letters, source, marks,
                       created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE marks = new.marks, prefix_hash = new.prefix_hash,
                       updated_at = new.updated_at""",
                (day, voter, prefix, letters, LOADED, marks, now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('strands_board_log_failed', exc=type(e).__name__, msg=e)


def store_approval(day, letters, theme, count, answers, top, version):
    """Approve this board for players whose date is `day`, with its theme,
    count and James's answer (JSON, or None for the board alone). One board a
    date: this takes the place of his approval of any other board that date.
    The first pass stays from the board's first approval. Both writes happen
    or neither. Returns how many other boards' approvals it replaced.
    Raises: the admin page says whether it worked."""
    now = pst_now_str()
    with db_cursor() as (conn, cursor), _one_at_a_time(cursor, APPROVAL, day):
        # The Heroku pool runs with autocommit on (config.py), so the two
        # writes need a transaction of their own to be one change.
        cursor.execute("START TRANSACTION")
        try:
            cursor.execute("DELETE FROM strands_boards WHERE voter_hash = %s AND played_on = %s "
                           "AND letters <> %s", (APPROVAL, day, letters))
            replaced = cursor.rowcount
            cursor.execute(
                """INSERT INTO strands_boards (played_on, voter_hash, letters, theme, word_count, source,
                       answers, solver_top, solver_version, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE theme = new.theme, word_count = new.word_count,
                       answers = new.answers,
                       solver_top = COALESCE(strands_boards.solver_top, new.solver_top),
                       solver_version = COALESCE(strands_boards.solver_version, new.solver_version),
                       updated_at = new.updated_at""",
                (day, APPROVAL, letters, theme or None, count, APPROVAL, answers, top, version, now, now))
            conn.commit()
        except Exception:
            try:
                cursor.execute("ROLLBACK")
            except Exception:
                pass
            raise
    return replaced


def remove_approval(letters):
    """Take back James's approvals of this board, every date; players' rows
    stay. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM strands_boards WHERE letters = %s AND voter_hash = %s", (letters, APPROVAL))
        removed = cursor.rowcount
        conn.commit()
    return removed


def remove_board(letters, day):
    """Delete every entry of this board on `day`, approvals too: test boards,
    or junk. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM strands_boards WHERE letters = %s AND played_on = %s", (letters, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


##### boards: what they add up to #####

def _networks(rows, sources=BOARD_SOURCES):
    """One row per network (crowd.one_per_network), from rows of `sources`."""
    return crowd.one_per_network([row for row in rows if row[SOURCE] in sources], VOTER, PREFIX, UPDATED)


def _most_common(values):
    """The value most rows gave (ties: the one given first), or None."""
    values = [v for v in values if v not in (None, '')]
    if not values:
        return None
    counts = Counter(values)
    best = max(counts.values())
    return next(v for v in values if counts[v] == best)


def _theme_and_count(rows):
    """(theme, count) for one board: James's newest approval's, else what
    most of its players typed (one per network; themes compared ignoring
    case)."""
    approvals = [row for row in rows if row[SOURCE] == APPROVAL]
    if approvals:
        newest = max(approvals, key=lambda row: row[UPDATED])
        if newest[THEME] or newest[COUNT]:
            return newest[THEME] or '', newest[COUNT]
    players = list(_networks(rows).values())
    by_lower = defaultdict(list)
    for row in players:
        if row[THEME]:
            by_lower[row[THEME].lower()].append(row[THEME])
    lower = _most_common([row[THEME].lower() for row in players if row[THEME]])
    theme = _most_common(by_lower[lower]) if lower else ''
    return theme or '', _most_common([row[COUNT] for row in players])


def consensus(rows):
    """What one board's rows (one date's, or all) add up to: letters, theme,
    count, players (networks), settled (an approval, or SERVE_NETWORKS
    players), why (None when settled), approved, approved_at, last_update,
    latest_at."""
    approvals = [row for row in rows if row[SOURCE] == APPROVAL]
    player_rows = [row for row in rows if row[SOURCE] in BOARD_SOURCES]
    players = len(_networks(rows))
    settled = bool(approvals) or players >= SERVE_NETWORKS
    why = None
    if not settled:
        short = SERVE_NETWORKS - players
        why = f'needs {short} more player{"s" if short != 1 else ""}' if player_rows else 'only marks so far'
    newest = max(player_rows, key=lambda row: row[UPDATED]) if player_rows else None
    theme, count = _theme_and_count(rows)
    return {
        'letters': rows[0][LETTERS],
        'theme': theme,
        'count': count,
        'players': players,
        'settled': settled,
        'why': why,
        'approved': bool(approvals),
        'approved_at': max(row[UPDATED] for row in approvals) if approvals else None,
        'last_update': max(row[UPDATED] for row in rows),
        'latest_at': newest[UPDATED] if newest is not None else None,
    }


def first_seen(rows):
    """The first date this board was a day's puzzle: the earliest James
    approved it for, or that ARCHIVE_MIN_NETWORKS networks entered it on.
    None if neither yet."""
    by_day = defaultdict(list)
    for row in rows:
        by_day[row[PLAYED_ON]].append(row)
    for day in sorted(by_day):
        day_rows = by_day[day]
        if any(row[SOURCE] == APPROVAL for row in day_rows) or len(_networks(day_rows)) >= ARCHIVE_MIN_NETWORKS:
            return day
    return None


def todays_boards(rows, day):
    """The boards to offer players whose date is `day`, and what the admin
    tab shows about that date (routes/connections.py todays_boards: only
    `day`'s own entries count, a past puzzle only if approved for `day`).

    Returns (boards, groups): boards is a list of {'letters', 'theme',
    'count', 'approved'} for the page; groups is every board logged that
    date with its consensus, 'first_seen', 'past', 'served' and 'rows', most
    players first."""
    by_letters = defaultdict(list)
    for row in rows:
        by_letters[row[LETTERS]].append(row)
    groups = []
    for letters, group_rows in by_letters.items():
        on_day = [row for row in group_rows if row[PLAYED_ON] == day]
        if not on_day:
            continue
        result = consensus(on_day)
        seen = first_seen(group_rows)
        result['first_seen'] = seen or min(row[PLAYED_ON] for row in group_rows)
        result['past'] = seen is not None and seen < day
        if result['past'] and not result['approved']:
            result['why'] = f"a past puzzle, first seen {seen:%m-%d}"
        result['served'] = False
        result['rows'] = group_rows
        groups.append(result)
    groups.sort(key=lambda g: (-g['players'], g['letters']))
    ready = [g for g in groups if g['why'] is None]
    offered = [g for g in ready if g['approved']] + [g for g in ready if not g['approved']]
    for g in offered[TODAYS_BOARDS_MAX:]:
        g['why'] = 'past the limit of boards a day'
    boards = []
    for g in offered[:TODAYS_BOARDS_MAX]:
        g['served'] = True
        boards.append({'letters': g['letters'], 'theme': g['theme'], 'count': g['count'],
                       'approved': g['approved']})
    return boards, groups


# day -> (expires, boards): what _boards_for last offered, time.monotonic().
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
        _approved.update(value=None, expires=0.0)
    _forget_solves()


def _boards_for(day):
    """The boards offered for `day`, as the page gets them: from the memo
    while fresh, else read again; never raises (routes/connections.py
    _boards_for)."""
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
        alerts.alert_throttled('strands_board_read_failed', exc=type(e).__name__, msg=e)
        boards = entry[1] if entry is not None else []
        expires = time.monotonic() + READ_RETRY_SECONDS
    with _boards_lock:
        if _boards_gen['n'] == gen and (ok or _boards_cache.get(day) is entry):
            _boards_cache[day] = (expires, boards)
        for old in [d for d in list(_boards_cache) if abs((d - day).days) > 2]:
            _boards_cache.pop(old, None)
    return boards


def first_paint_boards():
    """{date: boards} for each date near Pacific's today whose boards a
    lookup in this process found, for the page to draw its offer as it
    arrives, from the player's own date; None if there are none. Never reads
    the database: the page still asks for the newest."""
    if not STRANDS_BOARDS_LIVE:
        return None
    today = _pacific_today()
    with _boards_lock:
        entries = list(_boards_cache.items())
    days = {day.isoformat(): entry[1] for day, entry in entries if abs((day - today).days) <= 1 and entry[1]}
    return days or None


def _played_on(data):
    """The player's own date, or None if it can't be today anywhere on Earth
    (more than a day from Pacific's): a wrong clock, not a reason to 400."""
    return parse_played_on(data.get('played_on'), _pacific_today())


def todays_reply(data, serve_dark=False):
    """The `todays_boards` action: the boards for the player's date."""
    day = _played_on(data)
    if day is None or not (serve_dark or STRANDS_BOARDS_LIVE):
        return jsonify(boards=[], day=day.isoformat() if day else None)
    return jsonify(boards=_boards_for(day), day=day.isoformat())


# A board offered in place of the one a player is typing (match_reply): at
# least MATCH_MIN_TILES typed, and MATCH_SHARE of them the same letter in the
# same square. At most MATCH_MAX are offered.
MATCH_MIN_TILES = 12
MATCH_SHARE = 0.9
MATCH_MAX = 3
# The approvals read for matching: one a date, about a year of them.
APPROVALS_READ = 400
# James's approvals, newest first, as _approved_boards last read them:
# [(date, letters, theme, count)].
_approved = {'value': None, 'expires': 0.0}


def _approved_boards():
    """James's approvals (approved_rows), from a memo read at most once a
    minute; never raises."""
    with _boards_lock:
        if _approved['value'] is not None and time.monotonic() < _approved['expires']:
            return _approved['value']
        gen = _boards_gen['n']
        before = _approved['value']
    ok = False
    try:
        value = [(row[PLAYED_ON], row[LETTERS], row[THEME] or '', row[COUNT]) for row in approved_rows(APPROVALS_READ)]
        expires = time.monotonic() + BOARDS_CACHE_SECONDS
        ok = True
    except Exception as e:
        alerts.alert_throttled('strands_board_read_failed', exc=type(e).__name__, msg=e)
        value = before or []
        expires = time.monotonic() + READ_RETRY_SECONDS
    with _boards_lock:
        if _boards_gen['n'] == gen and (ok or _approved['value'] is before):
            _approved.update(value=value, expires=expires)
    return value


def match_reply(data):
    """The `match_board` action: boards that look like the one the player is
    typing, so one tap loads it rather than typing the rest.

    cells -- 48 characters, a letter or '.' for each square not typed yet.
    Candidates are the boards offered on the player's date and James's
    approvals up to a day past Pacific's today. Logs nothing.
    {'boards': [{'letters', 'theme', 'count', 'approved', 'day'}]}"""
    cells = data.get('cells')
    if not isinstance(cells, str) or len(cells) != st.SIZE:
        raise ValidationError('cells must be 48 characters')
    cells = cells.upper()
    typed = [(i, ch) for i, ch in enumerate(cells) if 'A' <= ch <= 'Z']
    day = _played_on(data)
    if day is None or len(typed) < MATCH_MIN_TILES or not STRANDS_BOARDS_LIVE:
        return jsonify(boards=[])
    candidates = {}
    for b in _boards_for(day):
        candidates[b['letters']] = (day, b['approved'], b['theme'], b['count'])
    last = _pacific_today() + timedelta(days=1)
    latest = {}
    for when, letters, theme, count in _approved_boards():
        if when <= last and (letters not in latest or when > latest[letters][0]):
            latest[letters] = (when, True, theme, count)
    for letters, info in latest.items():
        candidates.setdefault(letters, info)
    scored = []
    for letters, (when, approved, theme, count) in candidates.items():
        same = sum(1 for i, ch in typed if letters[i] == ch)
        if letters != cells and same >= MATCH_SHARE * len(typed):
            scored.append((same, when, letters, approved, theme, count))
    scored.sort(key=lambda s: (-s[0], -s[1].toordinal()))
    return jsonify(boards=[{'letters': letters, 'theme': theme, 'count': count, 'approved': approved,
                            'day': when.isoformat()}
                           for _same, when, letters, approved, theme, count in scored[:MATCH_MAX]])


def log_board(data):
    """A board a player uses, sent once per version of it. Always the same
    reply, stored or not."""
    letters = _letters_from(data)
    theme = clean_theme(data.get('theme'))
    count = _count_from(data)
    source = data.get('source')
    if source not in BOARD_SOURCES:
        raise ValidationError('source must be typed or edited')
    day = _played_on(data)
    if day is None:
        return jsonify(status='success')
    if source == 'edited' and letters in [b['letters'] for b in _boards_for(day)]:
        # Changed and then changed back: still the board on offer, which
        # can't vote for itself.
        return jsonify(status='success')
    store_board(day, crowd.player_hash(GAME), crowd.prefix_hash(GAME), letters, theme, count, source)
    return jsonify(status='success')


def _marks_text(marks):
    """Marks as the table keeps them: [[path, kind], ...]."""
    return json.dumps([[st.path_key(path), kind] for path, kind in marks], separators=(',', ':'))


def save_marks(data):
    """A player's marks on a board, all of them, each time they change.
    Always the same reply, stored or not."""
    letters = _letters_from(data)
    marks = _marks_from(data)
    day = _played_on(data)
    if day is not None:
        store_marks(day, crowd.player_hash(GAME), crowd.prefix_hash(GAME), letters, _marks_text(marks))
    return jsonify(status='success')


##### answers: James's, and what players' marks add up to #####

def _parse_marks(text):
    """[(path, kind)] from a row's marks; [] if it has none or they're
    damaged."""
    try:
        raw = json.loads(text) if text else []
        out = []
        for path, kind in raw:
            if kind in _KINDS:
                out.append((st.parse_path(path), kind))
        return out
    except (ValueError, TypeError, st.BoardError):
        return []


def answer_text(placed):
    """James's answer as stored: {'words': [[word, path, 1 if spangram], ...]}."""
    return json.dumps({'words': [[w, st.path_key(p), 1 if sp else 0] for w, p, sp in placed]},
                      separators=(',', ':'))


def parse_answer(text, letters):
    """James's answer from an approval: [(word, path, is_spangram)] that
    fills `letters` exactly with one spangram, or None (none given, or
    damaged)."""
    try:
        raw = json.loads(text) if text else None
        placed = [(str(w), st.parse_path(p), bool(sp)) for w, p, sp in raw['words']]
    except (ValueError, TypeError, KeyError, st.BoardError):
        return None
    used = 0
    for word, path, _sp in placed:
        m = st.mask_of(path)
        if m & used or st.word_on(letters, path) != word.replace(' ', ''):
            return None
        used |= m
    if used != st.FULL or sum(sp for _w, _p, sp in placed) != 1:
        return None
    return placed


def mark_counts(rows, letters):
    """({path: [networks that found it, networks that said spangram]},
    {word: networks that said "not a theme word"}, {word: networks that
    found it, on any path}) from one board's rows: each network's latest
    row, approvals left out. A network counts once per word, however many
    paths it marked the word on."""
    found = defaultdict(lambda: [0, 0])
    refused = Counter()
    found_words = Counter()
    for row in _networks(rows, BOARD_SOURCES + (LOADED,)).values():
        said_found, said_x = {}, set()
        for path, kind in _parse_marks(row[MARKS]):
            if kind == 'x':
                said_x.add(st.word_on(letters, path))
            else:
                said_found[path] = kind == 's'
        for path, sp in said_found.items():
            found[path][0] += 1
            found[path][1] += sp
        for word in {st.word_on(letters, path) for path in said_found}:
            found_words[word] += 1
        for word in said_x:
            refused[word] += 1
    return found, refused, found_words


def crowd_answers(rows, letters):
    """What one board's rows (any date) settle: {'checked': James's newest
    answer [(word, path, is_spangram)] or None, 'players': [(path,
    is_spangram)] players confirmed, 'refused': {lower-case words} they say
    the game refused}."""
    approvals = [row for row in rows if row[SOURCE] == APPROVAL and row[ANSWERS]]
    checked = None
    if approvals:
        checked = parse_answer(max(approvals, key=lambda row: row[UPDATED])[ANSWERS], letters)
    found, said_x, found_words = mark_counts(rows, letters)
    confirmed = sorted(((path, n, sp) for path, (n, sp) in found.items()
                        if n >= CONFIRM_NETWORKS and n > said_x[st.word_on(letters, path)]),
                       key=lambda c: (-c[1], c[0]))
    players, used, has_sp = [], 0, False
    for path, n, sp_votes in confirmed:
        m = st.mask_of(path)
        is_sp = 2 * sp_votes > n
        if m & used or (is_sp and (has_sp or not st.span(m))):
            continue
        used |= m
        has_sp |= is_sp
        players.append((path, is_sp))
    refused = {w.lower() for w, n in said_x.items() if n >= CONFIRM_NETWORKS and n > found_words[w]}
    return {'checked': checked, 'players': players, 'refused': refused}


# letters -> (expires, answers): what answers_for last read.
_answers_cache = {}


def answers_for(letters):
    """crowd_answers for one board, from the memo while fresh; never raises
    (routes/connections.py answers_for)."""
    with _boards_lock:
        now = time.monotonic()
        entry = _answers_cache.get(letters)
        if entry is not None and now < entry[0]:
            return entry[1]
        gen = _boards_gen['n']
    ok = False
    try:
        value = crowd_answers(rows_with_letters(letters), letters)
        expires = time.monotonic() + ANSWERS_CACHE_SECONDS
        ok = True
    except Exception as e:
        alerts.alert_throttled('strands_board_read_failed', exc=type(e).__name__, msg=e)
        value = entry[1] if entry is not None else {'checked': None, 'players': [], 'refused': set()}
        expires = time.monotonic() + READ_RETRY_SECONDS
    with _boards_lock:
        if _boards_gen['n'] == gen and (ok or _answers_cache.get(letters) is entry):
            if len(_answers_cache) >= ANSWERS_CACHE_MAX:
                expired = [k for k, (until, _v) in list(_answers_cache.items()) if until < now]
                for old in expired or list(_answers_cache):
                    _answers_cache.pop(old, None)
            _answers_cache[letters] = (expires, value)
    return value


##### the page #####

def handle_action(data, serve_dark=False):
    """A JSON body posted with an `action`: a board to log, a player's marks,
    today's boards, or boards like the one being typed. `serve_dark` (only
    /strands_admin/board) offers boards even while STRANDS_BOARDS_LIVE is
    off."""
    action = data.get('action')
    if action == 'log_board':
        return log_board(data)
    if action == 'marks':
        return save_marks(data)
    if action == 'todays_boards':
        return todays_reply(data, serve_dark)
    if action == 'match_board':
        return match_reply(data)
    raise ValidationError('unknown action')


TITLE = "Strands Hints, Spangram & Answers Today - NYT Strands Solver"
DESCRIPTION = ("Stuck on today's NYT Strands? Load or type the board for step-by-step hints to each theme "
               "word and the spangram, or the answers. Mark the words you find and it works out the rest, "
               "and it lists common words that earn the game's own hints.")


@bp.route(PATH, methods=['GET', 'POST'])
@limiter.limit(INTERACTIVE_LIMITS)
def run_strands():
    """The page, a solve, or an `action` (a board to log, marks, today's
    boards, boards like the one typed)."""
    if request.method == 'POST':
        data = json_object()
        if 'action' in data:
            return handle_action(data)
        response = solve_request(data, STRANDS_BOARDS_LIVE)
        log_solve(PAGE, data)
        return response
    schema_data = make_schema_data(TITLE, DESCRIPTION, "https://www.jamesapplewhite.com/strands")
    log_page_visit(PAGE)
    # Pacific's today's boards go in the HTML itself, with the puzzle's
    # number and date (search engines read them there); the page swaps in
    # the player's own date's as it arrives.
    first_boards = first_paint_boards()
    today = _pacific_today()
    todays = (first_boards or {}).get(today.isoformat()) or []
    return render_template(PAGE, schema_data=schema_data, title=TITLE, description=DESCRIPTION,
                           boards_on=STRANDS_BOARDS_LIVE, first_boards=first_boards, todays_boards=todays,
                           todays_label=st.puzzle_label(today) if todays else None,
                           post_url=PATH, approve=False, **page_context())


##### admin #####

ADMIN = '/strands_admin'
ADMIN_TABS = ('boards', 'accuracy')
# The dates the Boards tab shows: Pacific's last three, and tomorrow.
ADMIN_DAYS_BACK = 2
# The Accuracy tab's window.
ACCURACY_DAYS = 60
# A first pass on the admin page gets less time than a player's solve.
ADMIN_SOLVE_SECONDS = 1.0


def _back(**message):
    """Back to /strands_admin as the admin left it, with a message."""
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


def _is_letters(value):
    return isinstance(value, str) and len(value) == st.SIZE and value.isascii() and value.isalpha() and value.isupper()


def _first_pass(letters, theme, count, seconds=st.DEADLINE_SECONDS):
    """The solver's own answer for a board (no marks, nothing settled), or
    None if the data won't load."""
    lex, vectors = get_lexicon(), get_vectors()
    if lex is None or vectors is None:
        return None
    return _solve(letters, theme or '', count, (), (), (), lex, vectors, seconds)


def _marks_table(rows, letters):
    """The players' marks on one board, for the admin: [(word, found,
    spangram, refused)], most marked first."""
    found, said_x, found_words = mark_counts(rows, letters)
    by_word = defaultdict(lambda: [0, 0, 0])
    for w, n in found_words.items():
        by_word[w][0] = n
    for path, (_n, sp) in found.items():
        by_word[st.word_on(letters, path)][1] += sp
    for w, n in said_x.items():
        by_word[w][2] += n
    return [(w, *c) for w, c in sorted(by_word.items(), key=lambda kv: (-sum(kv[1]), kv[0]))]


def _admin_days():
    """(days, error): the Boards tab, newest date first."""
    today = _pacific_today()
    first, last = today - timedelta(days=ADMIN_DAYS_BACK), today + timedelta(days=1)
    try:
        rows = rows_logged_between(first, last)
    except Exception as e:
        print(f"Error loading Strands admin boards: {e}")
        return [], f'{type(e).__name__}: {e}'
    days = []
    day = last
    while day >= first:
        _boards, groups = todays_boards(rows, day)
        newest = crowd.newest_keys(rows, day, BOARD_SOURCES + (LOADED,), LETTERS, VOTER, SOURCE, PLAYED_ON, UPDATED)
        for g in groups:
            g['earlier'] = not (g['approved'] or g['served'] or g['letters'] in newest)
            known = crowd_answers(g['rows'], g['letters'])
            g['answer'] = known['checked']
            g['confirmed'] = [st.word_on(g['letters'], p) + (' (spangram)' if sp else '') for p, sp in known['players']]
            g['marks'] = _marks_table(g['rows'], g['letters'])
            g['first_pass'] = None
            if not g['earlier']:
                try:
                    g['first_pass'] = _first_pass(g['letters'], g['theme'], g['count'], ADMIN_SOLVE_SECONDS)
                except Exception as e:
                    print(f"Error solving a Strands board for the admin: {type(e).__name__}: {e}")
            g['rows_text'] = st.rows(g['letters'])
            del g['rows']
        if groups:
            days.append({'day': day, 'label': st.puzzle_label(day),
                         'groups': [g for g in groups if not g['earlier']],
                         'earlier': [g for g in groups if g['earlier']]})
        day -= timedelta(days=1)
    return days, None


def _accuracy():
    """(boards, totals, error): each board answered for a date in the last
    ACCURACY_DAYS, against the solver's first pass from just before James
    first answered it."""
    since = _pacific_today() - timedelta(days=ACCURACY_DAYS)
    try:
        rows = approved_rows(1000)
    except Exception as e:
        print(f"Error loading Strands approvals: {e}")
        return [], None, f'{type(e).__name__}: {e}'
    by_letters = defaultdict(list)
    for row in rows:
        by_letters[row[LETTERS]].append(row)
    boards = []
    totals = {'words': [0, 0], 'spangram': [0, 0], 'whole': [0, 0], 'labels': {}}
    for letters, key_rows in by_letters.items():
        day = max(row[PLAYED_ON] for row in key_rows)
        if day < since:
            continue
        answered = [row for row in key_rows if row[ANSWERS]]
        if not answered:
            continue
        latest = max(answered, key=lambda row: row[UPDATED])
        answer = parse_answer(latest[ANSWERS], letters)
        if answer is None:
            continue
        truth = {(w.replace(' ', ''), st.path_key(p)) for w, p, _sp in answer}
        sp_true = next(st.path_key(p) for _w, p, sp in answer if sp)
        entry = {'day': day, 'theme': latest[THEME] or '', 'answer': [w + (' *' if sp else '') for w, _p, sp in answer],
                 'top': None, 'version': None}
        firsts = [row for row in key_rows if row[TOP]]
        if firsts:
            first = min(firsts, key=lambda row: row[UPDATED])
            entry['version'] = first[VERSION]
            try:
                top = json.loads(first[TOP])
            except (ValueError, TypeError):
                top = None
            if isinstance(top, dict) and isinstance(top.get('answer'), list):
                shown, rights, sp_right = [], [], False
                for item in top['answer']:
                    if not (isinstance(item, list) and len(item) == 4):
                        continue
                    word, path, kind, label = item
                    right = word is not None and ((word or '').replace(' ', ''), path) in truth
                    if word is None:
                        # The leftover is right when its tiles are a true word's.
                        tiles = set(path.split('-')) if isinstance(path, str) else set()
                        right = any(set(st.path_key(p).split('-')) == tiles for _w, p, _sp in answer)
                    if kind == 's' and isinstance(path, str):
                        sp_right = right and set(path.split('-')) == set(sp_true.split('-'))
                    rights.append(right)
                    shown.append({'text': word or '(letters left over)', 'label': label, 'right': right,
                                  'spangram': kind == 's'})
                    rec = totals['labels'].setdefault(label, [0, 0])
                    rec[0] += right
                    rec[1] += 1
                if rights:
                    totals['words'][0] += sum(rights)
                    totals['words'][1] += len(answer)
                    totals['spangram'][0] += sp_right
                    totals['spangram'][1] += 1
                    totals['whole'][0] += sum(rights) == len(answer) and len(rights) == len(answer)
                    totals['whole'][1] += 1
                    entry['top'] = shown
        boards.append(entry)
    boards.sort(key=lambda b: b['day'], reverse=True)
    return boards, totals, None


@bp.route(ADMIN)
@auth.login_required
def strands_admin():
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
    return render_template('strands_admin.html', active_tab=tab, keep={'tab': tab},
                           days=days, load_error=load_error, accuracy=accuracy, totals=totals,
                           accuracy_error=accuracy_error, data_ok=page_context()['data_ok'],
                           boards_live=STRANDS_BOARDS_LIVE, pacific_today=_pacific_today(),
                           serve_networks=SERVE_NETWORKS, confirm_networks=CONFIRM_NETWORKS,
                           todays_boards_max=TODAYS_BOARDS_MAX, accuracy_days=ACCURACY_DAYS)


def editor_board(letters, day=None):
    """What /strands_admin/board opens with when James clicks a board on the
    Boards tab, or None if no row has these letters: {'letters', 'theme',
    'count', 'answers' (lines, the spangram starred, or []), 'note'}. The
    answer is his newest (any date), else the words players confirmed."""
    every = rows_with_letters(letters)
    rows = every
    if day is not None:
        rows = [row for row in every if row[PLAYED_ON] == day] or every
    if not rows:
        return None
    theme, count = _theme_and_count(rows)
    known = crowd_answers(every, letters)
    if known['checked'] is not None:
        saved = max(row[UPDATED] for row in every if row[SOURCE] == APPROVAL and row[ANSWERS])
        return {'letters': letters, 'theme': theme, 'count': count,
                'answers': [w + ('*' if sp else '') for w, _p, sp in known['checked']],
                'note': f"your answer from {saved:%m-%d %H:%M}"}
    newest = max(rows, key=lambda row: row[UPDATED])
    answers = [st.word_on(letters, p) + ('*' if sp else '') for p, sp in known['players']]
    note = f"the board from {newest[UPDATED]:%m-%d %H:%M}"
    if answers:
        note += ', with the words players confirmed'
    return {'letters': letters, 'theme': theme, 'count': count, 'answers': answers, 'note': note}


@bp.route(ADMIN + '/board', methods=['GET', 'POST'])
@auth.login_required
def strands_admin_board():
    """James's board entry: /strands' own editor and solver, with his answer
    and an Approve bar in place of logging. Its JSON posts are solves and
    today's boards; it never logs a board or a mark, so nothing here counts
    as a player. ?letters= (from the Boards tab) starts it with that board,
    and ?day= is the Approve date."""
    if request.method == 'POST':
        data = json_object()
        if 'action' in data:
            if data.get('action') != 'todays_boards':
                raise ValidationError('only todays_boards here')
            return handle_action(data, serve_dark=True)
        return solve_request(data, True)
    preload, load_error = None, None
    letters = request.args.get('letters', '')
    day = parse_iso_day(request.args.get('day', ''))
    if letters and not _is_letters(letters):
        load_error = "Not a board: open one from the Boards tab"
    elif letters:
        try:
            preload = editor_board(letters, day)
        except Exception as e:
            print(f"Error loading a Strands board for the editor: {e}")
            load_error = "Couldn't read the boards"
        if preload is None and load_error is None:
            load_error = 'No board has those letters'
    return render_template(PAGE, schema_data=None, title=TITLE, description=DESCRIPTION, boards_on=True,
                           post_url=ADMIN + '/board', approve=True, approve_day=day or _pacific_today(),
                           preload=preload, load_error=load_error, first_boards=None, todays_boards=[],
                           todays_label=None, **page_context())


def _answered_before(letters):
    """Whether James has answered this board before, for any date: a first
    pass now would come after the solver saw his answer. True if the rows
    can't be read."""
    try:
        return any(row[SOURCE] == APPROVAL and row[ANSWERS] for row in rows_with_letters(letters))
    except Exception as e:
        print(f"Error reading a Strands board's approvals: {e}")
        return True


@bp.route(ADMIN + '/approve_typed_board', methods=['POST'])
@auth.login_required
def strands_approve_typed_board():
    """Serve a board James entered on /strands_admin/board, for players whose
    date is `played_on`, with its theme and his answer if he gave one.
    `answers` is one word a line, the spangram starred (or the only one
    touching two opposite sides); `count` is used only without answers.
    With his first answer to a board, the solver's own first pass on it is
    kept, for the Accuracy tab."""
    day = parse_iso_day(request.form.get('played_on', ''))
    try:
        letters = st.parse_grid(request.form.get('letters', ''))
    except st.BoardError:
        return _back(error='Not a board: check the 48 letters, then approve again')
    if day is None:
        return _back(error='Pick a date')
    theme = clean_theme(request.form.get('theme', ''))
    lines = [line for line in request.form.get('answers', '').splitlines() if line.strip()]
    answer, count = None, None
    if lines:
        try:
            placed = st.tiling(letters, lines)
        except st.BoardError as e:
            return _back(error=f'The answers: {e}')
        answer, count = answer_text(placed), len(placed)
    else:
        raw = request.form.get('count', '').strip()
        if raw:
            try:
                count = int(raw)
            except ValueError:
                count = None
            if count not in COUNTS:
                return _back(error=f'The count is {COUNTS[0]} to {COUNTS[-1]}')
    top, version = None, None
    if answer is not None and not _answered_before(letters):
        # Only for the Accuracy tab: a first pass that fails is left out,
        # never a reason to lose the approval.
        try:
            result = _first_pass(letters, theme, count)
            if result is not None:
                top = json.dumps(st.first_pass(result), separators=(',', ':'))
                version = solver_version()
        except Exception as e:
            print(f"Error keeping the Strands first pass: {type(e).__name__}: {e}")
            top, version = None, None
    try:
        replaced = store_approval(day, letters, theme, count, answer, top, version)
    except Exception as e:
        print(f"Error approving Strands board: {e}")
        return _back(error='Database error')
    _forget_boards()
    what = 'your board and answer' if answer else 'your board (no answer yet)'
    instead = ', in place of your earlier board that date' if replaced else ''
    return _back(success=f"Approved {what} for {day:%m-%d}: it's served now{instead}")


@bp.route(ADMIN + '/unapprove_board', methods=['POST'])
@auth.login_required
def strands_unapprove_board():
    """Undo James's approval of a board, every date's: the players' boards
    and marks decide again, and none of them is touched."""
    letters = request.form.get('letters', '')
    if not _is_letters(letters):
        return _back(error='Not a board')
    try:
        removed = remove_approval(letters)
    except Exception as e:
        print(f"Error undoing Strands approval: {e}")
        return _back(error='Database error')
    if not removed:
        return _back(error='That board was not approved')
    _forget_boards()
    return _back(success="Approval undone: the players' boards and marks decide again")


@bp.route(ADMIN + '/remove_board', methods=['POST'])
@auth.login_required
def strands_remove_board():
    """Delete one date's entries of a board, approvals too: test boards, or junk."""
    letters = request.form.get('letters', '')
    played_on = request.form.get('played_on', '')
    if not (_is_letters(letters) and _DATE.fullmatch(played_on)):
        return _back(error='Not a board')
    try:
        removed = remove_board(letters, date.fromisoformat(played_on))
    except Exception as e:
        print(f"Error removing Strands board: {e}")
        return _back(error='Database error')
    _forget_boards()
    return _back(success=f"Removed {removed} entr{'y' if removed == 1 else 'ies'} of that board on {played_on}")
