"""Chainle solver data, the solve request, players' reports of refused words,
today's rounds, and /chainle_admin.

The solver route itself is run_chainle in routes/wordgames.py; it hands a
round to solve_request here, a round to log or a request for today's rounds to
handle_rounds_action, and a report (any other JSON body with an `action`) to
handle_vote.

Self-contained: the word data ships in datasets/ (see datasets/CHAINLE_DATA.md)
and nothing is fetched at runtime. The solver never contacts any Chainle site.

/chainle_admin has today's rounds to approve, the #1 words James confirms on
them, the players' reports, and the words taken off or kept on the solver's
list.
"""

import hashlib
import os
import re
import threading
import time
from collections import Counter
from datetime import datetime, time as clock, timedelta
from itertools import permutations

import numpy as np
from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from data import data_folder
from extensions import auth, db_cursor, pst_now_str, transaction
from functions import chainle as ch
from functions import chainle_meanings
from helpers import PACIFIC, ValidationError, parse_iso_day, parse_played_on, release_memory
from helpers import pacific_today as _today
from memo import DayMemo, days_around
from monitoring import alerts

bp = Blueprint('chainle', __name__)

# Chainle's clues are single words: a bridge round has two or three, the
# closest-meaning round one.
CLUES_PER_KIND = {'bridge': (2, 3), 'meaning': (1, 1)}
MAX_CLUE_LEN = 20
_CLUE = re.compile(r'[A-Za-z]{1,%d}' % MAX_CLUE_LEN)


##### solver data #####

# A module memo, not SimpleCache: SimpleCache pickles, so every get would
# copy ~14 MB of arrays (see routes/guess_the_phrase.py).
_static = {'data': None, 'failed_at': 0.0}
_load_lock = threading.Lock()
# After a failed load, wait this long before trying again, so a broken file
# costs one attempt per window rather than one per request.
LOAD_RETRY_SECONDS = 300


def get_data():
    """The shipped word data, read once per process (~0.1 s, ~14 MB). None
    if it won't load; the page then says the solver is unavailable."""
    if _static['data'] is not None:
        return _static['data']
    with _load_lock:
        if _static['data'] is None and time.time() - _static['failed_at'] > LOAD_RETRY_SECONDS:
            try:
                _static['data'] = ch.Data.from_file(os.path.join(data_folder, 'chainle_data.npz'))
                # Decompressing the file goes through buffers glibc would
                # otherwise keep.
                release_memory()
            except Exception as e:
                _static['failed_at'] = time.time()
                alerts.alert_throttled('chainle_data_failed', sev='crit', exc=type(e).__name__, msg=e)
    return _static['data']


def get_meanings(solver):
    """The answers' meanings (functions/chainle_meanings.py), read once per
    process. None if they won't load: the answers then show without them."""
    if 'meanings' not in _static:
        with _load_lock:
            if 'meanings' not in _static:
                try:
                    _static['meanings'] = chainle_meanings.Meanings.from_file(
                        solver, os.path.join(data_folder, 'chainle_meanings.npz'))
                except Exception as e:
                    _static['meanings'] = None
                    alerts.alert_throttled('chainle_meanings_failed', exc=type(e).__name__, msg=e)
    return _static['meanings']


def solver_version():
    """A short code for the solver in this process: a hash of the engine's
    code and its word data, so it changes whenever either does. The admin
    saves it with each round, to tell which version made the picks. None if
    the data won't load."""
    data = get_data()
    if data is None:
        return None
    if _static.get('version') is None:
        h = hashlib.sha1()
        with open(ch.__file__, 'rb') as fh:
            h.update(fh.read())
        for name in ch.FIELDS:
            a = np.ascontiguousarray(getattr(data, name))
            h.update(f'{name} {a.dtype.str} {a.shape}'.encode())
            h.update(a)
        _static['version'] = h.hexdigest()[:8]
    return _static['version']


def page_context():
    """What the page template needs besides the SEO blob. Rendering the page
    never touches the database."""
    data = get_data()
    return {'vocab_size': data.size if data is not None else None}


##### solving #####

def _clue_list(raw, kind):
    """The clue words, lower case, or raise ValidationError."""
    lo, hi = CLUES_PER_KIND[kind]
    if not isinstance(raw, list) or not lo <= len(raw) <= hi:
        count = f'{lo} or {hi} words' if lo != hi else f'{lo} word'
        raise ValidationError(f'a {kind} round takes {count}')
    clues = []
    for clue in raw:
        if not isinstance(clue, str) or not _CLUE.fullmatch(clue.strip()):
            raise ValidationError(f'each clue must be one word of at most {MAX_CLUE_LEN} letters')
        clues.append(clue.strip().lower())
    if len(set(clues)) != len(clues):
        raise ValidationError('the clues must be different words')
    return clues


def parse_request(data):
    """(clues, kind) from a POST body."""
    kind = data.get('kind', 'bridge')
    # A string first: a list or an object can't be looked up (a 500).
    if not isinstance(kind, str) or kind not in CLUES_PER_KIND:
        raise ValidationError('kind must be bridge or meaning')
    return _clue_list(data.get('clues'), kind), kind


# The rounds solved lately: (kind, clues) -> (what the answer depends on, the
# reply). Most players are on the same five rounds. A reply is used again
# only while the word data, both word lists and the confirmed word are the
# very ones it was worked out with.
_solved = {}
SOLVED_MAX = 200


def solve_round(clues, kind):
    """The solver's reply for one round, with the page's 'hint' and a short
    'meaning' for each word ('' where WordNet has none); None while the
    word data won't load. Shared between requests: never change it."""
    solver = get_data()
    if solver is None:
        return None
    removed, kept = get_corrections()
    best = best_word(clues, kind)
    key = (kind, tuple(clues))
    entry = _solved.get(key)
    if entry is not None and all(a is b for a, b in zip(entry[0], (solver, removed, kept))) and entry[1] == best:
        return entry[2]
    reply = ch.solve(solver, clues, kind, removed=removed, kept=kept, best=best)
    reply['hint'] = hint_text(reply)
    meanings = get_meanings(solver)
    if meanings is not None:
        for s in reply['suggestions']:
            s['meaning'] = meanings.of(s['word'], clues)
    if len(_solved) >= SOLVED_MAX:
        _solved.clear()
    _solved[key] = ((solver, removed, kept), best, reply)
    return reply


def hint_text(reply):
    """The line a round shows before its answers: the best word's length and
    first letter, and how it links the clues, but never the word. Written
    here for the page's first paint and its script alike."""
    if reply['unknown']:
        return f"We don't know {' or '.join(reply['unknown'])}. Check the spelling against the game."
    if not reply['suggestions']:
        return 'No suggestions for these clues. Check they match the game.'
    top = reply['suggestions'][0]
    text = f"{len(top['word'])} letters, starts with {top['word'][0]}."
    patterns = [p for p in top['patterns'] if p]
    if patterns:
        return f"{text} Goes with {'every clue: ' if top['type'] == 'link' else ''}{', '.join(patterns)}"
    if reply['kind'] == 'meaning' or top['type'] == 'synonym':
        return f'{text} Means about the same.'
    return f"{text} Close in meaning to {'both clues' if len(reply['clues']) == 2 else 'every clue'}."


def solve_request(data):
    """The JSON the page renders for one round."""
    clues, kind = parse_request(data)
    reply = solve_round(clues, kind)
    if reply is None:
        return jsonify(error='The solver is unavailable right now.'), 503
    return jsonify(reply)


##### confirmed words #####

# The best word for a round, which James enters on /chainle_admin after he has
# played it (James, 2026-11-24: players wouldn't enter it). Anyone who enters
# those clues gets it at the top of the list, marked Checked, hidden until
# they reveal it like any other. Keyed by the clues in any order, not by
# date: the same clues have the same best word whenever they're played. His
# word wins over the Removed list, the -s filter and players' reports.

# How long the confirmed words are reused before they are read again
# (straight away after a save), and how long a failed read waits before the
# next try, the last words serving meanwhile. One gunicorn worker, so this
# memo is the only copy. reads counts the reads as they start, and read is the
# one the value came from (0: none yet).
BEST_CACHE_SECONDS = 600
BEST_RETRY_SECONDS = 300
_best = {'value': None, 'expires': 0.0, 'gen': 0, 'reads': 0, 'read': 0}
_best_lock = threading.Lock()


def _forget_best():
    """After a save: the next solve reads the confirmed words again."""
    with _best_lock:
        _best['gen'] += 1
        _best['expires'] = 0.0


def get_best():
    """{(kind, clue_key): the confirmed word}, upper case. From the memo while
    fresh; when it goes stale the first request pushes it out 15 seconds
    before reading, and the others keep the old words meanwhile. Never
    raises: a failed read keeps the last words, or none.

    Reads that overlap anyway (nothing known yet, or one slower than the 15
    seconds) can finish in any order: the one that started last is kept, and
    a failed one never replaces another's words (as in memo.py)."""
    with _best_lock:
        now = time.monotonic()
        value, came_from = _best['value'], _best['read']
        if value is not None and now < _best['expires']:
            return value
        _best['expires'] = now + 15
        gen = _best['gen']
        _best['reads'] += 1
        read = _best['reads']
    try:
        fresh = {(kind, key): word for kind, key, word in
                 _fetch("SELECT kind, clue_key, word FROM chainle_best", ())}
    except Exception as e:
        alerts.alert_throttled('chainle_best_read_failed', exc=type(e).__name__, msg=e)
        fresh = None
    with _best_lock:
        now = time.monotonic()
        if fresh is not None:
            if _best['gen'] == gen and _best['read'] < read:
                _best.update(value=fresh, expires=now + BEST_CACHE_SECONDS, read=read)
            return fresh
        if _best['read'] != came_from:
            # Another request got through meanwhile: serve what it found.
            return _best['value']
        fresh = value if value is not None else {}
        if _best['gen'] == gen:
            _best.update(value=fresh, expires=now + BEST_RETRY_SECONDS)
        return fresh


def best_word(clues, kind):
    """The word confirmed for this round, upper case, or None."""
    return get_best().get((kind, clue_key(clue_text(clues))))


def kind_of(clues):
    """'meaning' for a round of one clue word, else 'bridge'."""
    return 'meaning' if len(clues) == 1 else 'bridge'


def _solver_had(clues, kind, word):
    """(the solver's own first pick, where it has `word`) for a round, as the
    solver stands, before the confirmed word: for the admin to read, and to
    tune on later. (None, None) without the word data."""
    solver = get_data()
    if solver is None:
        return None, None
    removed, kept = get_corrections()
    rated = ch.assess(solver, clues, kind, [word], removed=removed, kept=kept)
    return (rated['top'], rated['ranks'].get(word)) if rated else (None, None)


def save_best(day, rounds):
    """Save the confirmed words of some rounds, [(clues, word or None)]: None
    takes a round's word back. All of them are saved or none. Returns
    (saved, taken back, how many the solver had first). Raises, so the admin
    page says whether it worked."""
    now = pst_now_str()
    saved = cleared = first = 0
    # Before the transaction, which shouldn't wait on the solver.
    version = solver_version()
    had = [_solver_had(clues, kind_of(clues), word) if word else (None, None) for clues, word in rounds]
    with db_cursor() as (conn, cursor), transaction(conn, cursor):
        for (clues, word), (top, rank) in zip(rounds, had):
            kind, key = kind_of(clues), clue_key(clue_text(clues))
            if word is None:
                cursor.execute("DELETE FROM chainle_best WHERE kind = %s AND clue_key = %s", (kind, key))
                cleared += cursor.rowcount
                continue
            # The same word saved again keeps the rank it was first
            # saved with: what the solver said before it was told.
            cursor.execute(
                """INSERT INTO chainle_best (kind, clue_key, word, played_on, solver_top, solver_rank,
                       solver_version, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE
                       solver_top = IF(chainle_best.word = new.word, chainle_best.solver_top, new.solver_top),
                       solver_rank = IF(chainle_best.word = new.word, chainle_best.solver_rank, new.solver_rank),
                       solver_version = IF(chainle_best.word = new.word, chainle_best.solver_version,
                                           new.solver_version),
                       word = new.word, updated_at = new.updated_at""",
                (kind, key, word, day, top, rank, version, now, now))
            saved += 1
            first += rank == 1
    return saved, cleared, first


##### word corrections #####

# Players report a suggestion the game refused with the box under the
# answers, which votes it off the list (James asked, 2026-10-25). The box
# starts with the last word they copied, and they can type another. The
# mechanics, the thresholds (fewer players for a rarer word) and the rule
# that players are never told the counts live in crowd.py, shared with the
# other word games; only Chainle's own tables are touched here.
#
# /chainle_admin's Remove takes a word off the solver's suggestions, and its
# Allow ('missing' in crowd.py) keeps one on that the -s filter would drop
# (PHYSICS), and players can't vote it off. One list for every Chainle site
# (James's call, 2026-10-22): the copies of the game share its dictionary.
# There is no box for missing words: the solver ranks every word it knows,
# so none can be missing.

# (removed, kept) word sets, memoized in the module like routes/smush.py's
# word list.
_corrections = {'value': None, 'expires': 0.0}


def _forget_corrections():
    """Make the next get_corrections() re-read the lists."""
    _corrections['expires'] = 0.0


def get_corrections():
    """(removed, kept): the words players or /chainle_admin took off the
    list, and the words the admin keeps on it, lower case. Refreshed every
    12 hours, or straight away after a change; none while the DB has never
    been reachable (see crowd.CrowdList.corrected)."""
    return CHAINLE_CROWD.corrected(
        _corrections, lambda removed, kept: (frozenset(removed), frozenset(kept)))


CHAINLE_CROWD = crowd.CrowdList('chainle', on_change=_forget_corrections)

CHAINLE_VOTE_ACTIONS = ('refuse',)
MAX_WORD_LEN = 40
_WORD = re.compile(r'[A-Za-z]{1,%d}' % MAX_WORD_LEN)


def _puzzle_tag(clues):
    """The round a report came from: its clues in alphabetical order, joined
    by ':', so the admin's colon search finds it."""
    return ':'.join(sorted(clues))


def _offered(clues, kind):
    """The words the page lists for this round, lower case."""
    solver = get_data()
    if solver is None:
        return set()
    removed, kept = get_corrections()
    rows = ch.solve(solver, clues, kind, removed=removed, kept=kept)['suggestions']
    return {r['word'].lower() for r in rows}


def handle_vote(data):
    """A report from the box on /chainle: the game refused this word.

    It only counts for a word this round lists, the top 10 for its clues:
    anything else is no suggestion of ours, and counting it would let anyone
    vote words off the list. The reply never says whether the report changed
    the list (see crowd.py): 'recorded' either way, or 'not_suggested' for a
    word the round doesn't list. A word already taken off is 'recorded' too,
    for a player whose list was loaded before it went. The vote log's mode is
    the round's kind.
    """
    if data.get('action') not in CHAINLE_VOTE_ACTIONS:
        raise ValidationError('unknown action')
    clues, kind = parse_request(data)
    word = data.get('word')
    if not isinstance(word, str) or not _WORD.fullmatch(word.strip()):
        raise ValidationError('word must be one word, letters only')
    word = word.strip().lower()
    removed, _kept = get_corrections()
    # A confirmed word is James's own call, which reports can't reverse: the
    # usual thanks, and no vote.
    if word in removed or word.upper() == best_word(clues, kind):
        return jsonify(status='success', result='recorded')
    if word not in _offered(clues, kind):
        return jsonify(status='success', result='not_suggested')
    CHAINLE_CROWD.record_vote(word, 'invalid', _puzzle_tag(clues), kind)
    return jsonify(status='success', result='recorded')


##### today's rounds #####

# Players who type a round's clues feed it to the players after them (James
# asked, 2026-10-28), as on /smush and /ribbit. Chainle runs on several sites,
# each with its own daily rounds (none of the rounds James logged on two sites
# on one day matched), so a day can have several real sets, as on Ribbit.
# Players are never asked which site they play on (James: no friction for
# players). Under an empty round the page lists the clues entered for that
# round today, and the player taps the one in their game; that fills every
# empty round of that day's set.
#
# A round is its clue words. Once SERVE_CROWD players, one per network, have
# typed the same words, the round counts; two rounds belong to one day's set
# once LINK_MIN players typed both, since a player's rounds come from one
# game. Each set keeps a round only where one set of clues has more than half
# of its players, and a players' set is offered only once all five of its
# rounds are settled (James, 2026-10-29: a set of one round was a few players
# still on the day before's puzzle). James's approvals in /chainle_admin come
# first, labelled with their site, and the players' set that shares a round
# with one fills its blank rounds, complete or not.
#
# A day here is a puzzle's day, midnight to midnight Eastern, when chainle.io
# changes over: a round belongs to the day it was typed in by the clock,
# whatever the date where its player is (puzzle_day). A set that shares a
# round with the day before's is that puzzle typed late, not today's
# (own_sets). It matters because the page fills today's rounds in without
# asking. Read-only replay of 12-01..12-25 (2026-12-26), each of 1,694
# players' first typed round against the one set the page would have filled
# in: by the player's own date, as it was before, 694 right and 126 on
# another day's puzzle, with two sets to choose from another 78 times; by the
# clock, 880 right, 58 wrong (mostly players on yesterday's puzzle) and never
# two sets. A set was usually ready 2 to 3 hours after midnight Eastern, at
# worst 7. The date stored is still the player's own, with their UTC offset.
# Players are never told how a round is chosen (see crowd.py on why).
#
# Live on /chainle since 2026-10-29 (James's call), after a dark launch from
# 2026-10-28 in which /chainle only logged rounds and /chainle_dev, his
# password-only copy (removed 2026-11-22), offered them.

# The sites an approval can be for: one Approve button each on
# /chainle_admin, which also links each game. James named three on
# 2026-10-28 and dropped chaindle.org on 2026-10-31: it has no consistent
# daily game, so a set approved for it wouldn't match other players' games.
# The players' sets need none: they offer whatever rounds players type.
BOARD_SITES = ('chainle.io', 'chainle.org')
# Players (one per network) typing the same clues for a round to count (James
# asked for a number, 2026-10-28). Two strangers typing the same words is
# strong evidence on its own, but one person on two networks makes 2, and an
# offer shows players' words to other players. /chainle's traffic is thin
# (about 126 real views a day, 3-7 an hour), so 5 would rarely settle the
# smaller sites. Replayed on the dark logs on 2026-10-29, the first full
# day (84 players): at every value from 2 to 5 the players settled one set,
# the five rounds James approved for chainle.io, and nothing else was ever
# offered. It was first offered at 00:58 Pacific with 2 or 3, 02:37 with 4
# and 05:02 with 5, and 56, 51 and 42 of its 69 players came after that. A
# round of the day before's puzzle, typed by players whose date had rolled
# over, reached 3 players too; its set never had all five rounds.
SERVE_CROWD = 3
# Players who typed both of two rounds, to make them one day's set.
LINK_MIN = 2
# The most sets one day offers: approvals first, then the players' sets.
TODAYS_SETS_MAX = 3
# Yesterday's sets (James's approvals or the players' sets offered that day)
# stay one tap away a day longer, after today's, for players still on
# yesterday's puzzle (James, 2026-11-30). Read-only replay of 11-14..11-30:
# on 12 of 16 days, 2-20 players a day (125 of about 1,700, 7%) typed only
# rounds of yesterday's offered set and were offered nothing for it.
# Yesterday's set was James's approval on 7 of the 12 days (75 players)
# and the players' on 5 (50).
OFFER_YESTERDAY = True
# 'typed' = entered by the player; 'edited' = loaded from today's rounds,
# then changed. A round loaded and left as it is is never logged, so an offer
# can't vote for itself.
ROUND_SOURCES = ('typed', 'edited')
# An approval from /chainle_admin is rows of its own in chainle_boards, with
# this as their source and in place of a player hash: a real hash is 32 hex
# characters, and players can only send ROUND_SOURCES. Never a player.
APPROVAL = 'admin'
# Live on /chainle (James's call, 2026-10-29). False goes back to the dark
# launch: /chainle logs rounds but offers none, even to a direct call.
CHAINLE_ROUNDS_LIVE = True
# How long a day's sets are reused before they are read again, and how long a
# failed read waits before the next try (one gunicorn worker, so this
# module's memo is the only copy).
ROUNDS_CACHE_SECONDS = 60
ROUNDS_RETRY_SECONDS = 60
# The days the admin tab shows: the last three puzzles, and tomorrow's for a
# set James approves ahead.
ADMIN_DAYS_BACK = 2
# What a JSON body to /chainle asks for here, not a report.
ROUND_ACTIONS = ('log_round', 'todays_rounds')
# The player opened the answers of rounds the page had filled in: a use of the
# solver with no solve request of its own (run_chainle logs it).
SHOW_ACTION = 'show'
ROUND_SLOTS = (1, 2, 3, 4, 5)
# A real clock is at most 14 hours from UTC.
MAX_UTC_OFFSET = 14 * 60

# The columns every read of chainle_boards returns, in this order. site is ''
# on players' rows, prefix_hash NULL on approvals.
_ROUND_COLUMNS = 'played_on, voter_hash, prefix_hash, site, round_no, clues, source, updated_at'
PLAYED_ON, VOTER, PREFIX, SITE, ROUND_NO, CLUES, SOURCE, UPDATED = range(8)
_CLUE_TEXT = re.compile(r'[A-Z]{1,%d}( [A-Z]{1,%d}){0,2}' % (MAX_CLUE_LEN, MAX_CLUE_LEN))

# How far Eastern time is ahead of the Pacific time rows are stamped in. The
# two change their clocks hours after midnight, so it holds at every
# midnight, the only time that matters here.
EASTERN_AHEAD = timedelta(hours=3)


def puzzle_day(at):
    """The day of the puzzle that was on at `at` (Pacific, no timezone)."""
    return (at + EASTERN_AHEAD).date()


def _puzzle_today():
    return puzzle_day(datetime.now(PACIFIC).replace(tzinfo=None))


def _puzzle_hours(day):
    """(start, end) of a puzzle's day, in Pacific time as rows are stamped."""
    start = datetime.combine(day, clock()) - EASTERN_AHEAD
    return start, start + timedelta(days=1)


def clue_text(clues):
    """A round as stored and shown: its clue words upper case, one space
    apart, in the order typed, which is the game's order as players see it
    (James, 2026-10-28: DOLLAR then CONSUMPTION must stay that way round)."""
    return ' '.join(c.upper() for c in clues)


def clue_key(text):
    """What makes two rounds the same: their words in any order, so players
    who typed them the other way round still agree."""
    return ' '.join(sorted(text.split()))


def _most_typed(texts):
    """The order most of them typed a round in; on a tie, the first
    alphabetically, so the tab and the page always agree."""
    counts = Counter(texts)
    return min(counts, key=lambda text: (-counts[text], text))


def _any_clues(raw):
    """One to three different clue words, lower case (see _clue_list)."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= 3:
        raise ValidationError('clues must be a list of 1 to 3 words')
    return _clue_list(raw, 'meaning' if len(raw) == 1 else 'bridge')


def _known(clues):
    """Every clue word is one the solver knows. The solver's list leaves out
    offensive words (datasets/CHAINLE_DATA.md), so they never reach an offer."""
    solver = get_data()
    return solver is not None and all(solver.id(c) >= 0 for c in clues)


def _utc_offset(value):
    """The player's clock in minutes ahead of UTC, or None for anything else."""
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) <= MAX_UTC_OFFSET:
        return value
    return None


def _fetch(sql, params):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def rows_on(first, last):
    """Every row, players' and approvals, dated between these days."""
    return _fetch(f"SELECT {_ROUND_COLUMNS} FROM chainle_boards WHERE played_on BETWEEN %s AND %s",
                  (first, last))


def puzzle_rows(first, last):
    """The rows of the puzzles from `first` to `last`, each dated by its
    puzzle: a player's by the clock (their own date can be a day either side
    of it), an approval by the day James gave it."""
    one = timedelta(days=1)
    rows = []
    for row in rows_on(first - one, last + one):
        day = row[PLAYED_ON] if row[SOURCE] == APPROVAL else puzzle_day(row[UPDATED])
        if first <= day <= last:
            rows.append((day, *row[1:]))
    return rows


def store_round(day, voter, prefix, round_no, clues, utc_offset, source):
    """Log one player's round, replacing their earlier entry on that card that
    day. `voter` is their crowd.player_hash, `prefix` their network's
    crowd.prefix_hash. Inline, not on the write-behind queue: a missing table
    there would drop the rest of its batch, page visits included.
    Best-effort, like a vote."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor):
            cursor.execute(
                """INSERT INTO chainle_boards (played_on, voter_hash, prefix_hash, site, round_no,
                       clues, utc_offset, source, created_at, updated_at)
                   VALUES (%s, %s, %s, '', %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE clues = new.clues, utc_offset = new.utc_offset,
                       source = new.source, prefix_hash = new.prefix_hash,
                       updated_at = new.updated_at""",
                (day, voter, prefix, round_no, clues, utc_offset, source, now, now))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('chainle_board_log_failed', exc=type(e).__name__, msg=e)


def store_approval(day, site, rounds):
    """Make these rounds, {round_no: clue text}, `site`'s set for the puzzle
    of `day`. An approval is a whole set (James, 2026-10-28): any
    rounds approved for that site and day before are replaced, not merged.
    Raises, unlike store_round: the admin page says whether it worked."""
    now = pst_now_str()
    with db_cursor() as (conn, cursor):
        cursor.execute(
            "DELETE FROM chainle_boards WHERE played_on = %s AND site = %s AND source = %s",
            (day, site, APPROVAL))
        for round_no, clues in sorted(rounds.items()):
            cursor.execute(
                """INSERT INTO chainle_boards (played_on, voter_hash, site, round_no, clues,
                       source, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE clues = new.clues, updated_at = new.updated_at""",
                (day, APPROVAL, site, round_no, clues, APPROVAL, now, now))
        conn.commit()


def remove_approval(day, site):
    """Take back every approved round of `site` on `day`; players' rounds
    stay. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute(
            "DELETE FROM chainle_boards WHERE played_on = %s AND site = %s AND source = %s",
            (day, site, APPROVAL))
        removed = cursor.rowcount
        conn.commit()
    return removed


# A puzzle's rows among the players', the same ones puzzle_rows picks.
_IN_PUZZLE = 'played_on BETWEEN %s AND %s AND updated_at >= %s AND updated_at < %s'


def _in_puzzle(day):
    return (day - timedelta(days=1), day + timedelta(days=1), *_puzzle_hours(day))


def remove_rounds(day, clue_texts):
    """Delete every player's entry of these rounds in the puzzle of `day`
    (as puzzle_rows dates it), whichever order each player typed the words in: a players' set James rejects, or test
    rounds (staging writes this table too). Approvals stay. Returns how many
    rows went."""
    texts = sorted({' '.join(p) for text in clue_texts for p in permutations(text.split())})
    marks = ', '.join(['%s'] * len(texts))
    with db_cursor() as (conn, cursor):
        cursor.execute(
            f"DELETE FROM chainle_boards WHERE {_IN_PUZZLE} AND source <> %s AND clues IN ({marks})",
            (*_in_puzzle(day), APPROVAL, *texts))
        removed = cursor.rowcount
        conn.commit()
    return removed


def remove_players(day, voters):
    """Delete these players' entries in the puzzle of `day`: a set they typed that James
    rejects. Approvals stay. Returns how many rows went."""
    marks = ', '.join(['%s'] * len(voters))
    with db_cursor() as (conn, cursor):
        cursor.execute(
            f"DELETE FROM chainle_boards WHERE {_IN_PUZZLE} AND source <> %s AND voter_hash IN ({marks})",
            (*_in_puzzle(day), APPROVAL, *voters))
        removed = cursor.rowcount
        conn.commit()
    return removed


def _round_of(clues, tabs):
    """Which round a round's players say it is. Three clues are round 4 and
    one is round 5: every site's day is three pairs, a triple, then the
    closest meaning. A pair goes in the latest of cards 1-3 that at least two
    of its players typed it on, else the latest any did: players who arrive
    mid-game type a later round into the first card, never an earlier round
    into a later one. `tabs` counts the cards its players used (they were
    tabs until 2026-12-26)."""
    words = clues.count(' ') + 1
    if words != 2:
        return 4 if words == 3 else 5
    pair_tabs = Counter()
    for tab, n in tabs.items():
        pair_tabs[min(tab, 3)] += n
    shared = [tab for tab, n in pair_tabs.items() if n >= 2]
    return max(shared or pair_tabs)


def round_groups(rows, day):
    """The players' rounds on `day`, one group per set of clue words in any
    order (clue_key), most players first: each {'key', 'clues' (in the order
    most of its players typed them: _most_typed), 'label' (as the admin tab
    shows it), 'networks' (who typed it, one per network:
    crowd.one_per_network), 'players', 'tabs' ([(tab, players)]), 'round'
    (_round_of), 'last_at'}."""
    by_key = {}
    for row in rows:
        if row[PLAYED_ON] == day and row[SOURCE] in ROUND_SOURCES:
            by_key.setdefault(clue_key(row[CLUES]), []).append(row)
    groups = []
    for key, group_rows in by_key.items():
        networks = crowd.one_per_network(group_rows, VOTER, PREFIX, UPDATED)
        tabs = Counter(row[ROUND_NO] for row in networks.values())
        clues = _most_typed(row[CLUES] for row in networks.values())
        groups.append({'key': key, 'clues': clues, 'label': clues.replace(' ', ' + '),
                       'networks': set(networks), 'players': len(networks),
                       'tabs': sorted(tabs.items()), 'round': _round_of(clues, tabs),
                       'last_at': max(row[UPDATED] for row in group_rows)})
    groups.sort(key=lambda g: (-g['players'], g['round'], g['key']))
    return groups


def _players_sets(groups):
    """The players' sets for one day, most players first. The groups that
    count (SERVE_CROWD players) are joined wherever LINK_MIN players typed
    both, and each joined lot keeps a round where one group has more than
    half of that round's players in it; a tie leaves the round blank. Each
    set is {'rounds': {round: group}, 'groups', 'players'}."""
    counted = [g for g in groups if g['players'] >= SERVE_CROWD]
    parent = list(range(len(counted)))

    def top(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, a in enumerate(counted):
        for j in range(i + 1, len(counted)):
            if len(a['networks'] & counted[j]['networks']) >= LINK_MIN:
                parent[top(i)] = top(j)
    joined = {}
    for i, g in enumerate(counted):
        joined.setdefault(top(i), []).append(g)

    sets = []
    for members in joined.values():
        rounds = {}
        for slot in ROUND_SLOTS:
            here = [g for g in members if g['round'] == slot]
            if not here:
                continue
            best = max(here, key=lambda g: (g['players'], g['key']))
            players = len(set().union(*(g['networks'] for g in here)))
            if 2 * best['players'] > players:
                rounds[slot] = best
        if rounds:
            sets.append({'rounds': rounds, 'groups': members,
                         'players': len(set().union(*(g['networks'] for g in members)))})
    sets.sort(key=lambda s: (-s['players'], min(s['rounds'])))
    return sets


def set_numbers(sets):
    """{clue_key: the 1-based number of the first set it's offered in}."""
    where = {}
    for n, s in enumerate(sets, 1):
        for clues in s['rounds'].values():
            where.setdefault(clue_key(clues), n)
    return where


def todays_sets(rows, day):
    """The sets of the puzzle of `day`, and what the admin tab shows about
    that day.

    rows -- puzzle_rows (players' and approvals) of `day`, and any others
            (they're skipped).

    James's approvals come first, one set per site, in the order he first
    approved them; a players' set that shares a round with an approval fills
    that approval's blank rounds and isn't offered on its own. Then the
    players' sets with all five rounds, most players first, at most
    TODAYS_SETS_MAX in all.
    Returns (sets, groups): sets is a list of {'site' ('' unless approved),
    'rounds' ({round: clue text}), 'from' ({round: 'approval' or
    'players'}), 'players' (None on an approval)}; groups is every players'
    round of the day (round_groups) with 'why' (None when offered) and
    'set_no' (1-based, the set it is offered in, or None).
    """
    groups = round_groups(rows, day)
    players_sets = _players_sets(groups)

    approvals = {}
    for row in rows:
        if row[PLAYED_ON] == day and row[SOURCE] == APPROVAL:
            a = approvals.setdefault(row[SITE], {'site': row[SITE], 'rounds': {}, 'from': {},
                                                 'players': None, 'first': row[UPDATED]})
            a['rounds'][row[ROUND_NO]] = row[CLUES]
            a['from'][row[ROUND_NO]] = 'approval'
            a['first'] = min(a['first'], row[UPDATED])
    offered = sorted(approvals.values(), key=lambda a: (a['first'], a['site']))
    covered = {}
    for a in offered:
        approved = {clue_key(clues) for clues in a['rounds'].values()}
        for s in players_sets:
            if id(s) in covered or not approved & {g['key'] for g in s['rounds'].values()}:
                continue
            covered[id(s)] = a['site']
            for slot, g in s['rounds'].items():
                if slot not in a['rounds']:
                    a['rounds'][slot] = g['clues']
                    a['from'][slot] = 'players'
    for s in players_sets:
        if id(s) not in covered and len(s['rounds']) == len(ROUND_SLOTS):
            offered.append({'site': '', 'players': s['players'],
                            'rounds': {slot: g['clues'] for slot, g in s['rounds'].items()},
                            'from': {slot: 'players' for slot in s['rounds']}})

    sets = offered[:TODAYS_SETS_MAX]
    where = set_numbers(sets)
    in_players_set = {g['key']: s for s in players_sets for g in s['groups']}
    for g in groups:
        g['set_no'] = where.get(g['key'])
        s = in_players_set.get(g['key'])
        if g['set_no'] is not None:
            g['why'] = None
        elif g['players'] < SERVE_CROWD:
            short = SERVE_CROWD - g['players']
            g['why'] = f"needs {short} more player{'' if short == 1 else 's'}"
        elif s is None or s['rounds'].get(g['round']) is not g:
            g['why'] = f"tied with, or behind, another round {g['round']}"
        elif id(s) in covered:
            g['why'] = f"your {covered[id(s)]} approval has its own round {g['round']}"
        elif len(s['rounds']) < len(ROUND_SLOTS):
            g['why'] = f"its set has only {len(s['rounds'])} of {len(ROUND_SLOTS)} rounds"
        else:
            g['why'] = 'past the limit of sets a day'
    for s in sets:
        s.pop('first', None)
    return sets, groups


def typed_sets(rows, day):
    """What players typed on `day`, each player's rounds as one set, the same
    set from several players together (word order aside), most players
    first: each {'rounds' ({tab: clue text}, as the latest of them typed
    it), 'keys' ({tab: clue_key}), 'voters', 'players' (networks),
    'last_at'}. The admin tab's unit for approving or removing what players
    typed."""
    mine = {}
    for row in rows:
        if row[PLAYED_ON] == day and row[SOURCE] in ROUND_SOURCES:
            mine.setdefault(row[VOTER], []).append(row)
    alike = {}
    for voter, voter_rows in mine.items():
        keys = {row[ROUND_NO]: clue_key(row[CLUES]) for row in voter_rows}
        latest = max(voter_rows, key=lambda row: row[UPDATED])
        entry = alike.setdefault(tuple(sorted(keys.items())),
                                 {'keys': keys, 'voters': [], 'networks': set(), 'last_at': None})
        entry['voters'].append(voter)
        entry['networks'].add(latest[PREFIX] or voter)
        if entry['last_at'] is None or latest[UPDATED] > entry['last_at']:
            entry['last_at'] = latest[UPDATED]
            entry['rounds'] = {row[ROUND_NO]: row[CLUES] for row in voter_rows}
    typed = [{'rounds': e['rounds'], 'keys': e['keys'], 'voters': sorted(e['voters']),
              'players': len(e['networks']), 'last_at': e['last_at']} for e in alike.values()]
    typed.sort(key=lambda t: t['last_at'], reverse=True)
    typed.sort(key=lambda t: (-t['players'], -len(t['rounds'])))
    return typed


def _keys(sets):
    return {clue_key(clues) for s in sets for clues in s['rounds'].values()}


def own_sets(rows, day):
    """todays_sets, each set with its 'number' (1-based, as its admin card
    shows it) and 'late': a players' set that shares a round with the day
    before's, so that puzzle typed after it changed over. An approval is
    never late: James dated it."""
    sets, groups = todays_sets(rows, day)
    before = _keys(todays_sets(rows, day - timedelta(days=1))[0])
    for number, s in enumerate(sets, 1):
        s['number'] = number
        s['late'] = not s['site'] and bool(_keys([s]) & before)
    return sets, groups


def offered_sets(rows, day):
    """(today's, yesterday's): the sets the page has for the puzzle of `day`,
    then (OFFER_YESTERDAY) the day before's that share no round with those,
    while there's room under TODAYS_SETS_MAX.

    rows -- puzzle_rows of `day` and the two days before (any others are
            skipped)."""
    today = [s for s in own_sets(rows, day)[0] if not s['late']]
    yesterday = []
    if OFFER_YESTERDAY:
        have = _keys(today)
        for s in own_sets(rows, day - timedelta(days=1))[0]:
            if len(today) + len(yesterday) >= TODAYS_SETS_MAX:
                break
            if not s['late'] and not _keys([s]) & have:
                have |= _keys([s])
                yesterday.append(s)
    return today, yesterday


def page_sets(today, yesterday):
    """The sets as the page gets them: {'site', 'when' ('today' or
    'yesterday'), 'rounds': {'1': [clue words]}, 'solved': {'1': the solver's
    reply}}. With the answers along, a filled-in round needs no request of
    its own; 'solved' is empty while the word data won't load."""
    sets = []
    for when, some in (('today', today), ('yesterday', yesterday)):
        for s in some:
            rounds = {str(slot): clues.split() for slot, clues in sorted(s['rounds'].items())}
            solved = {}
            for n, words in rounds.items():
                clues = [w.lower() for w in words]
                reply = solve_round(clues, kind_of(clues))
                if reply is not None:
                    solved[n] = reply
            sets.append({'site': s['site'], 'when': when, 'rounds': rounds, 'solved': solved})
    return sets


def _read_sets(day):
    return page_sets(*offered_sets(puzzle_rows(day - timedelta(days=2), day), day))


# The sets for the puzzle of a day, as the page gets them (yesterday's after
# today's): read at most once a minute, and a failed read keeps the last sets
# (memo.py).
_sets = DayMemo(_read_sets, 'chainle_board_read_failed', ROUNDS_CACHE_SECONDS, ROUNDS_RETRY_SECONDS,
                prune=days_around(2))


def _board(day, sets):
    """What the page gets: the puzzle's day, how to say it, and its sets (None
    if they haven't been looked up)."""
    return {'day': day.isoformat(), 'label': f'{day:%A, %B} {day.day}', 'sets': sets}


def first_paint():
    """(board, fill) for the page as it arrives, so today's rounds are in the
    HTML itself: the board as the last lookup in this process left it, and
    the one set the page fills in (None unless there's exactly one for
    today, the script's own rule). Never reads the database: the page still
    asks for the newest."""
    if not CHAINLE_ROUNDS_LIVE:
        return None, None
    day = _puzzle_today()
    sets = _sets.peek(day)
    today = [s for s in sets or [] if s['when'] == 'today']
    return _board(day, sets), today[0] if len(today) == 1 else None


def _log_round(data):
    """A round a player used, sent the first time they take a hint on it or
    leave it solved. Always the same reply, stored or not: nothing is stored
    for a word the solver doesn't know, or for a date that can't be today
    anywhere."""
    round_no = data.get('round_no')
    if not (isinstance(round_no, int) and not isinstance(round_no, bool) and round_no in ROUND_SLOTS):
        raise ValidationError('round_no must be 1 to 5')
    clues = _any_clues(data.get('clues'))
    source = data.get('source')
    if source not in ROUND_SOURCES:
        raise ValidationError('source must be typed or edited')
    day = parse_played_on(data.get('played_on'), _today())
    if day is not None and _known(clues):
        store_round(day, crowd.player_hash('chainle'), crowd.prefix_hash('chainle'), round_no,
                    clue_text(clues), _utc_offset(data.get('utc_offset')), source)
    return jsonify(status='success')


def handle_rounds_action(data):
    """A round to log, or a request for today's rounds, posted to /chainle.
    Today's rounds are the same for every player, whatever their date (see
    above), and an empty list while dark, even to a direct call."""
    if data.get('action') == 'log_round':
        return _log_round(data)
    day = _puzzle_today()
    return jsonify(_board(day, _sets.get(day) if CHAINLE_ROUNDS_LIVE else []))


##### admin #####

ADMIN = '/chainle_admin'
# The clue words each round of a day takes: rounds 1-3 are two-word bridges,
# 4 a three-word bridge, 5 the closest meaning, on every site.
ROUND_CLUES = {1: 2, 2: 2, 3: 2, 4: 3, 5: 1}
ADMIN_TABS = ('rounds', 'reports', 'invalid', 'added')


def _back(**message):
    """Back to /chainle_admin as the admin left it after an action, with a
    message (see crowd.admin_return_url)."""
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


@bp.route(ADMIN)
@auth.login_required
def chainle_admin():
    """Today's rounds, what players reported, and the removed and allowed
    words. Each part still shows if another's tables can't be read.

    The Round Log tab went on 2026-11-22 (James asked): he had stopped
    logging rounds, and re-scoring the newest 100 of them on every load,
    after every restart and every word change, made the page slow. The
    chainle_rounds table keeps what he logged."""
    # With no tab asked for, it opens on Today's Rounds, the first tab
    # (James asked, 2026-10-29).
    args = request.args.to_dict()
    args.setdefault('tab', 'rounds')
    try:
        view, crowd_error = CHAINLE_CROWD.admin_view(args, request.path, tabs=ADMIN_TABS), None
    except Exception as e:
        print(f"Error loading chainle admin word lists: {e}")
        view = CHAINLE_CROWD.empty_view(ADMIN, args['tab'] if args['tab'] in ADMIN_TABS else 'rounds')
        crowd_error = f'{type(e).__name__}: {e}'
    rounds_days, rounds_error = _admin_rounds()
    best, best_error = _admin_best(rounds_days)
    return render_template('chainle_admin.html', **view, crowd_error=crowd_error,
                           data_ok=get_data() is not None, round_clues=ROUND_CLUES,
                           best=best, best_error=best_error, max_word=MAX_WORD_LEN,
                           rounds_days=rounds_days, rounds_error=rounds_error,
                           rounds_live=CHAINLE_ROUNDS_LIVE, board_sites=BOARD_SITES,
                           serve_crowd=SERVE_CROWD, link_min=LINK_MIN,
                           todays_sets_max=TODAYS_SETS_MAX, puzzle_today=_puzzle_today())


NO_CHOICE = 'Choose Remove word or Allow word first'


def _check_word(word):
    """An error message for a word the lists can't take, or None."""
    if not word.isalpha():
        return 'Word must be letters only'
    data = get_data()
    if data is not None and data.id(word) < 0:
        return f"{word} isn't in the solver's word list, so it is never suggested anyway"
    return None


@bp.route(ADMIN + '/add_word', methods=['POST'])
@auth.login_required
def chainle_add_word():
    """Take a word off the list ('invalid') or keep one on it ('missing':
    the -s filter and player reports leave it alone)."""
    word, kind = crowd.admin_form()
    if kind is None:
        return _back(error=NO_CHOICE)
    error = _check_word(word)
    if error:
        return _back(error=error)
    try:
        CHAINLE_CROWD.admin_set(word, kind)
    except Exception as e:
        print(f"Error adding chainle word: {e}")
        return _back(error='Database error')
    done = 'allowed: it stays on the list' if kind == 'missing' else 'taken off the list'
    return _back(success=f'{word} {done}')


@bp.route(ADMIN + '/remove_word', methods=['POST'])
@auth.login_required
def chainle_remove_word():
    """Undo an entry in either list, and reset that word's votes."""
    word, kind = crowd.admin_form()
    if kind is None:
        return _back(error=NO_CHOICE)
    if not word.isalpha():
        return _back(error='Word must be letters only')
    try:
        CHAINLE_CROWD.admin_remove(word, kind)
    except Exception as e:
        print(f"Error removing chainle word: {e}")
        return _back(error='Database error')
    return _back(success=f'{word} undone')


##### admin: today's rounds #####

def _admin_rounds():
    """(days, error) for the Today's Rounds tab: each recent day, newest
    first, with the sets offered (or that would be, while dark), the sets
    players typed with all five rounds (typed_sets, each with 'set_no': the
    offered set holding all its rounds, or None; James doesn't want the
    rest, 2026-10-29), every round players typed, and 'carried': the day
    before's set numbers offered a day longer (offered_sets). A day is a
    puzzle's (puzzle_day), as on the page."""
    today = _puzzle_today()
    first, last = today - timedelta(days=ADMIN_DAYS_BACK), today + timedelta(days=1)
    try:
        # From two days before the first, as offered_sets needs.
        rows = puzzle_rows(first - timedelta(days=2), last)
    except Exception as e:
        print(f"Error loading chainle admin rounds: {e}")
        return [], f'{type(e).__name__}: {e}'
    days = []
    day = last
    while day >= first:
        sets, groups = own_sets(rows, day)
        carried = [s['number'] for s in offered_sets(rows, day)[1]]
        if sets or groups or carried:
            where = set_numbers(sets)
            typed = [t for t in typed_sets(rows, day) if len(t['rounds']) == len(ROUND_SLOTS)]
            for t in typed:
                found = {where.get(key) for key in t['keys'].values()}
                t['set_no'] = found.pop() if len(found) == 1 else None
            days.append({'day': day, 'sets': sets, 'typed': typed, 'groups': groups, 'carried': carried,
                         'before': day - timedelta(days=1)})
        day -= timedelta(days=1)
    return days, None


def _admin_best(days):
    """(best, error). best is what the tab shows in the #1 boxes: {clue text:
    {'word', 'rank', 'top'}} for the rounds of the sets on it that have a
    confirmed word. With an error the words couldn't be read, so the boxes
    are empty for another reason than having none: the tab then shows no
    Save, which would take every word back."""
    texts = {text for d in days for s in d['sets'] for text in s['rounds'].values()}
    if not texts:
        return {}, None
    try:
        rows = _fetch("SELECT kind, clue_key, word, solver_rank, solver_top FROM chainle_best "
                      f"WHERE clue_key IN ({', '.join(['%s'] * len(texts))})",
                      tuple(sorted(clue_key(t) for t in texts)))
    except Exception as e:
        print(f"Error loading chainle confirmed words: {e}")
        return {}, f'{type(e).__name__}: {e}'
    by_round = {(kind, key): {'word': word, 'rank': rank, 'top': top} for kind, key, word, rank, top in rows}
    found = {t: by_round.get((kind_of(t.split()), clue_key(t))) for t in texts}
    return {t: row for t, row in found.items() if row}, None


def _best_from_form():
    """[(clues, word or None)] from a set's Save: each round's hidden clue
    words (round<n>_<m>) and its #1 box (best<n>), None for an empty box.
    Raises ValidationError."""
    rounds = []
    for n in ROUND_SLOTS:
        words = [w for w in (request.form.get(f'round{n}_{m}', '').strip() for m in (1, 2, 3)) if w]
        if not words:
            continue
        try:
            clues = _any_clues(words)
        except ValidationError as e:
            raise ValidationError(f'Round {n}: {e}')
        word = request.form.get(f'best{n}', '').strip().upper()
        if not word:
            rounds.append((clues, None))
            continue
        if not _WORD.fullmatch(word):
            raise ValidationError(f'Round {n}: the #1 word is one word, letters only')
        if word.lower() in clues:
            raise ValidationError(f'Round {n}: {word} is one of its clues')
        rounds.append((clues, word))
    if not rounds:
        raise ValidationError('Not a set')
    return rounds


@bp.route(ADMIN + '/save_best', methods=['POST'])
@auth.login_required
def chainle_save_best():
    """Save the #1 words of one set's rounds: each is served at the top of
    the list to anyone who enters its clues. An empty box takes a round's
    word back."""
    day = parse_iso_day(request.form.get('played_on', ''))
    if day is None:
        return _back(error='Not a date')
    try:
        rounds = _best_from_form()
    except ValidationError as e:
        return _back(error=str(e))
    try:
        saved, cleared, first = save_best(day, rounds)
    except Exception as e:
        print(f"Error saving chainle confirmed words: {e}")
        return _back(error='Database error')
    _forget_best()
    _sets.forget()    # the sets carry their answers
    if not saved and not cleared:
        return _back(error='Type at least one #1 word')
    said = [f"Saved {saved} #1 word{'' if saved == 1 else 's'} for {day:%m-%d} (the solver had {first} of them first)"] if saved else []
    if cleared:
        said.append(f"took {cleared} back")
    return _back(success=', '.join(said))


def _form_set():
    """{round: clue text} from a set's form on the Today's Rounds tab (its
    hidden round<n>_<m> words, in order), or None if anything in it isn't a
    round."""
    rounds = {}
    for n in ROUND_SLOTS:
        words = [w for w in (request.form.get(f'round{n}_{m}', '').strip() for m in (1, 2, 3)) if w]
        if words:
            text = ' '.join(w.upper() for w in words)
            if not _CLUE_TEXT.fullmatch(text):
                return None
            rounds[n] = text
    return rounds or None


def _approved_round(n):
    """Round n from an approve form, as stored, or None if it was left
    blank. One clue word per box (round<n>_1 to _3), as many as the round
    takes (ROUND_CLUES: every site's day is three pairs, a triple, then one
    word), each one the solver knows; else raise ValidationError. A word it
    doesn't know is a typo here, and players couldn't use it anyway."""
    words = [w for w in (request.form.get(f'round{n}_{m}', '').strip() for m in (1, 2, 3)) if w]
    if not words:
        return None
    if len(words) != ROUND_CLUES[n]:
        raise ValidationError(f'Round {n} takes {ROUND_CLUES[n]} clue word{"" if ROUND_CLUES[n] == 1 else "s"}')
    try:
        clues = _any_clues(words)
    except ValidationError as e:
        raise ValidationError(f'Round {n}: {e}')
    if not _known(clues):
        raise ValidationError(f"Round {n}: a word isn't in the solver's list. Check the spelling")
    return clue_text(clues)


@bp.route(ADMIN + '/approve_rounds', methods=['POST'])
@auth.login_required
def chainle_approve_rounds():
    """Offer these rounds as one site's set for the puzzle of `played_on`,
    ahead of the players' sets: James's own game. The tab's form
    sends what he typed; a set's Approve (one the players settled, or one a
    player typed) sends its rounds. It replaces that site's whole set for
    the day; a round left blank is just not in it."""
    day = parse_iso_day(request.form.get('played_on', ''))
    site = request.form.get('site', '')
    if day is None or site not in BOARD_SITES:
        return _back(error='Choose a date and a site')
    try:
        rounds = {n: text for n in ROUND_SLOTS if (text := _approved_round(n))}
    except ValidationError as e:
        return _back(error=str(e))
    if not rounds:
        return _back(error="Type at least one round's clue words")
    try:
        store_approval(day, site, rounds)
    except Exception as e:
        print(f"Error approving chainle rounds: {e}")
        return _back(error='Database error')
    _sets.forget()
    count = f"{len(rounds)} round{'' if len(rounds) == 1 else 's'}"
    return _back(success=f"Approved {count} of {site} for {day:%m-%d}")


@bp.route(ADMIN + '/unapprove_rounds', methods=['POST'])
@auth.login_required
def chainle_unapprove_rounds():
    """Undo one day's approval of a site: the players' sets decide again,
    and none of their rounds is touched."""
    day = parse_iso_day(request.form.get('played_on', ''))
    site = request.form.get('site', '')
    if day is None or site not in BOARD_SITES:
        return _back(error='Not an approval')
    try:
        removed = remove_approval(day, site)
    except Exception as e:
        print(f"Error undoing chainle approval: {e}")
        return _back(error='Database error')
    _sets.forget()
    if not removed:
        return _back(error=f'Nothing of {site} was approved for {day:%m-%d}')
    return _back(success="Approval undone: the players' sets decide again")


def _removed(removed, day):
    return f"Removed {removed} entr{'y' if removed == 1 else 'ies'} on {day:%m-%d}"


@bp.route(ADMIN + '/remove_set', methods=['POST'])
@auth.login_required
def chainle_remove_set():
    """Reject a set the players settled: delete every player's entry of its
    rounds that day (junk, or staging tests: staging writes the same table).
    Approvals stay."""
    day = parse_iso_day(request.form.get('played_on', ''))
    rounds = _form_set()
    if day is None or rounds is None:
        return _back(error='Not a set')
    try:
        removed = remove_rounds(day, sorted(set(rounds.values())))
    except Exception as e:
        print(f"Error removing a chainle set: {e}")
        return _back(error='Database error')
    _sets.forget()
    return _back(success=_removed(removed, day))


@bp.route(ADMIN + '/remove_typed_set', methods=['POST'])
@auth.login_required
def chainle_remove_typed_set():
    """Reject a set players typed: delete the entries of every player who
    typed exactly these rounds that day, as the tab showed them together.
    If one of them has changed a round since, nothing goes. Approvals stay."""
    day = parse_iso_day(request.form.get('played_on', ''))
    rounds = _form_set()
    if day is None or rounds is None:
        return _back(error='Not a set')
    try:
        keys = {n: clue_key(clues) for n, clues in rounds.items()}
        typed = next((t for t in typed_sets(puzzle_rows(day, day), day) if t['keys'] == keys), None)
        if typed is None:
            return _back(error='Nobody has exactly that set any more. Reload the page and look again')
        removed = remove_players(day, typed['voters'])
    except Exception as e:
        print(f"Error removing a chainle typed set: {e}")
        return _back(error='Database error')
    _sets.forget()
    return _back(success=_removed(removed, day))
