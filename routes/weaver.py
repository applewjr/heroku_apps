"""Weaver: the /weaver page and its solves, today's boards, word reports, and
/weaver_admin.

The solver (functions/weaver.py) finds the fewest-moves word ladder from the
start word to the end word over datasets/weaver_words.txt (SCOWL size 60, see
WEAVER_DATA.md) with Weaver's own crowd corrections, ranked by
data.word_pop. Nothing is fetched at runtime: the solver never contacts the
game. A player partway up the ladder types the word they're on, and the
solver climbs from there; that word is never logged.

Today's boards work as on /cube_clear (whose rules these copy): the first
players each day type the two words, and once enough players (one per
network) have entered the same pair, later players are offered it in one
tap. James's approval on /weaver_admin, or his own entry on
/weaver_admin/board, comes first. A pair first seen on an earlier day (an
archive replay) is offered only if approved for the day.

The day is Weaver's: its page script counts days from Date.now() minus five
hours, so a new puzzle comes at 05:00 UTC for every player, all year (9 PM
Pacific in winter, 10 PM in summer: there is no daylight saving shift). The
date is the UTC-5 calendar's (GAME_TZ). For the first YESTERDAY_HOURS of a
day, yesterday's board is offered too.

Word reports work as on /cube_clear (crowd.py): a ✗ on a ladder word Weaver
refused. The corrections are Weaver's own (the weaver_* tables). There's no
"add it" vote: a word a player types is no proof the game takes it, so
missing words are James's to add on /weaver_admin.
"""

import itertools
import os
import threading
import time
from collections import OrderedDict, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from data import data_folder, word_pop
from extensions import (INTERACTIVE_LIMITS, auth, db_cursor, limiter, log_page_visit, log_solve,
                        pst_now_str)
from functions import weaver as wv
from functions.phrase_solver import blocklist_hash, load_blocklist
from helpers import ISO_DATE as _DATE
from helpers import ValidationError, json_object, make_schema_data, parse_iso_day
from memo import DayMemo, days_around
from monitoring import alerts

bp = Blueprint('weaver', __name__)

PAGE = 'weaver.html'
PATH = '/weaver'
GAME = 'weaver'

# Weaver's calendar (see the module docstring): a fixed UTC-5, never DST.
GAME_TZ = timezone(timedelta(hours=-5))


def _game_now():
    """The time now in Weaver's calendar. A name of this module's own, so
    tests can set the clock."""
    return datetime.now(GAME_TZ)


def _game_today():
    """Today's date in Weaver's calendar."""
    return _game_now().date()


def puzzle_label(day):
    """'Weaver #1771, Wednesday, December 23'."""
    return f"Weaver #{wv.puzzle_number(day)}, {day:%A}, {day:%B} {day.day}"


##### the word list #####

WORDS_FILE = os.path.join(data_folder, 'weaver_words.txt')
# After a failed read of the word file, wait this long before trying again.
LOAD_RETRY_SECONDS = 300
_base = {'words': None, 'failed_at': 0.0}
_base_lock = threading.Lock()


def base_words():
    """The word file's words (about 7,600, read once), or None if it won't
    read."""
    if _base['words'] is not None:
        return _base['words']
    with _base_lock:
        if _base['words'] is None and time.time() - _base['failed_at'] > LOAD_RETRY_SECONDS:
            try:
                with open(WORDS_FILE, encoding='ascii') as fh:
                    found = frozenset(line.strip() for line in fh if line.strip() and not line.startswith('#'))
                if not found:
                    raise ValueError('the word file is empty')
                _base['words'] = found
            except Exception as e:
                _base['failed_at'] = time.time()
                alerts.alert_throttled('weaver_data_failed', sev='crit', exc=type(e).__name__, msg=e)
    return _base['words']


# The offensive-word list (datasets/phrase_blocklist.txt), read once: a
# ladder uses a word on it only when every shortest ladder needs one.
_blocklist = {'value': None}


def _blocked(candidates):
    """The words among `candidates` on the offensive-word list; none if the
    list won't load."""
    if _blocklist['value'] is None:
        try:
            _blocklist['value'] = load_blocklist(os.path.join(data_folder, 'phrase_blocklist.txt'))
        except OSError as e:
            alerts.alert_throttled('weaver_blocklist_failed', exc=type(e).__name__, msg=e)
            _blocklist['value'] = frozenset()
    return frozenset(w for w in candidates if blocklist_hash(w) in _blocklist['value'])


# The word list with Weaver's corrections, as CrowdList.corrected keeps it:
# read again every 12 hours, or straight after a change. A module memo, not
# SimpleCache, which would pickle a copy on every read.
_lexicon = {'value': None, 'expires': 0.0}
# Bumped by every change to the corrections: a build already reading when one
# lands is used once and not kept (as on /cube_clear).
_words_gen = {'n': 0}
# Every build gets a number of its own, so the solve memo never serves a
# ladder from an older list.
_builds = itertools.count(1)


class _Built(wv.Lexicon):
    """A built list carrying its build number (as on /cube_clear). A plain
    wv.Lexicon (tests put one in place) counts as build 0."""

    __slots__ = ('serial',)


def _forget_words():
    """Make the next get_lexicon() re-read the corrections, and drop the
    solves worked out on the old list."""
    _words_gen['n'] += 1
    _lexicon['expires'] = 0.0
    _forget_solves()


WEAVER_CROWD = crowd.CrowdList(GAME, on_change=_forget_words)


def _build_lexicon(invalid, added):
    """The word file minus the removed words plus the added ones."""
    words = (base_words() - invalid) | added if invalid or added else base_words()
    lexicon = _Built.build(words, word_pop, _blocked(words))
    lexicon.serial = next(_builds)
    return lexicon


def get_lexicon():
    """The word list with Weaver's own corrections applied (the plain file
    if the database has never been reachable), or None if the word file
    won't read."""
    if base_words() is None:
        return None
    gen = _words_gen['n']
    lexicon = WEAVER_CROWD.corrected(_lexicon, _build_lexicon)
    if _words_gen['n'] != gen:
        _lexicon['expires'] = 0.0
    return lexicon


def page_context():
    """What the page template needs besides the SEO blob. Rendering the page
    never touches the database."""
    return {'data_ok': base_words() is not None, 'yesterday_hours': YESTERDAY_HOURS,
            'puzzle_zero': wv.PUZZLE_ZERO.isoformat(), 'max_exclude': MAX_EXCLUDE}


##### the page's requests #####

# Words a player has hidden with ✗, sent with each solve so it leaves them out.
MAX_EXCLUDE = 50
# The page's modes, kept in the vote log only.
PAGE_MODES = ('help', 'solve')
# Solves kept: the day's board (with and without the words players hid) and
# the words players are on. A solve is a few ms, so no lock: the memo saves
# the work for the many players of one board.
SOLVE_MEMO = 64


def _board_from(data):
    """(start, end, current) from a POST body, or ValidationError."""
    try:
        return wv.parse_board(data.get('start'), data.get('end'), data.get('current'))
    except wv.BoardError as e:
        raise ValidationError(str(e))


def _word_from(value, field='word'):
    word = value.strip().lower() if isinstance(value, str) else ''
    if not (len(word) in wv.LENGTHS and word.isascii() and word.isalpha()):
        raise ValidationError(f'{field} must be a word of 4 or 5 letters')
    return word


def _exclude_from(data):
    raw = data.get('exclude')
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or len(raw) > MAX_EXCLUDE:
        raise ValidationError(f'exclude must list at most {MAX_EXCLUDE} words')
    return frozenset(_word_from(w, 'exclude') for w in raw)


_solves = OrderedDict()
_solves_lock = threading.Lock()


def _forget_solves():
    with _solves_lock:
        _solves.clear()


def solve_board(lexicon, start, end, current=None, exclude=frozenset()):
    """functions/weaver.py solve() on `lexicon`, from the memo if there."""
    key = (start, end, current, tuple(sorted(exclude)), getattr(lexicon, 'serial', 0))
    with _solves_lock:
        if key in _solves:
            _solves.move_to_end(key)
            return _solves[key]
    result = wv.solve(lexicon, start, end, current, exclude)
    with _solves_lock:
        _solves[key] = result
        while len(_solves) > SOLVE_MEMO:
            _solves.popitem(last=False)
    return result


def solve_request(data):
    """The JSON the page renders: solve() for the board, from the word the
    player is on if they gave one."""
    start, end, current = _board_from(data)
    exclude = _exclude_from(data)
    lexicon = get_lexicon()
    if lexicon is None:
        return jsonify(error='The solver is unavailable right now. Please try again in a few minutes.'), 503
    return jsonify(solve_board(lexicon, start, end, current, exclude))


##### boards: shape and storage #####

# When players' boards are served: this many players (one per network)
# entering the same pair that day. Players are never told the number.
SERVE_NETWORKS = 2
# A pair this many networks entered on an earlier day was that day's puzzle:
# not served as a later day's unless James approves it for that day.
PAST_MIN_NETWORKS = 2
# The most boards one day offers: James's approval first, then the players'.
TODAYS_BOARDS_MAX = 2
# Boards one player can log on one day: a few typo fixes, with room to spare.
BOARDS_PER_PLAYER_PER_DAY = 10
# 'typed' = entered by the player; 'edited' = loaded from today's boards,
# then changed. A board loaded and left as it is is never logged, so an
# offered board can't confirm itself.
BOARD_SOURCES = ('typed', 'edited')
# Live on /weaver from launch. False keeps logging boards but offers none
# (except on /weaver_admin/board).
WEAVER_BOARDS_LIVE = True
# James's approval: a row of its own, with this as its source and its voter
# hash (a real one is 32 hex characters). One a day. Never a player.
APPROVAL = 'admin'
# How long a day's boards are reused before they're read again, and how long
# a failed read waits. One gunicorn worker, so the memo is the only copy.
BOARDS_CACHE_SECONDS = 60
READ_RETRY_SECONDS = 60
# For this many hours after Weaver's new day starts (05:00 UTC), yesterday's
# boards are offered too, for players still finishing yesterday's puzzle.
YESTERDAY_HOURS = 3
# A board as stored: 'rain:snow', at most 5 + 1 + 5 characters.
BOARD_LEN = 2 * wv.LENGTHS[-1] + 1
# How long a write waits for another of the same voter's to finish.
LOCK_SECONDS = 3

# The columns every read of weaver_boards returns, in this order.
_COLUMNS = 'board, source, voter_hash, played_on, updated_at, prefix_hash'
(BOARD, SOURCE, VOTER, PLAYED_ON, UPDATED, PREFIX) = range(6)


def _fetch(sql, params):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def rows_logged_between(first, last):
    """Every row, any date, for each board logged between these days."""
    return _fetch(
        f"SELECT {_COLUMNS} FROM weaver_boards WHERE board IN "
        "(SELECT board FROM weaver_boards WHERE played_on BETWEEN %s AND %s)",
        (first, last))


@contextmanager
def _one_at_a_time(cursor, voter, day):
    """Hold a database lock on one voter's rows for one date, so two of their
    requests (or James's two approvals) can't both count the same rows and
    then both insert (routes/cube_clear.py). Raises if another request keeps
    it LOCK_SECONDS."""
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


def store_board(day, voter, prefix, board, source):
    """Log one player's board; the same board again that day only updates
    their row. Inline, not on the write-behind queue: a missing table there
    would drop the rest of its batch, page visits included. Best-effort."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor), _one_at_a_time(cursor, voter, day):
            cursor.execute(
                "SELECT COUNT(*) FROM weaver_boards WHERE voter_hash = %s AND played_on = %s AND board <> %s",
                (voter, day, board))
            if cursor.fetchone()[0] >= BOARDS_PER_PLAYER_PER_DAY:
                return
            cursor.execute(
                """INSERT INTO weaver_boards (played_on, voter_hash, prefix_hash, board, source,
                       created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE source = new.source, prefix_hash = new.prefix_hash,
                       updated_at = new.updated_at""",
                (day, voter, prefix, board, source, now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('weaver_board_log_failed', exc=type(e).__name__, msg=e)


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
            cursor.execute("DELETE FROM weaver_boards WHERE voter_hash = %s AND played_on = %s AND board <> %s",
                           (APPROVAL, day, board))
            replaced = cursor.rowcount
            cursor.execute(
                """INSERT INTO weaver_boards (played_on, voter_hash, board, source, created_at, updated_at)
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
        cursor.execute("DELETE FROM weaver_boards WHERE board = %s AND voter_hash = %s AND played_on = %s",
                       (board, APPROVAL, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


def remove_board(board, day):
    """Delete every entry of this board on `day`, approvals too: test boards,
    or junk. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM weaver_boards WHERE board = %s AND played_on = %s", (board, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


##### boards: what they add up to #####

def _text_board(value):
    """A board from a form, a link or a row ('rain:snow', any case), as
    stored, or None."""
    if not isinstance(value, str) or len(value) > BOARD_LEN + 10:
        return None
    try:
        return wv.board_key(*wv.split_key(value))
    except wv.BoardError:
        return None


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


def _offer(board, approved):
    start, end = wv.split_key(board)
    return {'board': board, 'start': start, 'end': end, 'approved': approved}


def todays_boards(rows, day):
    """The boards to offer on `day`, and what the admin page shows about it
    (routes/cube_clear.py todays_boards, whose rules these are).

    rows -- every weaver_boards row (any date) for each board logged on
            `day`.

    Returns (boards, groups): boards is a list of {'board', 'start', 'end',
    'approved'} for the page; groups is every board logged that day with its
    consensus, 'first_seen' and 'served', most players first.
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
            result['why'] = 'not a board'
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
        boards.append(_offer(g['board'], g['approved']))
    return boards, groups


# The boards offered for a day, as the page gets them: read at most once a
# minute, and a failed read keeps the last boards (memo.py).
_boards = DayMemo(lambda day: todays_boards(rows_logged_between(day, day), day)[0],
                  'weaver_board_read_failed', BOARDS_CACHE_SECONDS, READ_RETRY_SECONDS,
                  prune=days_around(2))


def _forget_boards():
    """After an admin change: the next request reads the boards again."""
    _boards.forget()


def _reply(today, todays, yesterdays):
    """The `todays_boards` reply from today's boards and (an empty list
    after YESTERDAY_HOURS) yesterday's, leaving out any of yesterday's that
    is also today's."""
    offered = {b['board'] for b in todays}
    yesterday = today - timedelta(days=1)
    return {'boards': todays, 'yesterday': [b for b in yesterdays if b['board'] not in offered],
            'day': today.isoformat(), 'number': wv.puzzle_number(today),
            'yesterday_day': yesterday.isoformat(), 'yesterday_number': wv.puzzle_number(yesterday)}


def todays_reply(serve_dark=False):
    """The `todays_boards` action: the boards for Weaver's today and, in the
    first YESTERDAY_HOURS of its day, yesterday's; plus today's date and
    number."""
    now = _game_now()
    today = now.date()
    if not (serve_dark or WEAVER_BOARDS_LIVE):
        return jsonify(**_reply(today, [], []))
    todays = _boards.get(today)
    yesterdays = _boards.get(today - timedelta(days=1)) if now.hour < YESTERDAY_HOURS else []
    return jsonify(**_reply(today, todays, yesterdays))


def first_paint_reply():
    """The `todays_boards` reply as the last lookups in this process found
    the boards, fresh or not, for the page to draw its offer as it arrives
    (an offer that came later would push the board down, a layout shift);
    None until today's (and, early in the day, yesterday's) have been looked
    up. Never reads the database: the page still asks for the newest."""
    if not WEAVER_BOARDS_LIVE:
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
    """The day a logged board belongs to: the page's `day` (Weaver's date
    when the player started the board) if that is today or yesterday in
    Weaver's calendar, else today. Never a reason to refuse a log."""
    today = _game_today()
    day = parse_iso_day(value)
    return day if day is not None and today - timedelta(days=1) <= day <= today else today


def log_board(data):
    """A board a player uses, sent once per version of it: the start and end
    words only, never the word they're on. Always the same reply, stored or
    not: only a board with a ladder is kept."""
    start, end, _current = _board_from(data)
    source = data.get('source')
    if source not in BOARD_SOURCES:
        raise ValidationError('source must be typed or edited')
    lexicon = get_lexicon()
    if lexicon is None or solve_board(lexicon, start, end)['status'] != 'ok':
        return jsonify(status='success')
    day = _board_day(data.get('day'))
    board = wv.board_key(start, end)
    if source == 'edited' and board in {b['board'] for b in _boards.get(day)}:
        # Changed and then changed back: still the board on offer, which
        # can't vote for itself.
        return jsonify(status='success')
    store_board(day, crowd.player_hash(GAME), crowd.prefix_hash(GAME), board, source)
    return jsonify(status='success')


##### word reports #####

VOTE_ACTIONS = ('reject', 'restore')


def handle_vote(data):
    """A crowd vote posted to /weaver: a ✗ on a ladder word Weaver refused,
    or taking one back. Every reply is the same whether or not the vote
    changed the list (see crowd.py)."""
    action = data.get('action')
    start, end, current = _board_from(data)
    tag = wv.board_key(start, end)
    mode = data.get('mode') if data.get('mode') in PAGE_MODES else None
    word = _word_from(data.get('word'))
    if action == 'reject':
        # Only a listed word of the board's length that isn't one of its own:
        # anything else can't be a ladder word this player was shown.
        lexicon = get_lexicon()
        if (lexicon is not None and len(word) == len(start) and word not in (start, end, current)
                and word in lexicon):
            WEAVER_CROWD.record_vote(word, 'invalid', tag, mode)
        return jsonify(status='success')
    # restore: tapping a hidden word back takes back this player's ✗, if it
    # counted.
    WEAVER_CROWD.retract_vote(word, 'invalid', tag, mode)
    return jsonify(status='success')


def handle_action(data, serve_dark=False):
    """A JSON body posted with an `action`: a board to log, today's boards,
    or a crowd vote. `serve_dark` (only /weaver_admin/board) offers boards
    even while WEAVER_BOARDS_LIVE is off."""
    action = data.get('action')
    if action == 'log_board':
        return log_board(data)
    if action == 'todays_boards':
        return todays_reply(serve_dark)
    if action in VOTE_ACTIONS:
        return handle_vote(data)
    raise ValidationError('unknown action')


TITLE = "Weaver Answers & Hints Today - Daily Weaver Word Ladder Solver"
DESCRIPTION = ("Stuck on today's Weaver? Enter the start and end words for hints one rung at a time, "
               "or the whole ladder in the fewest moves. Partway? Start from the word you're on.")


@bp.route(PATH, methods=['GET', 'POST'])
@limiter.limit(INTERACTIVE_LIMITS)
def run_weaver():
    """The page, a solve, or an `action` (a board to log, today's boards, a
    word report)."""
    if request.method == 'POST':
        data = json_object()
        if 'action' in data:
            return handle_action(data)
        response = solve_request(data)
        log_solve(PAGE, data)
        return response
    schema_data = make_schema_data(TITLE, DESCRIPTION, "https://www.jamesapplewhite.com/weaver")
    log_page_visit(PAGE)
    return render_template(PAGE, schema_data=schema_data, title=TITLE, description=DESCRIPTION,
                           boards_on=WEAVER_BOARDS_LIVE, first_reply=first_paint_reply(),
                           today_label=puzzle_label(_game_today()), post_url=PATH, approve=False,
                           **page_context())


##### admin #####

ADMIN = '/weaver_admin'
ADMIN_TABS = ('boards', 'reports', 'invalid', 'added')
# The days the Today's Boards tab shows: the game's today and the two before.
ADMIN_DAYS_BACK = 2


def _back(**message):
    """Back to /weaver_admin as the admin left it, with a message."""
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


def _fewest(board):
    """The solver's fewest moves and ladder for a board, for the admin page:
    {'moves', 'ladder'}, or None if it has none or the list won't load."""
    lexicon = get_lexicon()
    if lexicon is None:
        return None
    try:
        result = solve_board(lexicon, *wv.split_key(board))
    except wv.BoardError:
        return None
    return {'moves': result['moves'], 'ladder': result['ladder']} if result['status'] == 'ok' else None


def _admin_days():
    """(days, error): the Today's Boards tab, newest day first."""
    today = _game_today()
    first = today - timedelta(days=ADMIN_DAYS_BACK)
    try:
        rows = rows_logged_between(first, today)
    except Exception as e:
        print(f"Error loading weaver admin boards: {e}")
        return [], f'{type(e).__name__}: {e}'
    days = []
    day = today
    while day >= first:
        _offered, groups = todays_boards(rows, day)
        for g in groups:
            g['fewest'] = _fewest(g['board'])
        if groups:
            days.append({'day': day, 'label': puzzle_label(day), 'groups': groups})
        day -= timedelta(days=1)
    return days, None


@bp.route(ADMIN)
@auth.login_required
def weaver_admin():
    """Recent boards to approve, what players have reported, and Weaver's
    corrected word list."""
    args = request.args.to_dict()
    args.setdefault('tab', 'boards')
    try:
        view, crowd_error = WEAVER_CROWD.admin_view(args, request.path, tabs=ADMIN_TABS), None
    except Exception as e:
        print(f"Error loading weaver admin word lists: {e}")
        view = WEAVER_CROWD.empty_view(ADMIN, args['tab'] if args['tab'] in ADMIN_TABS else 'boards')
        crowd_error = f'{type(e).__name__}: {e}'
    days, load_error = _admin_days()
    return render_template('weaver_admin.html', **view,
                           crowd_error=crowd_error, days=days, load_error=load_error,
                           boards_live=WEAVER_BOARDS_LIVE, game_today=_game_today(),
                           serve_networks=SERVE_NETWORKS, todays_boards_max=TODAYS_BOARDS_MAX,
                           yesterday_hours=YESTERDAY_HOURS, data_ok=page_context()['data_ok'])


@bp.route(ADMIN + '/board', methods=['GET', 'POST'])
@auth.login_required
def weaver_admin_board():
    """James's board entry: /weaver's own editor and solver, with an Approve
    bar in place of logging. Its JSON posts are solves and today's boards; it
    never logs a board or a vote, so nothing here counts as a player. ?board=
    (from /weaver_admin) starts it with that board, and ?day= is the Approve
    date."""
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
    return render_template(PAGE, schema_data=None, title=TITLE, description=DESCRIPTION, boards_on=True,
                           first_reply=None, today_label=None, post_url=ADMIN + '/board', approve=True,
                           approve_day=day or _game_today(),
                           preload=list(wv.split_key(preload)) if preload else None, load_error=load_error,
                           **page_context())


@bp.route(ADMIN + '/approve_typed_board', methods=['POST'])
@auth.login_required
def weaver_approve_typed_board():
    """Serve this board to players on `played_on`: one James entered on
    /weaver_admin/board, or Approve on a player's board."""
    day = parse_iso_day(request.form.get('played_on', ''))
    board = _text_board(request.form.get('board', ''))
    if board is None:
        return _back(error='Not a board: check the start and end words, then approve again')
    if day is None:
        return _back(error='Pick a date')
    try:
        replaced = store_approval(day, board)
    except Exception as e:
        print(f"Error approving weaver board: {e}")
        return _back(error='Database error')
    _forget_boards()
    instead = ', in place of your earlier board that day' if replaced else ''
    fewest = _fewest(board)
    note = f"fewest {fewest['moves']} moves" if fewest else 'no ladder in our list'
    return _back(success=f"Approved {board.upper()} for {day:%m-%d}: it's served now{instead}. Solver: {note}")


@bp.route(ADMIN + '/unapprove_board', methods=['POST'])
@auth.login_required
def weaver_unapprove_board():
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
        print(f"Error undoing weaver approval: {e}")
        return _back(error='Database error')
    if not removed:
        return _back(error='That board was not approved that day')
    _forget_boards()
    return _back(success="Approval undone: the players' boards decide again")


@bp.route(ADMIN + '/remove_board', methods=['POST'])
@auth.login_required
def weaver_remove_board():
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
        print(f"Error removing weaver board: {e}")
        return _back(error='Database error')
    _forget_boards()
    return _back(success=f"Removed {removed} entr{'y' if removed == 1 else 'ies'} of that board on {day}")


@bp.route(ADMIN + '/add_word', methods=['POST'])
@auth.login_required
def weaver_add_word():
    """Remove a word from Weaver's list ('invalid') or add one ('missing')."""
    return crowd.admin_add_word(WEAVER_CROWD, _back)


@bp.route(ADMIN + '/remove_word', methods=['POST'])
@auth.login_required
def weaver_remove_word():
    """Undo an entry in either list, and reset that word's votes."""
    return crowd.admin_undo_word(WEAVER_CROWD, _back)
