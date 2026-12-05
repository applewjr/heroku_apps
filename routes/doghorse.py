"""DogHorse: the /doghorse page, its puzzle and score requests, and
/doghorse_admin, where James queues puzzles.

The game is James's own; functions/doghorse.py has its rules and math. One
puzzle a day, the same for everyone on the same date. The day is the
player's own, sent by the page from its device clock, and a puzzle is served
for any date that is today somewhere on Earth, never a day further ahead.
Scores are worked out here, so the answer map never reaches the page before
the last round.

Puzzles live in doghorse_puzzles (mysql_tables/doghorse_puzzles.sql), one
per day. James pastes sets of five words on /doghorse_admin. Each is checked
again here before it's queued, by default into the first free day after
every date that is already today somewhere, so a day being played never
changes under its players. A day with no puzzle replays an older one, so
the page keeps working if the queue runs dry.
"""

import json
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from extensions import INTERACTIVE_LIMITS, auth, db_cursor, limiter, log_page_visit, pst_now_str
from functions import doghorse as dh
from helpers import ISO_DATE, ValidationError, json_object, make_schema_data, parse_iso_day
from monitoring import alerts

bp = Blueprint('doghorse', __name__)

PAGE = 'doghorse.html'
PATH = '/doghorse'
ADMIN = '/doghorse_admin'
URL = 'https://www.jamesapplewhite.com/doghorse'
TITLE = 'DogHorse - Daily Word Association Game'
DESCRIPTION = ('DogHorse is a daily word association game. Drag five words so related words sit close '
               'together and unrelated words far apart, one more word each round.')

# While False, /doghorse is a playtest: noindex, and off the menu, the home
# page and the sitemap. Launching is True here plus those three entries.
LISTED = False


##### days #####

def _utc_now():
    """The time now, in UTC. A name of this module's own, so tests can set
    the clock."""
    return datetime.now(timezone.utc)


def live_days():
    """(earliest, latest): the dates that are today somewhere on Earth, from
    UTC-12 to UTC+14."""
    now = _utc_now()
    return (now - timedelta(hours=12)).date(), (now + timedelta(hours=14)).date()


def number_of(day, first):
    """A day's puzzle number: puzzle #1 is the first day ever queued (`first`),
    so there's no date to set by hand. None before it, or with no puzzles."""
    return (day - first).days + 1 if first is not None and day >= first else None


def _player_day(value):
    """The day a player asks for: YYYY-MM-DD, today somewhere on Earth, or
    the day before the earliest (a game started before midnight can still
    finish). Never a day ahead of every time zone."""
    day = parse_iso_day(value) if isinstance(value, str) and ISO_DATE.fullmatch(value) else None
    if day is None:
        raise ValidationError('day must be a YYYY-MM-DD date')
    earliest, latest = live_days()
    if not earliest - timedelta(days=1) <= day <= latest:
        raise ValidationError("that day's puzzle isn't open")
    return day


##### the table #####

_COLUMNS = 'play_day, words, puzzle'
# A served day is read again after this long. Days still to come are never
# served, and a live day that has its own puzzle never changes, so no player
# sees a puzzle change mid-game (_clear_cache covers this process at once).
CACHE_SECONDS = 600
# A day with no puzzle of its own (nothing, or a replay) is read again sooner:
# James may move one onto it, as for a test on the first day.
MISS_SECONDS = 60
_puzzle_cache = {}
_first = {'value': None, 'expires': 0.0}
# A day with no puzzle replays one older than this many days if there is one.
REPLAY_AFTER_DAYS = 60


def _fetch(sql, params=()):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def _decode(row):
    day, words, puzzle = row
    return {'day': day, 'words': words.split(), 'puzzle': json.loads(puzzle)}


def _clear_cache():
    _puzzle_cache.clear()
    _first.update(value=None, expires=0.0)


def first_day():
    """The first day ever queued: puzzle #1. None with no puzzles, or when
    the table can't be read (the page then shows no number)."""
    if _first['expires'] > time.time():
        return _first['value']
    try:
        rows = _fetch("SELECT MIN(play_day) FROM doghorse_puzzles")
    except Exception as e:
        print(f"Error reading the first doghorse day: {e}")
        return None
    _first.update(value=rows[0][0] if rows else None, expires=time.time() + CACHE_SECONDS)
    return _first['value']


def puzzle_for(day):
    """The puzzle served on `day`: its own, or, with none queued, an older
    one picked the same way for every player ('replay' says which). None
    when no older puzzle exists either. Raises when the table can't be
    read."""
    hit = _puzzle_cache.get(day)
    if hit and hit[0] > time.time():
        return hit[1]
    rows = _fetch(f"SELECT {_COLUMNS} FROM doghorse_puzzles WHERE play_day = %s", (day,))
    value = dict(_decode(rows[0]), replay=False) if rows else None
    if value is None:
        older = [r[0] for r in _fetch("SELECT play_day FROM doghorse_puzzles WHERE play_day < %s "
                                      "ORDER BY play_day", (day,))]
        settled = [d for d in older if d <= day - timedelta(days=REPLAY_AFTER_DAYS)] or older
        if settled:
            pick = settled[day.toordinal() % len(settled)]
            rows = _fetch(f"SELECT {_COLUMNS} FROM doghorse_puzzles WHERE play_day = %s", (pick,))
            value = dict(_decode(rows[0]), replay=True) if rows else None
    own = value is not None and not value['replay']
    _puzzle_cache[day] = (time.time() + (CACHE_SECONDS if own else MISS_SECONDS), value)
    return value


def _served(day):
    """(puzzle, None), or (None, an error reply) when it can't be served."""
    try:
        p = puzzle_for(day)
    except Exception as e:
        alerts.alert_throttled('doghorse_puzzle_read_failed', exc=type(e).__name__, msg=e)
        return None, (jsonify(error='unavailable'), 503)
    if p is None:
        return None, (jsonify(error='none'), 404)
    return p, None


##### the page #####

def _render_game(test=None, **extra):
    """The game page. `test` puts it in test play (/doghorse_admin/try)."""
    return render_template(PAGE, title=TITLE, description=DESCRIPTION, url=URL, min_spacing=dh.MIN_SPACING,
                           round_sizes=list(dh.ROUND_SIZES), test=test, **extra)


@bp.route(PATH)
@limiter.limit(INTERACTIVE_LIMITS)
def doghorse_page():
    """The game. Its script asks for the player's day's puzzle once loaded."""
    log_page_visit(PAGE)
    return _render_game(schema_data=make_schema_data(TITLE, DESCRIPTION, URL), listed=LISTED)


@bp.route(PATH + '/puzzle')
@limiter.limit(INTERACTIVE_LIMITS)
def doghorse_puzzle():
    """The words of the player's day's puzzle, in the order they arrive.
    Nothing else: the scores come one round at a time."""
    day = _player_day(request.args.get('day'))
    p, error = _served(day)
    if error:
        return error
    return jsonify(day=day.isoformat(), number=number_of(day, first_day()), words=p['words'], replay=p['replay'])


@bp.route(PATH + '/score', methods=['POST'])
@limiter.limit(INTERACTIVE_LIMITS)
def doghorse_score():
    """Score one round: {day, round, words, points} -> {score, marks}, and on
    the last round the reference map laid over the player's own, and the
    closest and farthest pairs. `words` must be the day's puzzle as the page
    shows it; a 409 says it changed (James queued that day's own puzzle
    after the page loaded a replay), so the page starts over."""
    data = json_object()
    day = _player_day(data.get('day'))
    rnd, points = _round_from(data)
    p, error = _served(day)
    if error:
        return error
    if data.get('words') != p['words']:
        return jsonify(error='changed'), 409
    return jsonify(_scored(p['puzzle'], rnd, points))


def _round_from(data):
    """(round, points) from a score request, checked. Raises ValidationError."""
    rnd = data.get('round')
    if not isinstance(rnd, int) or isinstance(rnd, bool) or rnd not in (1, 2, 3):
        raise ValidationError('round must be 1, 2 or 3')
    try:
        return rnd, dh.board_points(data.get('points'), dh.ROUND_SIZES[rnd - 1])
    except ValueError as e:
        raise ValidationError(str(e))


def _scored(puzzle, rnd, points):
    """A round's reply: {score, marks}, and on the last round the reference
    map laid over the player's own, and the closest and farthest pairs."""
    n = dh.ROUND_SIZES[rnd - 1]
    reply = dh.score(points, puzzle['nb'], puzzle['w2v'], n, puzzle['refs'][rnd - 1])
    if rnd == len(dh.ROUND_SIZES):
        reply['reference'] = dh.align(puzzle['refs'][-1], points)
        reply['closest'], reply['farthest'] = dh.extremes(puzzle['nb'])
    return reply


##### admin #####

# Lines one Check takes: each is about a quarter of a second, and Heroku
# gives a request 30.
MAX_LINES = 40
# Fewer queued days than this from the latest live day on, and the page says so.
LOW_QUEUE_DAYS = 14


def _word_data():
    """(Chainle data, Semantle data) for the checker; either may be None if
    its file won't load (the checker then says so)."""
    from routes import chainle, semantle
    return chainle.get_data(), semantle.get_data()


def queued_rows(first):
    """Every queued puzzle from `first` on, oldest first: (day, words)."""
    return [(row[0], row[1].split())
            for row in _fetch("SELECT play_day, words FROM doghorse_puzzles WHERE play_day >= %s "
                              "ORDER BY play_day", (first,))]


def _recent_words(rows, today):
    return {w for day, words in rows if day >= today - timedelta(days=dh.REPEAT_DAYS) for w in words}


def check_lines(text, rows):
    """Check each pasted line: (results, error). A result is the checker's
    verdict plus the line, its pinned day (or None) and a refusal of that
    day, if any."""
    lines = [line for line in (text or '').splitlines() if line.strip()]
    if not lines:
        return [], 'Paste one set of five words per line.'
    if len(lines) > MAX_LINES:
        return [], f'Up to {MAX_LINES} lines at a time, please (that was {len(lines)}).'
    cd, sd = _word_data()
    if cd is None:
        return [], "The word data didn't load, so nothing can be checked."
    earliest, _latest = live_days()
    taken = {day for day, _words in rows}
    recent = _recent_words(rows, earliest)
    results = []
    for line in lines:
        master = dh.parse_master(line)
        if master is not None:
            # A key-word line: checked and playable in test play, never
            # queued (the daily game is five words for now).
            _day_text, word, groups = master
            verdict = dh.check_master(word, groups, cd, sd, recent)
            verdict.update(line=dh.master_line(word, groups), day=None, day_error=None, is_master=True)
            results.append(verdict)
            continue
        day_text, words = dh.parse_line(line)
        verdict = dh.check(words, cd, sd, recent)
        verdict['line'] = line.strip()
        verdict['day'] = day_text
        verdict['day_error'] = None
        verdict['is_master'] = False
        if day_text is not None:
            day = parse_iso_day(day_text)
            if day is None:
                verdict['day_error'] = f'{day_text} is not a real date'
            elif day < earliest:
                verdict['day_error'] = f'{day_text} has passed everywhere'
            elif day in taken:
                verdict['day_error'] = f'{day_text} already has a puzzle'
        results.append(verdict)
    return results, None


def place(results, rows):
    """The day each passing result goes to: its pinned day, or else the
    first free day after every live day. Returns [(day, verdict)]."""
    _earliest, latest = live_days()
    taken = {day for day, _words in rows}
    pinned = {parse_iso_day(v['day']) for v in results if v['day']}
    out = []
    day = latest + timedelta(days=1)
    for v in results:
        if v['day']:
            out.append((parse_iso_day(v['day']), v))
            continue
        while day in taken or day in pinned:
            day += timedelta(days=1)
        out.append((day, v))
        taken.add(day)
    return out


def store_puzzles(placed):
    """Queue these puzzles, all or none. Raises (a taken day or a set queued
    already): the admin page says what happened."""
    now = pst_now_str()
    with db_cursor() as (conn, cursor):
        cursor.execute("START TRANSACTION")
        try:
            for day, v in placed:
                cursor.execute(
                    "INSERT INTO doghorse_puzzles (play_day, words, puzzle, created_at) VALUES (%s, %s, %s, %s)",
                    (day, ' '.join(v['words']), json.dumps(v['puzzle'], separators=(',', ':')), now))
            conn.commit()
        except Exception:
            try:
                cursor.execute("ROLLBACK")
            except Exception:
                pass
            raise
    _clear_cache()


def remove_puzzle(day):
    """Take one day's puzzle off the queue. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM doghorse_puzzles WHERE play_day = %s", (day,))
        removed = cursor.rowcount
        conn.commit()
    _clear_cache()
    return removed


def swap_puzzles(first, second):
    """Swap two days' puzzles (or move one to an empty day), both writes or
    neither. Returns (first had a puzzle, second had a puzzle)."""
    parking = date(1000, 1, 1)
    with db_cursor() as (conn, cursor):
        cursor.execute("START TRANSACTION")
        try:
            cursor.execute("UPDATE doghorse_puzzles SET play_day = %s WHERE play_day = %s", (parking, first))
            had_first = cursor.rowcount > 0
            cursor.execute("UPDATE doghorse_puzzles SET play_day = %s WHERE play_day = %s", (first, second))
            had_second = cursor.rowcount > 0
            cursor.execute("UPDATE doghorse_puzzles SET play_day = %s WHERE play_day = %s", (second, parking))
            conn.commit()
        except Exception:
            try:
                cursor.execute("ROLLBACK")
            except Exception:
                pass
            raise
    _clear_cache()
    return had_first, had_second


def _back(**message):
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


def _admin_view(results=None, text='', check_error=None):
    earliest, latest = live_days()
    try:
        rows, load_error = queued_rows(earliest - timedelta(days=1)), None
    except Exception as e:
        print(f"Error loading doghorse admin queue: {e}")
        rows, load_error = [], f'{type(e).__name__}: {e}'
    ahead = [day for day, _words in rows if day > latest]
    first = first_day()
    return render_template('doghorse_admin.html', rows=rows, load_error=load_error, results=results,
                           text=text, check_error=check_error, earliest=earliest, latest=latest,
                           number_of=lambda day: number_of(day, first), ahead=len(ahead),
                           low=len(ahead) < LOW_QUEUE_DAYS, low_days=LOW_QUEUE_DAYS, max_lines=MAX_LINES,
                           listed=LISTED)


@bp.route(ADMIN)
@auth.login_required
def doghorse_admin():
    """The queue, from the earliest live day on, and the paste box."""
    return _admin_view()


@bp.route(ADMIN + '/check', methods=['POST'])
@auth.login_required
def doghorse_admin_check():
    """Check the pasted lines and show each verdict. Nothing is queued yet."""
    text = request.form.get('lines', '')
    earliest, _latest = live_days()
    try:
        rows = queued_rows(earliest - timedelta(days=dh.REPEAT_DAYS))
    except Exception as e:
        return _admin_view(text=text, check_error=f"The queue couldn't be read: {type(e).__name__}: {e}")
    results, error = check_lines(text, rows)
    return _admin_view(results=results, text=text, check_error=error)


@bp.route(ADMIN + '/add', methods=['POST'])
@auth.login_required
def doghorse_admin_add():
    """Queue the lines ticked after a Check. Each is checked again here (the
    form is never trusted); any that fails now is left out and named."""
    picked = request.form.getlist('line')
    if not picked:
        return _back(error='Tick at least one set to add.')
    earliest, _latest = live_days()
    try:
        rows = queued_rows(earliest - timedelta(days=dh.REPEAT_DAYS))
    except Exception as e:
        return _back(error=f"The queue couldn't be read: {type(e).__name__}: {e}")
    results, error = check_lines('\n'.join(picked), rows)
    if error:
        return _back(error=error)
    good = [v for v in results if v['ok'] and not v['day_error'] and not v['is_master']]
    bad = [v['line'] + (' (key-word: test play only)' if v['is_master'] else '')
           for v in results if v not in good]
    if not good:
        return _back(error='None of those passed the check: ' + '; '.join(bad))
    placed = place(good, rows)
    try:
        store_puzzles(placed)
    except Exception as e:
        print(f"Error queueing doghorse puzzles: {e}")
        return _back(error=f'Nothing was queued: {type(e).__name__}: {e}')
    message = f"Queued {len(placed)}: {placed[0][0].isoformat()} to {placed[-1][0].isoformat()}."
    if bad:
        message += ' Left out (failed the check now): ' + '; '.join(bad)
    return _back(success=message)


def _future_day(value):
    """A day James may change: a real date after every live day."""
    day = parse_iso_day(value) if isinstance(value, str) and ISO_DATE.fullmatch(value) else None
    if day is None:
        return None, 'Not a date.'
    if day <= live_days()[1]:
        return None, f"{day.isoformat()} is already today somewhere, so players may be on it."
    return day, None


@bp.route(ADMIN + '/remove', methods=['POST'])
@auth.login_required
def doghorse_admin_remove():
    day, error = _future_day(request.form.get('day'))
    if error:
        return _back(error=error)
    try:
        removed = remove_puzzle(day)
    except Exception as e:
        return _back(error=f'Nothing was removed: {type(e).__name__}: {e}')
    if not removed:
        return _back(error=f'{day.isoformat()} had no puzzle.')
    return _back(success=f"Removed {day.isoformat()}'s puzzle.")


def _open_day(value):
    """A day a puzzle may move to: after every live day, or a live day with
    no puzzle of its own yet, such as today before the first puzzle. No one
    can be partway through a puzzle that isn't there; a player partway
    through that day's replay is told it changed and starts over."""
    day = parse_iso_day(value) if isinstance(value, str) and ISO_DATE.fullmatch(value) else None
    if day is None:
        return None, 'Not a date.'
    earliest, latest = live_days()
    if day < earliest:
        return None, f'{day.isoformat()} has passed everywhere.'
    if day <= latest:
        try:
            taken = _fetch(f"SELECT {_COLUMNS} FROM doghorse_puzzles WHERE play_day = %s", (day,))
        except Exception as e:
            return None, f"The queue couldn't be read: {type(e).__name__}: {e}"
        if taken:
            return None, f"{day.isoformat()} is already today somewhere and has a puzzle, so players may be on it."
    return day, None


@bp.route(ADMIN + '/swap', methods=['POST'])
@auth.login_required
def doghorse_admin_swap():
    """Swap two days' puzzles, or move one to an empty day. The day it comes
    from is never live; the day it goes to may be, if it has no puzzle."""
    first, error = _future_day(request.form.get('day'))
    if not error:
        second, error = _open_day(request.form.get('other'))
    if error:
        return _back(error=error)
    if first == second:
        return _back(error='Pick two different days.')
    try:
        had_first, had_second = swap_puzzles(first, second)
    except Exception as e:
        return _back(error=f'Nothing moved: {type(e).__name__}: {e}')
    if not (had_first or had_second):
        return _back(error='Neither day had a puzzle.')
    if had_first and had_second:
        return _back(success=f'Swapped {first.isoformat()} and {second.isoformat()}.')
    src, dst = (first, second) if had_first else (second, first)
    return _back(success=f"Moved {src.isoformat()}'s puzzle to {dst.isoformat()}.")


##### test play #####

TRY = ADMIN + '/try'
# Typed sets already checked for test play, so a round doesn't check again.
_try_checked = OrderedDict()
TRY_CHECKED_KEEP = 16


def _checked_words(text):
    """(words, puzzle, error) for five typed words: the checker's puzzle,
    or why they fail."""
    _day, words = dh.parse_line(text or '')
    key = tuple(words)
    if key in _try_checked:
        return words, _try_checked[key], None
    cd, sd = _word_data()
    if cd is None:
        return words, None, "The word data didn't load."
    verdict = dh.check(words, cd, sd)
    if not verdict['ok']:
        return words, None, 'Those words fail the check: ' + '; '.join(verdict['errors'])
    _try_checked[key] = verdict['puzzle']
    while len(_try_checked) > TRY_CHECKED_KEEP:
        _try_checked.popitem(last=False)
    return verdict['words'], verdict['puzzle'], None


def _checked_master(text):
    """(line, puzzle, error) for a key-word line: the checker's puzzle,
    or why it fails. Kept like _checked_words."""
    parsed = dh.parse_master(text)
    if parsed is None:
        return None, None, 'A key-word line is: word | two words | three words | four words.'
    _day, master, groups = parsed
    line = dh.master_line(master, groups)
    if line in _try_checked:
        return line, _try_checked[line], None
    cd, sd = _word_data()
    if cd is None:
        return line, None, "The word data didn't load."
    verdict = dh.check_master(master, groups, cd, sd)
    if not verdict['ok']:
        return line, None, 'That key-word puzzle fails the check: ' + '; '.join(verdict['errors'])
    _try_checked[line] = verdict['puzzle']
    while len(_try_checked) > TRY_CHECKED_KEEP:
        _try_checked.popitem(last=False)
    return line, verdict['puzzle'], None


def _scored_master(puzzle, rnd, points):
    """A key-word round's reply: each round is a board of its own, so every
    round shows its answer map, laid over the player's with its key word
    exactly on theirs."""
    rp = puzzle['rounds'][rnd - 1]
    reply = dh.score(points, rp['nb'], rp['w2v'], len(rp['words']), rp['ref'])
    reply['reference'] = dh.align(rp['ref'], points, anchor=0)
    reply['closest'], reply['farthest'] = dh.extremes(rp['nb'])
    return reply


def _day_puzzle(value):
    """(day, row, error) for one queued day's own puzzle: any day, past,
    live or still to come. Raises when the table can't be read."""
    day = parse_iso_day(value) if isinstance(value, str) and ISO_DATE.fullmatch(value) else None
    if day is None:
        return None, None, 'Not a date.'
    rows = _fetch(f"SELECT {_COLUMNS} FROM doghorse_puzzles WHERE play_day = %s", (day,))
    if not rows:
        return day, None, f'{day.isoformat()} has no puzzle.'
    return day, _decode(rows[0]), None


@bp.route(TRY)
@auth.login_required
def doghorse_try():
    """Test play: any queued day (?day=, past, live or still to come) or any
    five words that pass the check (?words=), as often as James likes.
    Nothing is saved, and his own game on /doghorse is never touched. With
    neither, the current or next queued puzzle; with nothing queued, the
    page says so (it's linked from /jj_admin, so it always opens). A
    key-word line (word | two | three | four) plays that format."""
    text = request.args.get('words')
    if text and dh.parse_master(text) is not None:
        line, puzzle, error = _checked_master(text)
        if error:
            return _back(error=error)
        master = puzzle['master']
        return _test_page({'format': 'master', 'key': {'master': line}, 'master': master,
                           'rounds': [rp['words'] for rp in puzzle['rounds']],
                           'words': puzzle['rounds'][0]['words'],
                           'label': f"key word {master.upper()}"})
    if text:
        words, _puzzle, error = _checked_words(text)
        if error:
            return _back(error=error)
        return _test_page({'key': {'words': words}, 'words': words, 'label': 'your five words'})
    value = request.args.get('day')
    try:
        if not value:
            ahead = queued_rows(live_days()[0])
            if not ahead:
                return _test_page({'key': None, 'words': None, 'label': 'nothing to play',
                                   'empty': 'Nothing is queued to play yet. Add puzzles on the admin page, '
                                            'or test five words of your own there.'})
            value = ahead[0][0].isoformat()
        day, row, error = _day_puzzle(value)
    except Exception as e:
        return _back(error=f"The queue couldn't be read: {type(e).__name__}: {e}")
    if error:
        return _back(error=error)
    number = number_of(day, first_day())
    return _test_page({'key': {'day': day.isoformat()}, 'words': row['words'],
                       'label': day.isoformat() + (f' (#{number})' if number else '')})


def _test_page(test):
    return _render_game(test=test, listed=False, schema_data=None)


@bp.route(TRY + '/score', methods=['POST'])
@auth.login_required
def doghorse_try_score():
    """Score a test-play round: {day or words, round, points}, the same reply
    as /doghorse/score. Reads only; nothing is written."""
    data = json_object()
    rnd, points = _round_from(data)
    if data.get('master') is not None:
        if not isinstance(data['master'], str):
            raise ValidationError('master must be a key-word line')
        _line, puzzle, error = _checked_master(data['master'])
        if error:
            return jsonify(error=error), 400
        return jsonify(_scored_master(puzzle, rnd, points))
    words = data.get('words')
    if words is not None:
        if not (isinstance(words, list) and all(isinstance(w, str) for w in words)):
            raise ValidationError('words must be a list of five words')
        _words, puzzle, error = _checked_words(' '.join(words))
    else:
        try:
            _day, row, error = _day_puzzle(data.get('day'))
        except Exception as e:
            alerts.alert_throttled('doghorse_puzzle_read_failed', exc=type(e).__name__, msg=e)
            return jsonify(error='unavailable'), 503
        puzzle = row['puzzle'] if row else None
    if error:
        return jsonify(error=error), 400
    return jsonify(_scored(puzzle, rnd, points))
