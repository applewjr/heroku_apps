"""Contexto: the /contexto page and its solves, today's word, word reports,
and /contexto_admin.

The solver (functions/contexto.py) works on our own word data
(datasets/contexto_vectors.npy and contexto_words.npz) with Contexto's own
crowd corrections. Nothing is fetched at runtime: the solver never contacts
Contexto.

Contexto shows each guess's position in its ranked list, 1 being the secret
word. It doesn't say which word model it ranks with, and ours is close but
not the same, so positions can't name the word the way Semantle's scores do:
the solver suggests words to try that fit the positions so far.

Today's word. Every player of one game has the same secret word, and a
player who reaches #1 names it, so the first players each day solve it for
the players after them: later players on the same game are offered it, one
tap, and get hints for it. A word is logged only when the player's own #1
row names it, never when it came from the offer. Once SERVE_NETWORKS players
(one per network) have reached the same word for a game, and more than
reached any other word, it's offered. James can approve a game's word on
/contexto_admin, and his approval wins.

The day is each player's own: Contexto's game N is the player's local date,
N days after 2022-09-18, so a new game comes at the player's own midnight
(read from its page script, 2026-12-20). The page sends its local date
(`played_on`), and a game is stored by that date.

Word reports work as on /semantle (crowd.py): a ✗ on a word the page
suggested that Contexto turned down ("too common", or not a word it knows).
A removed word is never suggested again. Allow ('missing') keeps a word in
for good. The corrections are Contexto's own (the contexto_* tables).
"""

import hashlib
import json
import os
import re
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, timedelta

from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from data import data_folder
from extensions import (INTERACTIVE_LIMITS, auth, db_cursor, limiter, log_page_visit, log_solve,
                        pst_now_str)
from functions import contexto as cx
from helpers import ISO_DATE as _DATE
from helpers import (ValidationError, json_object, make_schema_data, pacific_today, parse_iso_day,
                     parse_played_on, release_memory)
from monitoring import alerts

bp = Blueprint('contexto', __name__)

PAGE = 'contexto.html'
PATH = '/contexto'

# Contexto's calendar (see the module docstring): game N is this date plus N
# days, in each player's own time zone.
FIRST_DAY = date(2022, 9, 18)


def _pacific_today():
    """The site's own date. A name of this module's own, so tests can set
    the day."""
    return pacific_today()


def number_of(day):
    """Contexto's game number for a player's local date."""
    return (day - FIRST_DAY).days


def _player_day(value):
    """The player's own date from the page, or None if it's missing or can't
    be today anywhere on Earth (a wrong clock). ValidationError if it isn't
    a date."""
    if value is None or value == '':
        return None
    return parse_played_on(value, _pacific_today())


##### solver data #####

WORDS_FILE = 'contexto_words.npz'
VECTORS_FILE = 'contexto_vectors.npy'
# A module memo, not SimpleCache, which would pickle a copy on every read.
_static = {'data': None, 'failed_at': 0.0, 'version': None}
_load_lock = threading.Lock()
# After a failed load, wait this long before trying again.
LOAD_RETRY_SECONDS = 300


def get_data():
    """The shipped word data, read once per process (the vectors are
    memory-mapped). None if it won't load; the page then says the solver is
    unavailable."""
    if _static['data'] is not None:
        return _static['data']
    with _load_lock:
        if _static['data'] is None and time.time() - _static['failed_at'] > LOAD_RETRY_SECONDS:
            try:
                _static['data'] = cx.Data.from_files(os.path.join(data_folder, WORDS_FILE),
                                                     os.path.join(data_folder, VECTORS_FILE))
                release_memory()
            except Exception as e:
                _static['failed_at'] = time.time()
                alerts.alert_throttled('contexto_data_failed', sev='crit', exc=type(e).__name__, msg=e)
    return _static['data']


def solver_version():
    """A short code for the solver in this process: a hash of the engine's
    code and its word list, so it changes whenever either does. Logged with
    each solve."""
    if _static['version'] is None:
        h = hashlib.sha1()
        for path in (cx.__file__, os.path.join(data_folder, WORDS_FILE)):
            try:
                with open(path, 'rb') as fh:
                    h.update(fh.read())
            except OSError:
                h.update(b'missing')
        _static['version'] = h.hexdigest()[:10]
    return _static['version']


##### word corrections #####

# The words Contexto turns down, as CrowdList.corrected keeps them: read
# again every 12 hours, or straight after a change.
_corrections = {'value': None, 'expires': 0.0}


def _forget_words():
    _corrections['expires'] = 0.0


CONTEXTO_CROWD = crowd.CrowdList('contexto', on_change=_forget_words)


def _build_removed(invalid, added):
    """Removed words, less the ones James allowed."""
    return frozenset(invalid - added)


def removed_words():
    """Words never suggested: the crowd's and James's removals, less his
    Allow list. Empty if the database has never been reachable."""
    return CONTEXTO_CROWD.corrected(_corrections, _build_removed)


##### the page's requests #####

MAX_ROWS_IN = 200
# Words a player hid with ✗, sent with each solve so it suggests others.
MAX_EXCLUDE = 100
_WORD = re.compile(r'[a-z]{1,%d}' % cx.MAX_WORD)
# What the page showed a word as, kept in the vote log only.
PAGE_MODES = ('try', 'hint')


def _word_from(value, field='word'):
    word = value.strip().lower() if isinstance(value, str) else ''
    if not _WORD.fullmatch(word):
        raise ValidationError(f'{field} must be letters only')
    return word


def _rows_from(data):
    """[(word, position or None)] from the body's `rows`: each {word,
    position}, the position a whole number from 1 (the secret word)."""
    raw = data.get('rows')
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_ROWS_IN:
        raise ValidationError(f'rows must be a list of up to {MAX_ROWS_IN}')
    rows = []
    for r in raw:
        if not isinstance(r, dict):
            raise ValidationError('each row must be {word, position}')
        word = _word_from(r.get('word'))
        pos = r.get('position')
        if pos is None or pos == '':
            rows.append((word, None))
            continue
        if isinstance(pos, bool) or not isinstance(pos, (str, int)):
            raise ValidationError('a position must be a whole number')
        parsed = cx.parse_position(str(pos))
        if parsed is None:
            raise ValidationError(f'a position must be a whole number from 1 to {cx.MAX_POSITION}')
        rows.append((word, parsed))
    return rows


def _exclude_from(data):
    raw = data.get('exclude')
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or len(raw) > MAX_EXCLUDE:
        raise ValidationError('exclude must list words')
    return frozenset(_word_from(w, 'exclude') for w in raw)


def _offer_fits(word, rows):
    """Do the player's rows allow this word as their game's? Not if they
    reached #1 with another word, or typed this one and it wasn't #1."""
    for w, pos in rows:
        if pos is None:
            continue
        if pos == 1 and w != word:
            return False
        if w == word and pos != 1:
            return False
    return True


def solve(d, rows, day, use_day=None, exclude=frozenset()):
    """The reply for these rows, on the player's game `day`. `use_day`: a
    day whose word is on offer that the player tapped; the answer is that
    word unless their rows say it isn't theirs. `exclude`: words the player
    hid, never suggested to them. Returns (reply, answer source: 'offer',
    'guesses' or None)."""
    removed = removed_words() | exclude
    ids = [cx.lookup(d, w) for w, _p in rows]
    reply = {'number': number_of(day), 'answer': None, 'hints': None, 'try': [], 'split': False, 'opener': None,
             'mismatch': False, 'offer_gone': False, 'source': None, 'best': None,
             'rows': [{'known': i >= 0, 'as': d.word(i) if i >= 0 and d.word(i) != w else None}
                      for (w, _p), i in zip(rows, ids)]}

    answer, source = None, None
    top = next((w for w, p in rows if p == 1), None)
    if top is not None:
        answer, source = top, 'guesses'
    elif use_day is not None:
        # The day's word as offered now. Gone (James undid it, say, or
        # offers are off, and a page saved from before still asks): solve
        # from the rows. There, but the player's rows say otherwise: they
        # are on another game, so their rows win.
        offered = _word_for(use_day) if CONTEXTO_WORDS_LIVE else None
        if not offered:
            reply['offer_gone'] = True
        elif _offer_fits(offered, rows):
            answer, source = offered, 'offer'
        else:
            reply['mismatch'] = True

    known = [(i, p) for (_w, p), i in zip(rows, ids) if p is not None and i >= 0]
    best = min((p for _i, p in known if p > 1), default=None)
    reply['best'] = best
    if answer is not None:
        reply['status'] = 'solved'
        reply['answer'] = answer
        reply['source'] = source
        a = cx.lookup(d, answer)
        if a >= 0:
            reply['hints'] = cx.hints(d, a, played=[i for i in ids if i >= 0], best=best, removed=removed)
        return reply, source

    played = [i for i in ids if i >= 0]
    if not known:
        reply['status'] = 'empty'
        guessed = {w for w, _p in rows}
        reply['opener'] = next((w for w in (cx.opener(number_of(day) + k) for k in range(len(cx.OPENERS)))
                                if w not in guessed and w not in removed), None)
        return reply, None
    tries, split = cx.suggest(d, known, played, removed)
    reply['status'] = 'need_more'
    reply['try'] = [d.word(i) for i in tries]
    reply['split'] = split
    return reply, None


def solve_request(data):
    """The JSON the page renders (see solve). A #1 word in the player's own
    rows is logged for their game's day, unless the page says it already
    logged that answer (`logged`)."""
    d = get_data()
    if d is None:
        return jsonify(status='unavailable')
    rows = _rows_from(data)
    own_day = _player_day(data.get('played_on'))
    day = own_day or _pacific_today()
    use_day = None
    if data.get('use_day') is not None:
        use_day = _player_day(data.get('use_day'))
        if use_day is None:
            raise ValidationError("use_day must be a day some player is on")
    reply, source = solve(d, rows, use_day or day, use_day, _exclude_from(data))
    if source == 'guesses' and own_day is not None and data.get('logged') != reply['answer']:
        store_answer(own_day, crowd.player_hash('contexto'), crowd.prefix_hash('contexto'), reply['answer'],
                     _guesses_json(rows))
    return jsonify(reply)


# The most guesses kept with a logged answer.
MAX_KEPT_ROWS = 200


def _guesses_json(rows):
    """The solved game's rows, for tuning the solver from real games."""
    kept = [[w, p] for w, p in rows if p is not None][:MAX_KEPT_ROWS]
    return json.dumps(kept, separators=(',', ':'))


def parse_request(data):
    """Pasted text (Contexto's guess list) as rows for the page to fill."""
    text = data.get('text')
    if not isinstance(text, str):
        raise ValidationError('text must be a string')
    return jsonify(rows=[{'word': w, 'position': p} for w, p in cx.parse_guesses(text)])


##### today's word: shape and storage #####

# When players' answers are served: this many players (one per network)
# reaching the same word for a game, and more than reached any other word.
# Players are never told the number.
SERVE_NETWORKS = 2
# A word this many networks reached on an earlier game's day was that
# game's (a past game finished late, or played from Contexto's archive): not
# served for a later day unless James approves it for that day.
PAST_MIN_NETWORKS = 2
# Answers one player can log for one day: a few archive games, with room.
ANSWERS_PER_PLAYER_PER_DAY = 10
# Live on /contexto from launch. False keeps logging answers but offers none.
CONTEXTO_WORDS_LIVE = True
# James's approval: a row of its own, with this as its source and its voter
# hash (a real one is 32 hex characters). One a day. Never a player.
APPROVAL = 'admin'
SOURCE_GUESSES = 'guesses'
BOARDS_CACHE_SECONDS = 60
READ_RETRY_SECONDS = 300

# The columns every read of contexto_boards returns, in this order.
_COLUMNS = 'word, source, voter_hash, played_on, updated_at, prefix_hash'
(WORD, SOURCE, VOTER, PLAYED_ON, UPDATED, PREFIX) = range(6)


def _fetch(sql, params):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def rows_logged_between(first, last):
    """Every row, any date, for each word logged between these days."""
    return _fetch(
        f"SELECT {_COLUMNS} FROM contexto_boards WHERE word IN "
        "(SELECT word FROM contexto_boards WHERE played_on BETWEEN %s AND %s)",
        (first, last))


LOCK_SECONDS = 3


@contextmanager
def _one_at_a_time(cursor, voter, day):
    """Hold a database lock on one voter's rows for one date, so two of their
    requests (or James's two approvals) can't both count the same rows and
    then both insert (routes/semantle.py). Raises if another request keeps
    it LOCK_SECONDS."""
    name = f'contexto:{voter}:{day}'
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


def store_answer(day, voter, prefix, word, guesses):
    """Log one player's #1 word, with their game's rows; the same word again
    that day only updates their row. Inline and best-effort, as on
    /semantle."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor), _one_at_a_time(cursor, voter, day):
            cursor.execute(
                "SELECT COUNT(*) FROM contexto_boards WHERE voter_hash = %s AND played_on = %s AND word <> %s",
                (voter, day, word))
            if cursor.fetchone()[0] >= ANSWERS_PER_PLAYER_PER_DAY:
                return
            cursor.execute(
                """INSERT INTO contexto_boards (played_on, voter_hash, prefix_hash, word, source, solver_version,
                       guesses, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE prefix_hash = new.prefix_hash, solver_version = new.solver_version,
                       guesses = new.guesses, updated_at = new.updated_at""",
                (day, voter, prefix, word, SOURCE_GUESSES, solver_version(), guesses, now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('contexto_answer_log_failed', exc=type(e).__name__, msg=e)


def store_approval(day, word):
    """Approve this word for `day`, in place of any other James approved
    that day. Both writes happen or neither. Returns how many other words'
    approvals it replaced. Raises: the admin page says whether it worked."""
    now = pst_now_str()
    with db_cursor() as (conn, cursor), _one_at_a_time(cursor, APPROVAL, day):
        cursor.execute("START TRANSACTION")
        try:
            cursor.execute("DELETE FROM contexto_boards WHERE voter_hash = %s AND played_on = %s AND word <> %s",
                           (APPROVAL, day, word))
            replaced = cursor.rowcount
            cursor.execute(
                """INSERT INTO contexto_boards (played_on, voter_hash, word, source, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE updated_at = new.updated_at""",
                (day, APPROVAL, word, APPROVAL, now, now))
            conn.commit()
        except Exception:
            try:
                cursor.execute("ROLLBACK")
            except Exception:
                pass
            raise
    return replaced


def remove_approval(word, day):
    """Take back James's approval of this word for `day`. Returns how many
    rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM contexto_boards WHERE word = %s AND voter_hash = %s AND played_on = %s",
                       (word, APPROVAL, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


def remove_answer(word, day):
    """Delete every entry of this word on `day`, approvals too: test entries
    or junk. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM contexto_boards WHERE word = %s AND played_on = %s", (word, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


##### today's word: what the rows add up to #####

def _networks(rows):
    return crowd.one_per_network([r for r in rows if r[SOURCE] == SOURCE_GUESSES], VOTER, PREFIX, UPDATED)


def first_seen(rows):
    """The first day this word was a game's: the earliest James approved it
    for, or that PAST_MIN_NETWORKS networks reached it on."""
    by_day = defaultdict(list)
    for row in rows:
        by_day[row[PLAYED_ON]].append(row)
    for day in sorted(by_day):
        day_rows = by_day[day]
        if any(r[SOURCE] == APPROVAL for r in day_rows) or len(_networks(day_rows)) >= PAST_MIN_NETWORKS:
            return day
    return None


def todays_word(rows, day):
    """The word to offer for `day`'s game, and what the admin page shows
    about it.

    rows -- every contexto_boards row (any date) for each word logged on `day`

    James's approval for the day wins. Otherwise the word the most networks
    reached that day, if SERVE_NETWORKS or more did and no other word ties
    it. A past game's word (first seen before `day`) is never served
    without his approval.

    Returns (word or None, groups): groups is every word logged that day
    with players, approved, first_seen, last_update, why (None when served
    or ready) and served, the served word first.
    """
    by_word = defaultdict(list)
    for row in rows:
        by_word[row[WORD]].append(row)
    groups = []
    for word, word_rows in by_word.items():
        on_day = [r for r in word_rows if r[PLAYED_ON] == day]
        if not on_day:
            continue
        approved = any(r[SOURCE] == APPROVAL for r in on_day)
        players = len(_networks(on_day))
        seen = first_seen(word_rows)
        why = None
        if not approved:
            short = SERVE_NETWORKS - players
            if seen is not None and seen < day:
                why = f"a past game's word, first seen {seen:%m-%d}"
            elif short > 0:
                why = f'needs {short} more player{"s" if short != 1 else ""}'
        groups.append({'word': word, 'players': players, 'approved': approved,
                       'first_seen': seen or min(r[PLAYED_ON] for r in word_rows),
                       'last_update': max(r[UPDATED] for r in on_day), 'why': why, 'served': False})
    groups.sort(key=lambda g: (not g['approved'], -g['players'], g['word']))
    served = None
    approved = [g for g in groups if g['approved']]
    if approved:
        served = approved[0]
    else:
        today_words = [g for g in groups if not (g['why'] or '').startswith("a past game")]
        ready = [g for g in today_words if g['why'] is None]
        if ready:
            top = ready[0]
            if any(g is not top and g['players'] >= top['players'] for g in today_words):
                for g in today_words:
                    if g['players'] == top['players'] and g['why'] is None:
                        g['why'] = 'tied with another word'
            else:
                served = top
    if served is not None:
        served['served'] = True
    return (served['word'] if served else None), groups


# day -> (expires, word or None), time.monotonic().
_words_cache = {}
_words_gen = {'n': 0}
_words_lock = threading.Lock()


def _forget_boards():
    """After an admin change: the next request reads the day's word again."""
    with _words_lock:
        _words_gen['n'] += 1
        _words_cache.clear()


def _word_for(day):
    """The word offered for `day`, or None. From the memo while fresh, else
    read again; never raises (routes/semantle.py)."""
    with _words_lock:
        now = time.monotonic()
        entry = _words_cache.get(day)
        if entry is not None and now < entry[0]:
            return entry[1]
        if entry is not None:
            entry = _words_cache[day] = (now + 15, entry[1])
        gen = _words_gen['n']
    ok = False
    try:
        word = todays_word(rows_logged_between(day, day), day)[0]
        expires = time.monotonic() + BOARDS_CACHE_SECONDS
        ok = True
    except Exception as e:
        alerts.alert_throttled('contexto_answer_read_failed', exc=type(e).__name__, msg=e)
        word = entry[1] if entry is not None else None
        expires = time.monotonic() + READ_RETRY_SECONDS
    with _words_lock:
        if _words_gen['n'] == gen and (ok or _words_cache.get(day) is entry):
            _words_cache[day] = (expires, word)
        for old in [k for k in list(_words_cache) if abs((k - day).days) > 3]:
            _words_cache.pop(old, None)
    return word


def _offer(day):
    """The offer as the page gets it: the day and game number, never the
    word itself."""
    return {'day': day.isoformat(), 'number': number_of(day)}


def todays_reply(data):
    """The `todays_word` action: whether the word for the player's own game
    (their local date, `played_on`) is known."""
    day = _player_day(data.get('played_on')) or _pacific_today()
    if not CONTEXTO_WORDS_LIVE:
        return jsonify(offers=[], day=day.isoformat(), number=number_of(day))
    offers = [_offer(day)] if _word_for(day) else []
    return jsonify(offers=offers, day=day.isoformat(), number=number_of(day))


def first_paint_reply():
    """The days whose word the last lookups in this process found, around
    the site's own date, for the page to draw its offer as it arrives (no
    layout shift): the page keeps only its own local date's. None until any
    was looked up. Never reads the database."""
    if not CONTEXTO_WORDS_LIVE:
        return None
    today = _pacific_today()
    days = [today + timedelta(days=k) for k in (-1, 0, 1)]
    # A copy, under the lock: an admin change can clear the memo meanwhile.
    with _words_lock:
        seen = [(d, _words_cache[d]) for d in days if d in _words_cache]
    if not seen:
        return None
    return {'offers': [_offer(d) for d, entry in seen if entry[1]], 'looked': [d.isoformat() for d, _entry in seen]}


##### word reports #####

VOTE_ACTIONS = ('reject', 'restore')


def handle_vote(data):
    """A ✗ posted to /contexto. Counts only for a word the page could have
    suggested (one in the list it suggests from, not already removed); every
    reply is the same whether or not the vote changed anything (crowd.py)."""
    action = data.get('action')
    word = _word_from(data.get('word'))
    mode = data.get('kind') if data.get('kind') in PAGE_MODES else None
    day = _player_day(data.get('played_on')) or _pacific_today()
    puzzle = str(number_of(day))
    if action == 'restore':
        CONTEXTO_CROWD.retract_vote(word, 'invalid', puzzle, mode)
        return jsonify(status='success')
    d = get_data()
    i = d.index(word) if d is not None else -1
    if i >= 0 and d.suggestable(i) and word not in removed_words():
        CONTEXTO_CROWD.record_vote(word, 'invalid', puzzle, mode)
    return jsonify(status='success')


def handle_action(data):
    action = data.get('action')
    if action == 'todays_word':
        return todays_reply(data)
    if action == 'parse':
        return parse_request(data)
    if action in VOTE_ACTIONS:
        return handle_vote(data)
    raise ValidationError('unknown action')


def page_context():
    """What the page template needs besides the SEO blob. Never touches the
    database (the word data is a local file)."""
    today = _pacific_today()
    return {'data_ok': get_data() is not None, 'max_rows': MAX_ROWS_IN, 'first_day': FIRST_DAY.isoformat(),
            'max_position': cx.MAX_POSITION, 'opener': cx.opener(number_of(today))}


@bp.route(PATH, methods=['GET', 'POST'])
@limiter.limit(INTERACTIVE_LIMITS)
def run_contexto():
    """The page, a solve, or an `action` (today's word, pasted guesses, a
    word report)."""
    if request.method == 'POST':
        data = json_object()
        if 'action' in data:
            return handle_action(data)
        response = solve_request(data)
        log_solve(PAGE, data)
        return response
    schema_data = make_schema_data(
        "Contexto Hints & Answer Today - Contexto Solver",
        "Stuck on Contexto? Type your guesses and their positions for words to try next, or get hints and "
        "the answer once other players have found today's word.",
        "https://www.jamesapplewhite.com/contexto"
    )
    log_page_visit(PAGE)
    return render_template(PAGE, schema_data=schema_data, offers_on=CONTEXTO_WORDS_LIVE,
                           first_reply=first_paint_reply(), post_url=PATH, **page_context())


##### admin #####

ADMIN = '/contexto_admin'
ADMIN_TABS = ('today', 'reports', 'invalid', 'added')
# The days the Today's Word tab shows and James may change: the site's own
# date, the day after (players ahead of Pacific) and two before.
ADMIN_DAYS_BACK = 2
ADMIN_DAYS_AHEAD = 1


def _back(**message):
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


def _admin_days():
    """(days, error): the Today's Word tab, newest day first."""
    today = _pacific_today()
    first, last = today - timedelta(days=ADMIN_DAYS_BACK), today + timedelta(days=ADMIN_DAYS_AHEAD)
    try:
        rows = rows_logged_between(first, last)
    except Exception as e:
        print(f"Error loading contexto admin words: {e}")
        return [], f'{type(e).__name__}: {e}'
    days = []
    day = last
    while day >= first:
        _word, groups = todays_word(rows, day)
        days.append({'day': day, 'number': number_of(day), 'groups': groups, 'today': day == today})
        day -= timedelta(days=1)
    return days, None


@bp.route(ADMIN)
@auth.login_required
def contexto_admin():
    """The day's word to approve, what players have reported, and Contexto's
    corrected word list."""
    args = request.args.to_dict()
    args.setdefault('tab', 'today')
    try:
        view, crowd_error = CONTEXTO_CROWD.admin_view(args, request.path, tabs=ADMIN_TABS), None
    except Exception as e:
        print(f"Error loading contexto admin word lists: {e}")
        view = CONTEXTO_CROWD.empty_view(ADMIN, args['tab'] if args['tab'] in ADMIN_TABS else 'today')
        crowd_error = f'{type(e).__name__}: {e}'
    days, load_error = _admin_days()
    today = _pacific_today()
    return render_template('contexto_admin.html', **view,
                           crowd_error=crowd_error, days=days, load_error=load_error,
                           words_live=CONTEXTO_WORDS_LIVE, game_today=today, game_number=number_of(today),
                           serve_networks=SERVE_NETWORKS, data_ok=get_data() is not None)


def _admin_word(value):
    """A word James typed: one lower-case word in the solver's list, or None."""
    word = value.strip().lower() if isinstance(value, str) else ''
    if not _WORD.fullmatch(word):
        return None
    d = get_data()
    return word if d is not None and d.index(word) >= 0 else None


def _admin_day(value):
    """A day the admin page may change: from ADMIN_DAYS_BACK before the
    site's date to ADMIN_DAYS_AHEAD after."""
    day = parse_iso_day(value) if isinstance(value, str) and _DATE.fullmatch(value) else None
    today = _pacific_today()
    ok = day is not None and today - timedelta(days=ADMIN_DAYS_BACK) <= day <= today + timedelta(days=ADMIN_DAYS_AHEAD)
    return day if ok else None


@bp.route(ADMIN + '/approve_word', methods=['POST'])
@auth.login_required
def contexto_approve_word():
    """Serve this word as `played_on`'s answer: one James typed (his own
    game's), or Approve on a players' word."""
    raw = request.form.get('word', '')
    word = _admin_word(raw)
    if word is None:
        shown = raw.strip()[:30] or 'nothing'
        return _back(error=f"Not one word from the solver's list: {shown}. Check the spelling, then approve again")
    day = _admin_day(request.form.get('played_on', ''))
    if day is None:
        return _back(error='Pick a day from this page')
    try:
        replaced = store_approval(day, word)
    except Exception as e:
        print(f"Error approving contexto word: {e}")
        return _back(error='Database error')
    _forget_boards()
    instead = ', in place of your earlier word that day' if replaced else ''
    return _back(success=f"Approved {word.upper()} for #{number_of(day)} ({day:%m-%d}): it's served now{instead}")


@bp.route(ADMIN + '/unapprove_word', methods=['POST'])
@auth.login_required
def contexto_unapprove_word():
    """Undo James's approval for one day: the players' answers decide again.
    Takes the word as stored (letters only), as Remove does, so an approval
    of a word the list no longer has can be undone too."""
    word = (request.form.get('word') or '').strip().lower()
    day = _admin_day(request.form.get('played_on', ''))
    if day is None or not _WORD.fullmatch(word):
        return _back(error='Not a word and day from this page')
    try:
        removed = remove_approval(word, day)
    except Exception as e:
        print(f"Error undoing contexto approval: {e}")
        return _back(error='Database error')
    if not removed:
        return _back(error='That word was not approved that day')
    _forget_boards()
    return _back(success="Approval undone: the players' answers decide again")


@bp.route(ADMIN + '/remove_answer', methods=['POST'])
@auth.login_required
def contexto_remove_answer():
    """Delete one day's entries of a word, approvals too. Takes the word as
    stored (letters only), so one the list no longer has can go too."""
    word = (request.form.get('word') or '').strip().lower()
    day = _admin_day(request.form.get('played_on', ''))
    if day is None or not _WORD.fullmatch(word):
        return _back(error='Not a word and day from this page')
    try:
        removed = remove_answer(word, day)
    except Exception as e:
        print(f"Error removing contexto answer: {e}")
        return _back(error='Database error')
    _forget_boards()
    return _back(success=f"Removed {removed} entr{'y' if removed == 1 else 'ies'} of {word.upper()} on {day}")


@bp.route(ADMIN + '/add_word', methods=['POST'])
@auth.login_required
def contexto_add_word():
    """Remove a word ('invalid': Contexto turns it down) or allow one
    ('missing': keep it whatever the reports say)."""
    return crowd.admin_add_word(CONTEXTO_CROWD, _back)


@bp.route(ADMIN + '/remove_word', methods=['POST'])
@auth.login_required
def contexto_remove_word():
    """Undo an entry in either list, and reset that word's votes."""
    return crowd.admin_undo_word(CONTEXTO_CROWD, _back)
