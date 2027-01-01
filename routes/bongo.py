"""Bongo: the /bongo page and its solves, today's boards, word reports, and
/bongo_admin.

The solver (functions/bongo.py) works on the word list already in memory
(data.words) with Bongo's own crowd corrections; which words earn the game's
+30% comes from datasets/bongo_common.txt. Nothing is fetched at runtime: the
solver never contacts Puzzmo.

Today's boards. A board is 25 letters, their values, the x2 and x3 squares
and the bonus line, so the first players each day enter it for the players
after them, as on /cube_clear (whose rules these copy). A full board is
logged once a player solves it; once enough players (one per network) have
entered the same board that day, later players are offered it. Nothing is
guessed: every board served was entered by players, or by James, who approves
boards on /bongo_admin or enters his own on /bongo_admin/board.

The day is Puzzmo's: the date in America/Chicago, for every player, so a new
board starts at midnight Central everywhere. Only Puzzmo (and the newspapers
that carry its games) has Bongo: Yahoo doesn't (checked 2027-01-01), so there
is one board a day. For the first YESTERDAY_HOURS of a day, yesterday's board
is offered too.

Solves take about a second and mostly prove their board the best there is;
SOLVE_SECONDS stops the few that don't. They run one at a time and are kept
in a small memo, so the day's board is worked out once. James's approval may
take longer (ADMIN_SOLVE_SECONDS).

Memory: the packed word list is 0.2 MB and a solve uses 5 to 7 MB while it
runs (2027-01-01).

Word reports work as on /cube_clear (crowd.py): a ✗ on a word Bongo refused,
and "add it" for one it took that the list lacks. The corrections are Bongo's
own (the bongo_* tables), never another game's. A player can also say a word
did, or didn't, get the +30%: that only changes their own solve (`marks`).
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
from functions import bongo as bg
from functions.phrase_solver import is_blocked, load_blocklist
from helpers import ISO_DATE as _DATE
from helpers import ValidationError, json_object, make_schema_data, parse_iso_day, release_memory
from memo import DayMemo, days_around
from monitoring import alerts

bp = Blueprint('bongo', __name__)

PAGE = 'bongo.html'
PATH = '/bongo'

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

# The word list with Bongo's corrections (bg.Lexicon), as CrowdList.corrected
# keeps it: read again every 12 hours, or straight after a change.
_lexicon = {'value': None, 'expires': 0.0}
# Bumped by every change to the corrections, and a number for every build, as
# on /cube_clear (whose notes say what each guards against).
_words_gen = {'n': 0}
_builds = itertools.count(1)


class _Built(bg.Lexicon):
    """A built list carrying its build number, so a plan's memo key always
    names the list the plan was worked out on. A plain bg.Lexicon (tests put
    one in place) counts as build 0."""

    __slots__ = ('serial',)


def _forget_words():
    """Make the next get_lexicon() re-read the corrections. The plans go too:
    the memo keys on the list's build, so they could never be served again."""
    _words_gen['n'] += 1
    _lexicon['expires'] = 0.0
    with _plans_lock:
        _plans.clear()


BONGO_CROWD = crowd.CrowdList('bongo', on_change=_forget_words)


def _build_lexicon(invalid, added):
    """data.words minus the removed words plus the added ones, cut to what a
    row can hold, less the offensive ones (phrase_blocklist.txt): the page
    puts its words up as the answer."""
    source = (w for w in words if w not in invalid) if invalid else words
    fits = {w for w in itertools.chain(source, added) if isinstance(w, str) and bg.MIN_WORD <= len(w) <= bg.SIZE}
    blocklist = load_blocklist(os.path.join(data_folder, 'phrase_blocklist.txt'))
    lexicon = _Built((w for w in fits if not is_blocked(w.upper(), blocklist)),
                     bg.load_common(os.path.join(data_folder, 'bongo_common.txt')))
    lexicon.serial = next(_builds)
    return lexicon


def get_lexicon():
    """The word list with Bongo's own corrections applied. The raw list if
    the DB has never been reachable (crowd.CrowdList.corrected)."""
    gen = _words_gen['n']
    lexicon = BONGO_CROWD.corrected(_lexicon, _build_lexicon)
    if _words_gen['n'] != gen:
        _lexicon['expires'] = 0.0
    return lexicon


def page_context():
    """What the page template needs besides the SEO blob. Rendering the page
    never touches the database."""
    return {'data_ok': bool(words), 'size': bg.SIZE, 'min_word': bg.MIN_WORD, 'tray': bg.TILES,
            'max_value': bg.MAX_VALUE, 'min_line': bg.MIN_LINE, 'percent': bg.COMMON_PERCENT,
            'yesterday_hours': YESTERDAY_HOURS, 'max_exclude': MAX_EXCLUDE, 'max_marks': MAX_MARKS}


##### the page's requests #####

# Words a player has hidden with ✗, and words they marked as (not) getting the
# +30%, sent with each solve.
MAX_EXCLUDE = 200
MAX_MARKS = 200
_WORD = re.compile(r'[a-z]{%d,%d}' % (bg.MIN_WORD, bg.SIZE))
# The page's modes, kept in the vote log only.
PAGE_MODES = ('help', 'solve')

# Seconds a player's solve may search, and James's approval (Heroku drops a
# request at 30).
SOLVE_SECONDS = 2.5
ADMIN_SOLVE_SECONDS = 15.0
# While another solve holds the search, a request waits this long, then gets
# a quick answer of its own, not kept in the memo. The quick ones take turns
# too, so at most two searches hold memory at once.
WAIT_SECONDS = 3.0
QUICK_SECONDS = 0.5
# James's approval waits longer for its turn, but wait and search together
# must stay under Heroku's 30 seconds.
ADMIN_WAIT_SECONDS = 8.0
# Plans kept: the day's board, and it again without a word or two.
PLAN_MEMO = 32


def _board_from(data):
    """The board (functions/bongo.py) from a POST body's `board`, or
    ValidationError."""
    try:
        return bg.parse_board(data.get('board'))
    except bg.BoardError as e:
        raise ValidationError(str(e))


def _word_from(value, field='word'):
    word = value.strip().lower() if isinstance(value, str) else ''
    if not _WORD.fullmatch(word):
        raise ValidationError(f'{field} must be {bg.MIN_WORD} to {bg.SIZE} letters')
    return word


def _exclude_from(data):
    raw = data.get('exclude')
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or len(raw) > MAX_EXCLUDE:
        raise ValidationError('exclude must list words')
    return frozenset(_word_from(w, 'exclude') for w in raw)


def _marks_from(data):
    """{word: did Bongo give it the +30%?}, from the player's own game."""
    raw = data.get('marks')
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_MARKS or not all(isinstance(v, bool) for v in raw.values()):
        raise ValidationError('marks must say true or false for each word')
    return {_word_from(w, 'marks'): v for w, v in raw.items()}


# (board text, excluded, marks, list build) -> the plan as JSON text, under
# 1 KB each. Least recently used out first.
_plans = OrderedDict()
_plans_lock = threading.Lock()
# One full search at a time, and one quick one: a search uses a whole CPU,
# and the site runs one worker (Procfile).
_search_lock = threading.Lock()
_quick_lock = threading.Lock()


def _plan_key(board, exclude, marks, lexicon):
    return (bg.board_text(board), tuple(sorted(exclude)), tuple(sorted(marks.items())), getattr(lexicon, 'serial', 0))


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


def plan_for(board, exclude=frozenset(), marks=None, seconds=None, deeper=False):
    """The plan for a board: from the memo, else worked out under the search
    lock (SOLVE_SECONDS, unless `seconds`); a request that can't get the lock
    within WAIT_SECONDS gets a quick plan, not kept. `deeper` (James's
    approval) searches again unless the plan kept is proven the best, and
    never puts a worse one in its place."""
    seconds = SOLVE_SECONDS if seconds is None else seconds
    marks = marks or {}
    lexicon = get_lexicon()
    key = _plan_key(board, exclude, marks, lexicon)

    def kept():
        plan = _remembered(key)
        return plan if plan and (not deeper or plan['status'] != 'found') else None

    plan = kept()
    if plan is not None:
        return plan
    if _search_lock.acquire(timeout=ADMIN_WAIT_SECONDS if deeper else WAIT_SECONDS):
        try:
            plan = kept()
            if plan is None:
                plan = bg.plan(board, lexicon, word_pop, exclude, marks, seconds)
                before = _remembered(key)
                if before and before['points'] > plan['points']:
                    plan = before
                _remember(key, plan)
        finally:
            _search_lock.release()
            release_memory()
    else:
        with _quick_lock:
            plan = bg.plan(board, lexicon, word_pop, exclude, marks, QUICK_SECONDS)
        plan['quick'] = plan['status'] == 'found'
    return plan


def known_plan(board):
    """The plan for a board with nothing hidden or marked, if it's in the
    memo (the admin page shows it; it never searches)."""
    return _remembered(_plan_key(board, frozenset(), {}, get_lexicon()))


def solve_request(data):
    """The JSON the page renders: bg.plan() for the board sent."""
    return jsonify(plan=plan_for(_board_from(data), _exclude_from(data), _marks_from(data)))


##### boards: shape and storage #####

# When players' boards are served: this many players (one per network)
# entering the same board that day. Players are never told the number.
SERVE_NETWORKS = 2
# The most boards one day offers: James's approval first, then the players'.
TODAYS_BOARDS_MAX = 2
# Boards one player can log on one day: a few typo fixes, with room to spare.
BOARDS_PER_PLAYER_PER_DAY = 10
# 'typed' = entered by the player; 'edited' = loaded from today's boards,
# then changed. A board loaded and left as it is is never logged, so an
# offered board can't confirm itself.
BOARD_SOURCES = ('typed', 'edited')
# Live on /bongo from launch. False keeps logging boards but offers none
# (except on /bongo_admin/board).
BONGO_BOARDS_LIVE = True
# James's approval: a row of its own, with this as its source and its voter
# hash (a real one is 32 hex characters). One a day. Never a player.
APPROVAL = 'admin'
# How long a day's boards are reused before they're read again, and how long
# a failed read waits. One gunicorn worker, so the memo is the only copy.
BOARDS_CACHE_SECONDS = 60
READ_RETRY_SECONDS = 60
# For this many hours after midnight Central, yesterday's board is offered
# too, for players still finishing yesterday's puzzle (as on /typeshift).
YESTERDAY_HOURS = 3
# The longest a board can be as stored (bg.board_text): the width of the
# column in mysql_tables/bongo_boards.sql.
BOARD_LEN = 255

# The columns every read of bongo_boards returns, in this order.
_COLUMNS = 'board, source, voter_hash, played_on, updated_at, prefix_hash'
(BOARD, SOURCE, VOTER, PLAYED_ON, UPDATED, PREFIX) = range(6)


def _fetch(sql, params):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def rows_logged_between(first, last):
    """Every row logged between these days."""
    return _fetch(f"SELECT {_COLUMNS} FROM bongo_boards WHERE played_on BETWEEN %s AND %s", (first, last))


# How long a write waits for another of the same voter's to finish.
LOCK_SECONDS = 3


def _one_at_a_time(cursor, voter, day):
    """One of a voter's writes for a date at a time, so two of their requests
    can't both count the same rows and then both insert. Raises if the other
    keeps the lock LOCK_SECONDS."""
    return named_lock(cursor, f'bongo:{voter}:{day}', LOCK_SECONDS)


def store_board(day, voter, prefix, board, source):
    """Log one player's board; the same board again that day only updates
    their row. Inline, not on the write-behind queue: a missing table there
    would drop the rest of its batch, page visits included. Best-effort."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor), _one_at_a_time(cursor, voter, day):
            cursor.execute(
                "SELECT COUNT(*) FROM bongo_boards "
                "WHERE voter_hash = %s AND played_on = %s AND board <> %s",
                (voter, day, board))
            if cursor.fetchone()[0] >= BOARDS_PER_PLAYER_PER_DAY:
                return
            cursor.execute(
                """INSERT INTO bongo_boards (played_on, voter_hash, prefix_hash, board, source,
                       created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE source = new.source, prefix_hash = new.prefix_hash,
                       updated_at = new.updated_at""",
                (day, voter, prefix, board, source, now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('bongo_board_log_failed', exc=type(e).__name__, msg=e)


def store_approval(day, board):
    """Approve this board for `day`. One a day: this takes the place of
    James's approval of any other board that day. Both writes happen or
    neither. Returns how many other approvals it replaced. Raises: the admin
    page says whether it worked."""
    now = pst_now_str()
    with db_cursor() as (conn, cursor), _one_at_a_time(cursor, APPROVAL, day), transaction(conn, cursor):
        cursor.execute("DELETE FROM bongo_boards WHERE source = %s AND played_on = %s AND board <> %s",
                       (APPROVAL, day, board))
        replaced = cursor.rowcount
        cursor.execute(
            """INSERT INTO bongo_boards (played_on, voter_hash, board, source, created_at, updated_at)
               VALUES (%s, %s, %s, %s, %s, %s) AS new
               ON DUPLICATE KEY UPDATE updated_at = new.updated_at""",
            (day, APPROVAL, board, APPROVAL, now, now))
    return replaced


def remove_approval(board, day):
    """Take back James's approval of this board for `day`; players' rows,
    and his approvals of it on other days, stay. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM bongo_boards WHERE board = %s AND source = %s AND played_on = %s",
                       (board, APPROVAL, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


def remove_board(board, day):
    """Delete every entry of this board on `day`, the approval too: test
    boards, or junk. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM bongo_boards WHERE board = %s AND played_on = %s", (board, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


##### boards: what they add up to #####

def _networks(rows):
    """One row per network (crowd.one_per_network), from players' rows."""
    return crowd.one_per_network([row for row in rows if row[SOURCE] in BOARD_SOURCES], VOTER, PREFIX, UPDATED)


def _full_board(text):
    """A full board from its stored text (a form, a link, the table), or
    None."""
    try:
        board = bg.text_board(text)
    except bg.BoardError:
        return None
    return board if bg.is_full(board) and bg.board_text(board) == text else None


def consensus(rows):
    """What one board's rows from one day add up to: board (its text), data
    (as the page takes it, None for a damaged row), players (networks), why
    (None when settled by the approval or SERVE_NETWORKS players), approved,
    last_update."""
    approved = any(row[SOURCE] == APPROVAL for row in rows)
    players = len(_networks(rows))
    short = SERVE_NETWORKS - players
    why = None if approved or short <= 0 else f'needs {short} more player{"s" if short != 1 else ""}'
    board = _full_board(rows[0][BOARD])
    if board is None:
        # A damaged row (only a hand edit could store one): shown on the
        # admin page to remove, never offered.
        why = 'not a full board'
    return {
        'board': rows[0][BOARD],
        'data': bg.board_data(board) if board else None,
        'players': players,
        'why': why,
        'approved': approved,
        'last_update': max(row[UPDATED] for row in rows),
    }


def todays_boards(rows, day):
    """The boards to offer on `day`, and what the admin page shows about it.

    rows -- the bongo_boards rows logged on `day` (others are ignored).

    James's approval comes first, then the players' boards, most players
    first, at most TODAYS_BOARDS_MAX.

    Returns (boards, groups): boards is a list of {'board', 'approved'} for
    the page; groups is every board logged that day with its consensus and
    'served', most players first.
    """
    by_board = defaultdict(list)
    for row in rows:
        if row[PLAYED_ON] == day:
            by_board[row[BOARD]].append(row)
    groups = [dict(consensus(board_rows), served=False) for board_rows in by_board.values()]
    groups.sort(key=lambda g: (-g['players'], g['board']))
    ready = [g for g in groups if g['why'] is None]
    offered = [g for g in ready if g['approved']] + [g for g in ready if not g['approved']]
    boards = crowd.serve_top(offered, TODAYS_BOARDS_MAX, lambda g: {'board': g['data'], 'approved': g['approved']})
    return boards, groups


# The boards offered for a day, as the page gets them: read at most once a
# minute, and a failed read keeps the last boards (memo.py).
_boards = DayMemo(lambda day: todays_boards(rows_logged_between(day, day), day)[0], 'bongo_board_read_failed',
                  BOARDS_CACHE_SECONDS, READ_RETRY_SECONDS, prune=days_around(2))


def _forget_boards():
    """After an admin change: the next request reads the boards again."""
    _boards.forget()


def _reply(today, todays, yesterdays):
    """The `todays_boards` reply from today's boards and (an empty list
    after YESTERDAY_HOURS) yesterday's, leaving out any of yesterday's that
    is also today's."""
    offered = [b['board'] for b in todays]
    return {'boards': todays, 'yesterday': [b for b in yesterdays if b['board'] not in offered],
            'day': today.isoformat(), 'yesterday_day': (today - timedelta(days=1)).isoformat()}


def todays_reply(serve_dark=False):
    """The `todays_boards` action: the boards for Puzzmo's today and, in the
    first YESTERDAY_HOURS after midnight Central, yesterday's; plus today's
    date."""
    now = _game_now()
    today = now.date()
    if not (serve_dark or BONGO_BOARDS_LIVE):
        return jsonify(boards=[], yesterday=[], day=today.isoformat())
    todays = _boards.get(today)
    yesterdays = _boards.get(today - timedelta(days=1)) if now.hour < YESTERDAY_HOURS else []
    return jsonify(**_reply(today, todays, yesterdays))


def first_paint_reply():
    """The `todays_boards` reply as the last lookups in this process found
    the boards, fresh or not, for the page to draw its offer as it arrives
    (an offer that came later would push the page down, a layout shift);
    None until today's (and, early in the day, yesterday's) have been looked
    up. Never reads the database: the page still asks for the newest."""
    if not BONGO_BOARDS_LIVE:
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
    reply, stored or not: only a full board is kept."""
    board = _board_from(data)
    source = data.get('source')
    if source not in BOARD_SOURCES:
        raise ValidationError('source must be typed or edited')
    if not bg.is_full(board):
        return jsonify(status='success')
    day = _board_day(data.get('day'))
    if source == 'edited' and bg.board_data(board) in [b['board'] for b in _boards.get(day)]:
        # Changed and then changed back: still the board on offer, which
        # can't vote for itself.
        return jsonify(status='success')
    store_board(day, crowd.player_hash('bongo'), crowd.prefix_hash('bongo'), bg.board_text(board), source)
    return jsonify(status='success')


##### word reports #####

VOTE_ACTIONS = ('reject', 'restore', 'suggest_missing')


def puzzle_tag(board):
    """Which board a vote came from: bg.board_text with a colon between its
    parts (the colon is what makes the admin search look at boards)."""
    return bg.board_text(board).replace('/', ':')


def _fits_tray(word, board):
    """Can the tray spell the word, with the wild as one of its letters?
    Blocks junk."""
    short = sum(max(n - int(board.counts[ord(ch) - 97]), 0) for ch, n in Counter(word).items())
    return short <= 1


def handle_vote(data):
    """A crowd vote posted to /bongo. Every reply is the same whether or not
    the vote changed the list (see crowd.py)."""
    action = data.get('action')
    board = _board_from(data)
    tag = puzzle_tag(board)
    mode = data.get('mode') if data.get('mode') in PAGE_MODES else None
    word = _word_from(data.get('word'))

    if action == 'restore':
        # Tapping a hidden word back: takes back this player's ✗, if it
        # counted.
        BONGO_CROWD.retract_vote(word, 'invalid', tag, mode)
        return jsonify(status='success')

    if action == 'reject':
        # Only a word the list has and the tray can spell: anything else is
        # not a result this player could have been shown.
        if _fits_tray(word, board) and word in get_lexicon():
            BONGO_CROWD.record_vote(word, 'invalid', tag, mode)
        return jsonify(status='success')

    # suggest_missing: a word Bongo took that the list lacks.
    if not _fits_tray(word, board):
        raise ValidationError(f"{word.upper()} can't be spelled from this board's tiles")
    if word in get_lexicon():
        return jsonify(status='success', result='already_listed', word=word)
    BONGO_CROWD.record_vote(word, 'missing', tag, mode)
    return jsonify(status='success', result='recorded', word=word)


def handle_action(data, serve_dark=False):
    """A JSON body posted with an `action`: a board to log, today's boards,
    or a crowd vote. `serve_dark` (only /bongo_admin/board) offers boards
    even while BONGO_BOARDS_LIVE is off."""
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
def run_bongo():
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
        "Bongo Answers & Hints Today - Puzzmo Bongo Solver",
        "Stuck on Puzzmo's Bongo? Load or enter today's tiles for hints, or the highest-scoring board: "
        "all five words and the bonus word.",
        "https://www.jamesapplewhite.com/bongo"
    )
    log_page_visit(PAGE)
    return render_template(PAGE, schema_data=schema_data, boards_on=BONGO_BOARDS_LIVE,
                           first_reply=first_paint_reply(), post_url=PATH, approve=False, **page_context())


##### admin #####

ADMIN = '/bongo_admin'
ADMIN_TABS = ('boards', 'reports', 'invalid', 'added')
# The days the Today's Boards tab shows: the game's today, the two before,
# and tomorrow (approved ahead).
ADMIN_DAYS_BACK = 2


def _back(**message):
    """Back to /bongo_admin as the admin left it, with a message."""
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


def _plan_words(plan):
    return [w['word'] for w in plan['rows'] if w] + ([plan['bonus']['word']] if plan['bonus'] else [])


def _admin_days():
    """(days, error): the Today's Boards tab, newest day first."""
    today = _game_today()
    first, last = today - timedelta(days=ADMIN_DAYS_BACK), today + timedelta(days=1)
    try:
        rows = rows_logged_between(first, last)
    except Exception as e:
        print(f"Error loading bongo admin boards: {e}")
        return [], f'{type(e).__name__}: {e}'
    days = []
    day = last
    while day >= first:
        _offered, groups = todays_boards(rows, day)
        for g in groups:
            plan = known_plan(bg.parse_board(g['data'])) if g['data'] else None
            g['plan'] = ({'points': plan['points'], 'best': plan['status'] == 'best', 'words': _plan_words(plan)}
                         if plan else None)
        if groups:
            days.append({'day': day, 'groups': groups})
        day -= timedelta(days=1)
    return days, None


@bp.route(ADMIN)
@auth.login_required
def bongo_admin():
    """Recent boards to approve, what players have reported, and Bongo's
    corrected word list."""
    args = request.args.to_dict()
    args.setdefault('tab', 'boards')
    try:
        view, crowd_error = BONGO_CROWD.admin_view(args, request.path, tabs=ADMIN_TABS), None
    except Exception as e:
        print(f"Error loading bongo admin word lists: {e}")
        view = BONGO_CROWD.empty_view(ADMIN, args['tab'] if args['tab'] in ADMIN_TABS else 'boards')
        crowd_error = f'{type(e).__name__}: {e}'
    days, load_error = _admin_days()
    return render_template('bongo_admin.html', **view,
                           crowd_error=crowd_error, days=days, load_error=load_error,
                           boards_live=BONGO_BOARDS_LIVE, game_today=_game_today(),
                           serve_networks=SERVE_NETWORKS, todays_boards_max=TODAYS_BOARDS_MAX,
                           yesterday_hours=YESTERDAY_HOURS, admin_seconds=int(ADMIN_SOLVE_SECONDS))


@bp.route(ADMIN + '/board', methods=['GET', 'POST'])
@auth.login_required
def bongo_admin_board():
    """James's board entry: /bongo's own editor and solver, with a paste box
    and an Approve bar in place of logging. Its JSON posts are solves and
    today's boards; it never logs a board or a vote, so nothing here counts
    as a player. ?board= (from /bongo_admin) starts it with that board, and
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
        preload = _full_board(raw)
        if preload is None:
            load_error = 'Not a board: open one from the admin page'
    day = parse_iso_day(request.args.get('day', ''))
    return render_template(PAGE, schema_data=None, boards_on=True, first_reply=None, post_url=ADMIN + '/board',
                           approve=True, approve_day=day or _game_today(),
                           preload=bg.board_data(preload) if preload else None, load_error=load_error,
                           **page_context())


def _plan_note(plan):
    if plan['status'] == 'no_words':
        return 'no word fits the board'
    note = f"{plan['points']:,} points"
    if plan.get('quick'):
        return note + ' (another solve was running, so this is a quick one: approve again for the full search)'
    return note + (', the best there is' if plan['status'] == 'best' else f", and none can beat {plan['limit']:,}")


@bp.route(ADMIN + '/approve_typed_board', methods=['POST'])
@auth.login_required
def bongo_approve_typed_board():
    """Serve this board to players on `played_on`: one James entered on
    /bongo_admin/board, or Approve on a player's board. Works out its answer
    too, with the admin budget, for players to get from the memo."""
    day = parse_iso_day(request.form.get('played_on', ''))
    text = request.form.get('board', '')
    board = _full_board(text)
    if board is None:
        return _back(error=f'Not a board: check the {bg.TILES} letters, their points, the multipliers and the '
                           'bonus line, then approve again')
    if day is None:
        return _back(error='Pick a date')
    try:
        replaced = store_approval(day, text)
    except Exception as e:
        print(f"Error approving bongo board: {e}")
        return _back(error='Database error')
    _forget_boards()
    instead = ', in place of your earlier board that day' if replaced else ''
    try:
        note = _plan_note(plan_for(board, seconds=ADMIN_SOLVE_SECONDS, deeper=True))
    except Exception as e:
        print(f"Error working out the approved bongo board: {e}")
        note = "couldn't be worked out"
    return _back(success=f"Approved the board for {day:%m-%d}: it's served now{instead}. Answer: {note}")


@bp.route(ADMIN + '/unapprove_board', methods=['POST'])
@auth.login_required
def bongo_unapprove_board():
    """Undo James's approval of a board for one day: the players' boards
    decide again, and none of them is touched."""
    board = request.form.get('board', '')
    played_on = request.form.get('played_on', '')
    day = parse_iso_day(played_on) if _DATE.fullmatch(played_on) else None
    if _full_board(board) is None or day is None:
        return _back(error='Not a board')
    try:
        removed = remove_approval(board, day)
    except Exception as e:
        print(f"Error undoing bongo approval: {e}")
        return _back(error='Database error')
    if not removed:
        return _back(error='That board was not approved that day')
    _forget_boards()
    return _back(success="Approval undone: the players' boards decide again")


@bp.route(ADMIN + '/remove_board', methods=['POST'])
@auth.login_required
def bongo_remove_board():
    """Delete one day's entries of a board, the approval too: test boards, or
    junk. Takes the board as stored, so a damaged row can go too."""
    board = request.form.get('board')
    played_on = request.form.get('played_on', '')
    day = parse_iso_day(played_on) if _DATE.fullmatch(played_on) else None
    if day is None or not board or len(board) > BOARD_LEN:
        return _back(error='Not a board')
    try:
        removed = remove_board(board, day)
    except Exception as e:
        print(f"Error removing bongo board: {e}")
        return _back(error='Database error')
    _forget_boards()
    return _back(success=f"Removed {removed} entr{'y' if removed == 1 else 'ies'} of that board on {day}")


@bp.route(ADMIN + '/add_word', methods=['POST'])
@auth.login_required
def bongo_add_word():
    """Remove a word from Bongo's list ('invalid') or add one ('missing')."""
    return crowd.admin_add_word(BONGO_CROWD, _back)


@bp.route(ADMIN + '/remove_word', methods=['POST'])
@auth.login_required
def bongo_remove_word():
    """Undo an entry in either list, and reset that word's votes."""
    return crowd.admin_undo_word(BONGO_CROWD, _back)
