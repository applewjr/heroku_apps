"""Semantle: the /semantle page and its solves, today's word, word reports,
and /semantle_admin.

The solver (functions/semantle.py) works on our own word data
(datasets/semantle_vectors.npy and semantle_words.npz) with Semantle's own
crowd corrections. Nothing is fetched at runtime: the solver never contacts
Semantle.

Today's word. Every Semantle player has the same secret word all day, and a
player's own scores name it (two scores usually do), so the first players
each day solve it for the players after them: later players are offered it,
one tap, and get hints for it without typing a score. A solve is logged only
when the player's own scores name the word, never when it came from the
offer. Once SERVE_NETWORKS players (one per network) have solved the same
word that day, and more than solved any other word, it's offered. James can
approve the day's word on /semantle_admin, and his approval wins.

The day is Semantle's: a new puzzle at 8 PM New York time for every player.
Its page works the date out in America/New_York and counts the hours before
20:00 as the day before (read 2026-11-28; its FAQ says the same). For the
first YESTERDAY_HOURS of a new puzzle, yesterday's word is offered too.

Word reports work as on /cube_clear (crowd.py): a ✗ on a word the page
suggested (a guess or a hint) that Semantle didn't know. A removed word is
never suggested again, nor named as an answer. Allow ('missing') keeps a
word in for good. The corrections are Semantle's own (the semantle_*
tables), never another game's.
"""

import hashlib
import os
import re
import threading
import time
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta

import pytz
from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from data import data_folder
from extensions import (INTERACTIVE_LIMITS, auth, db_cursor, limiter, log_page_visit, log_solve,
                        pst_now_str)
from functions import semantle as sm
from helpers import ISO_DATE as _DATE
from helpers import ValidationError, json_object, make_schema_data, parse_iso_day, release_memory
from monitoring import alerts

bp = Blueprint('semantle', __name__)

PAGE = 'semantle.html'
PATH = '/semantle'

# Semantle's calendar (see the module docstring).
GAME_TZ = pytz.timezone('America/New_York')
ROLLOVER_HOUR = 20
# Game 1 was this day's puzzle; the game number counts days from it.
FIRST_DAY = date(2022, 1, 29)


def _game_now():
    """The time now in New York. A name of this module's own, so tests can
    set the clock."""
    return datetime.now(GAME_TZ)


def day_of(now):
    """The puzzle day at New York time `now`: the date, or the day before
    until 8 PM."""
    return now.date() if now.hour >= ROLLOVER_HOUR else now.date() - timedelta(days=1)


def _game_today():
    return day_of(_game_now())


def number_of(day):
    """Semantle's game number for a puzzle day."""
    return (day - FIRST_DAY).days + 1


def _hours_in(now):
    """Whole hours since the day's puzzle came out."""
    return (now.hour - ROLLOVER_HOUR) % 24


##### solver data #####

WORDS_FILE = 'semantle_words.npz'
VECTORS_FILE = 'semantle_vectors.npy'
# A module memo, not SimpleCache, which would pickle a copy on every read.
_static = {'data': None, 'failed_at': 0.0, 'version': None}
_load_lock = threading.Lock()
# After a failed load, wait this long before trying again.
LOAD_RETRY_SECONDS = 300


def get_data():
    """The shipped word data, read once per process (the vectors are
    memory-mapped, so this costs well under 1 MB). None if it won't load;
    the page then says the solver is unavailable."""
    if _static['data'] is not None:
        return _static['data']
    with _load_lock:
        if _static['data'] is None and time.time() - _static['failed_at'] > LOAD_RETRY_SECONDS:
            try:
                _static['data'] = sm.Data.from_files(os.path.join(data_folder, WORDS_FILE),
                                                     os.path.join(data_folder, VECTORS_FILE))
                release_memory()
            except Exception as e:
                _static['failed_at'] = time.time()
                alerts.alert_throttled('semantle_data_failed', sev='crit', exc=type(e).__name__, msg=e)
    return _static['data']


def solver_version():
    """A short code for the solver in this process: a hash of the engine's
    code and its word list, so it changes whenever either does. Logged with
    each solve."""
    if _static['version'] is None:
        h = hashlib.sha1()
        for path in (sm.__file__, os.path.join(data_folder, WORDS_FILE)):
            try:
                with open(path, 'rb') as fh:
                    h.update(fh.read())
            except OSError:
                h.update(b'missing')
        _static['version'] = h.hexdigest()[:10]
    return _static['version']


##### word corrections #####

# The words Semantle doesn't know, as CrowdList.corrected keeps them: read
# again every 12 hours, or straight after a change.
_corrections = {'value': None, 'expires': 0.0}


def _forget_words():
    _corrections['expires'] = 0.0


SEMANTLE_CROWD = crowd.CrowdList('semantle', on_change=_forget_words)


def _build_removed(invalid, added):
    """Removed words, less the ones James allowed."""
    return frozenset(invalid - added)


def removed_words():
    """Words never suggested or named: the crowd's and James's removals,
    less his Allow list. Empty if the database has never been reachable."""
    return SEMANTLE_CROWD.corrected(_corrections, _build_removed)


##### the page's requests #####

MAX_ROWS_IN = 200
# Words a player hid with ✗, sent with each solve so it suggests others.
MAX_EXCLUDE = 100
_WORD = re.compile(r'[a-z]{1,%d}' % sm.MAX_WORD)
# What the page showed a word as, kept in the vote log only.
PAGE_MODES = ('guess', 'hint')


def _word_from(value, field='word'):
    word = value.strip().lower() if isinstance(value, str) else ''
    if not _WORD.fullmatch(word):
        raise ValidationError(f'{field} must be letters only')
    return word


def _rows_from(data):
    """[(word, score or None, decimals)] from the body's `rows`: each
    {word, score}, the score as typed (a string, so its decimals count)."""
    raw = data.get('rows')
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_ROWS_IN:
        raise ValidationError(f'rows must be a list of up to {MAX_ROWS_IN}')
    rows = []
    for r in raw:
        if not isinstance(r, dict):
            raise ValidationError('each row must be {word, score}')
        word = _word_from(r.get('word'))
        score = r.get('score')
        if score is None or score == '':
            rows.append((word, None, 0))
            continue
        if isinstance(score, bool) or not isinstance(score, (str, int, float)):
            raise ValidationError('a score must be a number')
        parsed = sm.parse_score(str(score))
        if parsed is None:
            raise ValidationError('a score must be a number from -100 to 100')
        rows.append((word, parsed[0], parsed[1]))
    return rows


def _exclude_from(data):
    raw = data.get('exclude')
    if raw is None:
        return frozenset()
    if not isinstance(raw, list) or len(raw) > MAX_EXCLUDE:
        raise ValidationError('exclude must list words')
    return frozenset(_word_from(w, 'exclude') for w in raw)


def _fits(d, answer, scored):
    """Does every scored row the list knows match this answer?"""
    for word, score, decimals in scored:
        i = sm.lookup(d, word)
        if i < 0:
            continue
        if i == answer:
            if score < 100.0 - sm.tolerance(d, decimals):
                return False
        elif abs(sm.score(d, i, answer) - score) > sm.tolerance(d, decimals):
            return False
    return True


def _day_from(value):
    """The day a solve belongs to: the page's `day` (Semantle's day when the
    player started) if that is today or yesterday, else today."""
    today = _game_today()
    day = parse_iso_day(value) if isinstance(value, str) else None
    return day if day is not None and today - timedelta(days=1) <= day <= today else today


def solve(d, rows, use_day=None, exclude=frozenset()):
    """The reply for these rows. `use_day`: a day whose word is on offer that
    the player tapped; the answer is that word unless their scores say it
    isn't theirs. `exclude`: words the player hid, never suggested to them.
    Returns (reply, answer source: 'offer', 'scores' or None)."""
    removed = removed_words() | exclude
    scored = [r for r in rows if r[1] is not None]
    ids = [sm.lookup(d, w) for w, _s, _d in rows]
    today = _game_today()
    reply = {'number': number_of(today), 'answer': None, 'hints': None, 'left': None, 'next': None,
             'opener': None, 'odd_row': None, 'mismatch': False, 'offer_gone': False, 'source': None,
             'rows': [{'known': i >= 0, 'as': d.word(i) if i >= 0 and d.word(i) != w else None,
                       'expected': None} for (w, _s, _d), i in zip(rows, ids)]}

    answer, source = None, None
    if use_day is not None:
        # The day's word as offered now. Gone (James undid it, say, or
        # offers are off, and a page saved from before still asks): solve
        # from the scores. There, but the player's scores say otherwise:
        # they are on another puzzle, so their scores win.
        offered = _word_for(use_day) if SEMANTLE_WORDS_LIVE else None
        a = d.index(offered) if offered else -1
        if a < 0:
            reply['offer_gone'] = True
        elif _fits(d, a, scored):
            answer, source = a, 'offer'
        else:
            reply['mismatch'] = True
    known_scored = [r for r, i in zip(rows, ids) if r[1] is not None and i >= 0]
    got = sm.fit(d, scored, removed) if known_scored and answer is None else None
    if got is not None and len(got['survivors']) == 1:
        answer, source = int(got['survivors'][0]), 'scores'

    if answer is not None:
        reply['status'] = 'solved'
        reply['answer'] = d.word(answer)
        reply['source'] = source
        for row, value in zip(reply['rows'], sm.expected(d, answer, ids)):
            row['expected'] = value
        best = max((s for (_w, s, _dec), i in zip(rows, ids) if s is not None and i >= 0 and i != answer),
                   default=None)
        reply['hints'] = sm.hints(d, answer, played=[i for i in ids if i >= 0], best=best, removed=removed)
        return reply, source

    if got is None:
        reply['status'] = 'empty'
        guessed = {w for w, _s, _d in rows}
        reply['opener'] = next((w for w in (sm.opener(number_of(today) + k) for k in range(len(sm.OPENERS)))
                                if w not in guessed and w not in removed), None)
        return reply, None
    survivors = got['survivors']
    if not len(survivors):
        reply['status'] = 'no_fit'
        # fit numbers the scored rows only; the page numbers all of them.
        if got['odd_row'] is not None:
            reply['odd_row'] = [k for k, r in enumerate(rows) if r[1] is not None][got['odd_row']]
        return reply, None
    reply['status'] = 'need_more'
    reply['left'] = int(len(survivors))
    shut = [i for i in ids if i >= 0] + [i for i in (d.index(w) for w in removed) if i >= 0]
    guess = sm.next_guess(d, survivors, shut)
    reply['next'] = d.word(guess) if guess is not None else None
    return reply, None


def solve_request(data):
    """The JSON the page renders (see solve). A solve the player's own scores
    settled is logged for today's word, unless the page says it already
    logged that answer (`logged`)."""
    d = get_data()
    if d is None:
        return jsonify(status='unavailable')
    rows = _rows_from(data)
    use_day = None
    if data.get('use_day') is not None:
        use_day = parse_iso_day(data.get('use_day')) if isinstance(data.get('use_day'), str) else None
        today = _game_today()
        if use_day is None or not today - timedelta(days=1) <= use_day <= today:
            raise ValidationError('use_day must be today or yesterday')
    reply, source = solve(d, rows, use_day, _exclude_from(data))
    if source == 'scores' and data.get('logged') != reply['answer']:
        store_answer(_day_from(data.get('day')), crowd.player_hash('semantle'), crowd.prefix_hash('semantle'),
                     reply['answer'])
    return jsonify(reply)


def parse_request(data):
    """Pasted text (Semantle's guess list) as rows for the page to fill."""
    text = data.get('text')
    if not isinstance(text, str):
        raise ValidationError('text must be a string')
    return jsonify(rows=[{'word': w, 'score': s} for w, s in sm.parse_guesses(text)])


##### today's word: shape and storage #####

# When players' answers are served: this many players (one per network)
# solving the same word that day, and more than solved any other word.
# Players are never told the number.
SERVE_NETWORKS = 2
# A word this many networks solved on an earlier day was that day's puzzle
# (an archive game, or yesterday's, finished late): not served as a later
# day's unless James approves it for that day. Semantle's words don't repeat.
PAST_MIN_NETWORKS = 2
# Answers one player can log on one day: a few archive games, with room.
ANSWERS_PER_PLAYER_PER_DAY = 10
# Live on /semantle from launch. False keeps logging answers but offers none.
SEMANTLE_WORDS_LIVE = True
# James's approval: a row of its own, with this as its source and its voter
# hash (a real one is 32 hex characters). One a day. Never a player.
APPROVAL = 'admin'
SOURCE_SCORES = 'scores'
BOARDS_CACHE_SECONDS = 60
READ_RETRY_SECONDS = 300
# For this many hours after the new puzzle, yesterday's word is offered too,
# for players still finishing yesterday's.
YESTERDAY_HOURS = 3

# The columns every read of semantle_boards returns, in this order.
_COLUMNS = 'word, source, voter_hash, played_on, updated_at, prefix_hash'
(WORD, SOURCE, VOTER, PLAYED_ON, UPDATED, PREFIX) = range(6)


def _fetch(sql, params):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def rows_logged_between(first, last):
    """Every row, any date, for each word logged between these days."""
    return _fetch(
        f"SELECT {_COLUMNS} FROM semantle_boards WHERE word IN "
        "(SELECT word FROM semantle_boards WHERE played_on BETWEEN %s AND %s)",
        (first, last))


LOCK_SECONDS = 3


@contextmanager
def _one_at_a_time(cursor, voter, day):
    """Hold a database lock on one voter's rows for one date, so two of their
    requests (or James's two approvals) can't both count the same rows and
    then both insert (routes/cube_clear.py). Raises if another request keeps
    it LOCK_SECONDS."""
    name = f'semantle:{voter}:{day}'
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


def store_answer(day, voter, prefix, word):
    """Log one player's solved word; the same word again that day only
    updates their row. Inline and best-effort, as on /cube_clear."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor), _one_at_a_time(cursor, voter, day):
            cursor.execute(
                "SELECT COUNT(*) FROM semantle_boards WHERE voter_hash = %s AND played_on = %s AND word <> %s",
                (voter, day, word))
            if cursor.fetchone()[0] >= ANSWERS_PER_PLAYER_PER_DAY:
                return
            cursor.execute(
                """INSERT INTO semantle_boards (played_on, voter_hash, prefix_hash, word, source, solver_version,
                       created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE prefix_hash = new.prefix_hash, solver_version = new.solver_version,
                       updated_at = new.updated_at""",
                (day, voter, prefix, word, SOURCE_SCORES, solver_version(), now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('semantle_answer_log_failed', exc=type(e).__name__, msg=e)


def store_approval(day, word):
    """Approve this word for `day`, in place of any other James approved
    that day. Both writes happen or neither. Returns how many other words'
    approvals it replaced. Raises: the admin page says whether it worked."""
    now = pst_now_str()
    with db_cursor() as (conn, cursor), _one_at_a_time(cursor, APPROVAL, day):
        cursor.execute("START TRANSACTION")
        try:
            cursor.execute("DELETE FROM semantle_boards WHERE voter_hash = %s AND played_on = %s AND word <> %s",
                           (APPROVAL, day, word))
            replaced = cursor.rowcount
            cursor.execute(
                """INSERT INTO semantle_boards (played_on, voter_hash, word, source, created_at, updated_at)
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
        cursor.execute("DELETE FROM semantle_boards WHERE word = %s AND voter_hash = %s AND played_on = %s",
                       (word, APPROVAL, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


def remove_answer(word, day):
    """Delete every entry of this word on `day`, approvals too: test entries
    or junk. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM semantle_boards WHERE word = %s AND played_on = %s", (word, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


##### today's word: what the rows add up to #####

def _networks(rows):
    return crowd.one_per_network([r for r in rows if r[SOURCE] == SOURCE_SCORES], VOTER, PREFIX, UPDATED)


def first_seen(rows):
    """The first day this word was a day's puzzle: the earliest James
    approved it for, or that PAST_MIN_NETWORKS networks solved it on."""
    by_day = defaultdict(list)
    for row in rows:
        by_day[row[PLAYED_ON]].append(row)
    for day in sorted(by_day):
        day_rows = by_day[day]
        if any(r[SOURCE] == APPROVAL for r in day_rows) or len(_networks(day_rows)) >= PAST_MIN_NETWORKS:
            return day
    return None


def todays_word(rows, day):
    """The word to offer for `day`, and what the admin page shows about it.

    rows -- every semantle_boards row (any date) for each word logged on `day`

    James's approval for the day wins. Otherwise the word the most networks
    solved that day, if SERVE_NETWORKS or more did and no other word ties
    it. A past puzzle's word (first seen before `day`) is never served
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
                why = f"a past puzzle, first seen {seen:%m-%d}"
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
        today_words = [g for g in groups if not (g['why'] or '').startswith('a past puzzle')]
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
    read again; never raises (routes/cube_clear.py _boards_for)."""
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
        alerts.alert_throttled('semantle_answer_read_failed', exc=type(e).__name__, msg=e)
        word = entry[1] if entry is not None else None
        expires = time.monotonic() + READ_RETRY_SECONDS
    with _words_lock:
        if _words_gen['n'] == gen and (ok or _words_cache.get(day) is entry):
            _words_cache[day] = (expires, word)
        for old in [k for k in list(_words_cache) if abs((k - day).days) > 2]:
            _words_cache.pop(old, None)
    return word


def _offers(now, todays, yesterdays):
    """The offer as the page gets it: the days whose word is known, never
    the word itself."""
    today = day_of(now)
    offers = []
    if todays:
        offers.append({'day': today.isoformat(), 'number': number_of(today), 'yesterday': False})
    if yesterdays and yesterdays != todays:
        yesterday = today - timedelta(days=1)
        offers.append({'day': yesterday.isoformat(), 'number': number_of(yesterday), 'yesterday': True})
    return {'offers': offers, 'day': today.isoformat(), 'number': number_of(today)}


def todays_reply():
    """The `todays_word` action: whether today's word (and, in the first
    YESTERDAY_HOURS, yesterday's) is known."""
    now = _game_now()
    today = day_of(now)
    if not SEMANTLE_WORDS_LIVE:
        return jsonify(offers=[], day=today.isoformat(), number=number_of(today))
    todays = _word_for(today)
    yesterdays = _word_for(today - timedelta(days=1)) if _hours_in(now) < YESTERDAY_HOURS else None
    return jsonify(**_offers(now, todays, yesterdays))


def first_paint_reply():
    """The `todays_word` reply as the last lookups in this process found it,
    for the page to draw its offer as it arrives (no layout shift); None
    until looked up. Never reads the database."""
    if not SEMANTLE_WORDS_LIVE:
        return None
    now = _game_now()
    today = day_of(now)
    todays = _words_cache.get(today)
    if todays is None:
        return None
    yesterdays = None
    if _hours_in(now) < YESTERDAY_HOURS:
        entry = _words_cache.get(today - timedelta(days=1))
        if entry is None:
            return None
        yesterdays = entry[1]
    return _offers(now, todays[1], yesterdays)


##### word reports #####

VOTE_ACTIONS = ('reject', 'restore')


def handle_vote(data):
    """A ✗ posted to /semantle. Counts only for a word the page could have
    suggested (a common word in the list, not already removed); every reply
    is the same whether or not the vote changed anything (crowd.py)."""
    action = data.get('action')
    word = _word_from(data.get('word'))
    mode = data.get('kind') if data.get('kind') in PAGE_MODES else None
    puzzle = str(number_of(_game_today()))
    if action == 'restore':
        SEMANTLE_CROWD.retract_vote(word, 'invalid', puzzle, mode)
        return jsonify(status='success')
    d = get_data()
    i = d.index(word) if d is not None else -1
    if i >= 0 and d.flags[i] & sm.SUGGEST and word not in removed_words():
        SEMANTLE_CROWD.record_vote(word, 'invalid', puzzle, mode)
    return jsonify(status='success')


def handle_action(data):
    action = data.get('action')
    if action == 'todays_word':
        return todays_reply()
    if action == 'parse':
        return parse_request(data)
    if action in VOTE_ACTIONS:
        return handle_vote(data)
    raise ValidationError('unknown action')


def page_context():
    """What the page template needs besides the SEO blob. Never touches the
    database (the word data is a local file)."""
    return {'data_ok': get_data() is not None, 'yesterday_hours': YESTERDAY_HOURS,
            'rollover_hour': ROLLOVER_HOUR, 'max_rows': MAX_ROWS_IN, 'opener': sm.opener(number_of(_game_today()))}


@bp.route(PATH, methods=['GET', 'POST'])
@limiter.limit(INTERACTIVE_LIMITS)
def run_semantle():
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
        "Semantle Hints & Answer Today - Semantle & Semantle Junior Solver",
        "Stuck on Semantle or Semantle Junior? Type two of your guesses and their scores, and get hints toward "
        "the secret word, or the word itself.",
        "https://www.jamesapplewhite.com/semantle"
    )
    log_page_visit(PAGE)
    return render_template(PAGE, schema_data=schema_data, offers_on=SEMANTLE_WORDS_LIVE,
                           first_reply=first_paint_reply(), post_url=PATH, **page_context())


##### admin #####

ADMIN = '/semantle_admin'
ADMIN_TABS = ('today', 'reports', 'invalid', 'added')
ADMIN_DAYS_BACK = 2


def _back(**message):
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


def _admin_days():
    """(days, error): the Today's Word tab, newest day first."""
    today = _game_today()
    first = today - timedelta(days=ADMIN_DAYS_BACK)
    try:
        rows = rows_logged_between(first, today)
    except Exception as e:
        print(f"Error loading semantle admin words: {e}")
        return [], f'{type(e).__name__}: {e}'
    days = []
    day = today
    while day >= first:
        _word, groups = todays_word(rows, day)
        days.append({'day': day, 'number': number_of(day), 'groups': groups})
        day -= timedelta(days=1)
    return days, None


def _next_puzzle_pacific():
    """When the next puzzle comes out, in Pacific time, for the admin page."""
    now = _game_now()
    day = now.date() + timedelta(days=1 if now.hour >= ROLLOVER_HOUR else 0)
    nxt = GAME_TZ.localize(datetime(day.year, day.month, day.day, ROLLOVER_HOUR))
    return nxt.astimezone(pytz.timezone('America/Los_Angeles'))


@bp.route(ADMIN)
@auth.login_required
def semantle_admin():
    """The day's word to approve, what players have reported, and Semantle's
    corrected word list."""
    args = request.args.to_dict()
    args.setdefault('tab', 'today')
    try:
        view, crowd_error = SEMANTLE_CROWD.admin_view(args, request.path, tabs=ADMIN_TABS), None
    except Exception as e:
        print(f"Error loading semantle admin word lists: {e}")
        view = SEMANTLE_CROWD.empty_view(ADMIN, args['tab'] if args['tab'] in ADMIN_TABS else 'today')
        crowd_error = f'{type(e).__name__}: {e}'
    days, load_error = _admin_days()
    return render_template('semantle_admin.html', **view,
                           crowd_error=crowd_error, days=days, load_error=load_error,
                           words_live=SEMANTLE_WORDS_LIVE, game_today=_game_today(),
                           game_number=number_of(_game_today()), next_puzzle=_next_puzzle_pacific(),
                           serve_networks=SERVE_NETWORKS, yesterday_hours=YESTERDAY_HOURS,
                           data_ok=get_data() is not None)


def _admin_word(value):
    """A word James typed: one lower-case word in the solver's list, or None."""
    word = value.strip().lower() if isinstance(value, str) else ''
    if not _WORD.fullmatch(word):
        return None
    d = get_data()
    return word if d is not None and d.index(word) >= 0 else None


def _admin_day(value):
    """A day the admin page may change: today or up to ADMIN_DAYS_BACK
    before, in Semantle's calendar."""
    day = parse_iso_day(value) if isinstance(value, str) and _DATE.fullmatch(value) else None
    today = _game_today()
    return day if day is not None and today - timedelta(days=ADMIN_DAYS_BACK) <= day <= today else None


@bp.route(ADMIN + '/approve_word', methods=['POST'])
@auth.login_required
def semantle_approve_word():
    """Serve this word as `played_on`'s answer: one James typed (his own
    game's), or Approve on a players' word."""
    raw = request.form.get('word', '')
    word = _admin_word(raw)
    if word is None:
        shown = raw.strip()[:30] or 'nothing'
        return _back(error=f"Not one word from the solver's list: {shown}. Check the spelling, then approve again")
    day = _admin_day(request.form.get('played_on', ''))
    if day is None:
        return _back(error='Pick today or one of the two days before')
    try:
        replaced = store_approval(day, word)
    except Exception as e:
        print(f"Error approving semantle word: {e}")
        return _back(error='Database error')
    _forget_boards()
    instead = ', in place of your earlier word that day' if replaced else ''
    return _back(success=f"Approved {word.upper()} for #{number_of(day)} ({day:%m-%d}): it's served now{instead}")


@bp.route(ADMIN + '/unapprove_word', methods=['POST'])
@auth.login_required
def semantle_unapprove_word():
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
        print(f"Error undoing semantle approval: {e}")
        return _back(error='Database error')
    if not removed:
        return _back(error='That word was not approved that day')
    _forget_boards()
    return _back(success="Approval undone: the players' answers decide again")


@bp.route(ADMIN + '/remove_answer', methods=['POST'])
@auth.login_required
def semantle_remove_answer():
    """Delete one day's entries of a word, approvals too. Takes the word as
    stored (letters only), so one the list no longer has can go too."""
    word = (request.form.get('word') or '').strip().lower()
    day = _admin_day(request.form.get('played_on', ''))
    if day is None or not _WORD.fullmatch(word):
        return _back(error='Not a word and day from this page')
    try:
        removed = remove_answer(word, day)
    except Exception as e:
        print(f"Error removing semantle answer: {e}")
        return _back(error='Database error')
    _forget_boards()
    return _back(success=f"Removed {removed} entr{'y' if removed == 1 else 'ies'} of {word.upper()} on {day}")


@bp.route(ADMIN + '/add_word', methods=['POST'])
@auth.login_required
def semantle_add_word():
    """Remove a word ('invalid': Semantle doesn't know it) or allow one
    ('missing': keep it whatever the reports say)."""
    return crowd.admin_add_word(SEMANTLE_CROWD, _back)


@bp.route(ADMIN + '/remove_word', methods=['POST'])
@auth.login_required
def semantle_remove_word():
    """Undo an entry in either list, and reset that word's votes."""
    return crowd.admin_undo_word(SEMANTLE_CROWD, _back)
