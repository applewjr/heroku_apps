"""DogHorse: the /doghorse page, its puzzle and score requests, and
/doghorse_admin, where James queues puzzles.

The game is James's own; functions/doghorse.py has its rules and math. One
puzzle a day, the same for everyone on the same date: a key word with two,
two, three, three and then four new words, a board of its own each round,
each worth 20 points (functions/doghorse.ROUND_POINTS). The day is
the player's own, sent by the page from its device clock, and a puzzle is
served for any date that is today somewhere on Earth, never a day further
ahead. Scores are worked out here, so a round's answer map reaches the page
only once the player locks that round in.

Puzzles live in doghorse_puzzles (mysql_tables/doghorse_puzzles.sql), one
per day. James pastes puzzle lines (`key | two | two | three | three | four`) on
/doghorse_admin. Each is checked again here before it's queued, by default
into the first free day after every date that is already today somewhere,
so a day being played never changes under its players. A day with no
puzzle replays an older one, so the page keeps working if the queue runs
dry.
"""

import json
import re
import time
from collections import OrderedDict
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from extensions import (INTERACTIVE_LIMITS, auth, db_cursor, enqueue_write, limiter, log_page_visit, pst_now_str,
                        real_site)
from functions import doghorse as dh
from helpers import PACIFIC, ISO_DATE, ValidationError, json_object, make_schema_data, parse_iso_day, visitor_hash
from monitoring import alerts

bp = Blueprint('doghorse', __name__)

PAGE = 'doghorse.html'
PATH = '/doghorse'
ADMIN = '/doghorse_admin'
URL = 'https://www.jamesapplewhite.com/doghorse'
TITLE = 'DogHorse - Daily Word Association Game'
DESCRIPTION = ("DogHorse is a daily word association game. Drag the day's key word and its new words so "
               "related words sit close and unrelated words far apart.")

# While False, /doghorse stays out of search: noindex, and off the sitemap.
# In search from 2026-12-06 (James), still tagged Beta (helpers.BETA_PAGES)
# as the other Beta pages are. Back to False means taking its sitemap entry
# (routes/misc.py) out too; tests/test_doghorse.py checks the two agree.
INDEXED = True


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
# Replays come only from days at least this far back: they had passed
# everywhere before `day` opened anywhere, so no puzzle can be added to them,
# and a day's replay can't change while players are on it.
REPLAY_FROM_DAYS = 3


def _fetch(sql, params=()):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def _decode(row):
    """A stored row as it's served: {day, line, rounds, puzzle}, rounds being
    each round's words, the key word first. None for a row of an older shape
    (the five-word sets, or the three-round puzzles before scoring version
    3): that day has no puzzle."""
    day, line, puzzle = row
    try:
        puzzle = json.loads(puzzle)
        rounds = [rp['words'] for rp in puzzle['rounds']]
    except (ValueError, TypeError, KeyError):
        return None
    if len(rounds) != len(dh.ROUND_SIZES):
        return None
    return {'day': day, 'line': line, 'rounds': rounds, 'puzzle': puzzle}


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


def _row_for(day):
    rows = _fetch(f"SELECT {_COLUMNS} FROM doghorse_puzzles WHERE play_day = %s", (day,))
    return _decode(rows[0]) if rows else None


def puzzle_for(day):
    """The puzzle served on `day`: its own, or, with none queued, an older
    one picked the same way for every player ('replay' says which). None
    when no older puzzle exists either. Raises when the table can't be
    read."""
    hit = _puzzle_cache.get(day)
    if hit and hit[0] > time.time():
        return hit[1]
    value = _row_for(day)
    if value is not None:
        value['replay'] = False
    else:
        older = [r[0] for r in _fetch("SELECT play_day FROM doghorse_puzzles WHERE play_day < %s "
                                      "ORDER BY play_day", (day - timedelta(days=REPLAY_FROM_DAYS - 1),))]
        settled = [d for d in older if d <= day - timedelta(days=REPLAY_AFTER_DAYS)] or older
        if settled:
            value = _row_for(settled[day.toordinal() % len(settled)])
            if value is not None:
                value['replay'] = True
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


##### the log #####

# What players do, for counting them and for tuning the puzzles and their
# scoring later: a doghorse_log row (mysql_tables/doghorse_log.sql) per puzzle
# loaded, first move, round locked in and Share pressed. Rows go through
# extensions.enqueue_write, so a request never waits on the database, and a
# database that's down costs rows, never a page. No names or addresses: the
# visitor id is app_visits' (helpers.visitor_hash), which changes every day,
# and the play id is the page's own, new each day.
LOG_SQL = ("INSERT INTO doghorse_log (logged_at, kind, mode, admin, play_day, puzzle, replay, visitor, play, "
           "played_before, round_no, score, scoring_version, seconds, moves, points, marks) "
           "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)")
# The user agents vw_prod_traffic_today leaves out, and the health probe:
# not players, so not logged.
_NOT_PLAYERS = re.compile(r'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|'
                          r'preview|monitor|lighthouse|jj-healthcheck')
_PLAY_ID = re.compile(r'[0-9a-f]{12}')
_MARK_LETTERS = {'ok': 'o', 'shorter': 's', 'longer': 'l'}
# The longest puzzle line kept: fifteen words of up to 8 letters fit in 141.
LINE_MAX = 160
SECONDS_MAX = 3600
MOVES_MAX = 9999


def _whole(value, top):
    """A count from the page, capped at `top`; None if it isn't one."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return min(value, top)


def _page_fields(data):
    """What the page adds to a log row, each None (or 0) when missing or odd,
    so a log row never fails the request it rides on: `play`, its id for the
    day's game; `played_before`, 0 for the browser's first day, 1 played an
    earlier day, 2 played yesterday too; `admin`, set by a browser that has opened test play."""
    play, before = data.get('play'), data.get('played_before')
    if isinstance(before, str) and before in ('0', '1', '2'):
        before = int(before)
    return {'play': play if isinstance(play, str) and _PLAY_ID.fullmatch(play) else None,
            'played_before': before if before in (0, 1, 2) and not isinstance(before, bool) else None,
            'admin': data.get('admin') in (1, True, '1')}


def _log(kind, mode, line, page, play_day=None, replay=False, round_no=None, reply=None, points=None,
         seconds=None, moves=None):
    """Queue one doghorse_log row for this request; never blocks or raises."""
    user_agent = (request.user_agent.string or 'No User-Agent')[:250]
    if _NOT_PLAYERS.search(user_agent.lower()):
        return
    now = datetime.now(PACIFIC)
    try:
        # As log_page_visit makes it, so the two tables' ids match.
        visitor = visitor_hash(now.date(), user_agent)
    except Exception:
        visitor = None
    admin = mode == 'test' or page['admin'] or not real_site()
    score = version = point_text = marks = None
    if reply is not None:
        score, version = reply['score'], reply['v']
        marks = ''.join(_MARK_LETTERS.get(m, '?') for m in reply['marks'])
        point_text = json.dumps([[round(x, 4), round(y, 4)] for x, y in points], separators=(',', ':'))
    enqueue_write(LOG_SQL, (pst_now_str(now), kind, mode, int(admin), play_day, line[:LINE_MAX], int(bool(replay)),
                            visitor, page['play'], page['played_before'], round_no, score, version, seconds, moves,
                            point_text, marks))


def _log_round(mode, line, rnd, points, reply, data, play_day=None, replay=False):
    _log('round', mode, line, _page_fields(data), play_day=play_day, replay=replay, round_no=rnd, reply=reply,
         points=points, seconds=_whole(data.get('seconds'), SECONDS_MAX), moves=_whole(data.get('moves'), MOVES_MAX))


##### the page #####

def _render_game(test=None, **extra):
    """The game page. `test` puts it in test play (/doghorse_admin/try)."""
    return render_template(PAGE, title=TITLE, description=DESCRIPTION, url=URL, min_spacing=dh.MIN_SPACING,
                           round_sizes=list(dh.ROUND_SIZES), round_points=dh.ROUND_POINTS,
                           arrow_points=dh.ARROW_POINTS, test=test, **extra)


@bp.route(PATH)
@limiter.limit(INTERACTIVE_LIMITS)
def doghorse_page():
    """The game. Its script asks for the player's day's puzzle once loaded."""
    log_page_visit(PAGE)
    return _render_game(schema_data=make_schema_data(TITLE, DESCRIPTION, URL), indexed=INDEXED)


@bp.route(PATH + '/puzzle')
@limiter.limit(INTERACTIVE_LIMITS)
def doghorse_puzzle():
    """The words of the player's day's puzzle, round by round, the key word
    first, and its line (what a score request names it by). Nothing else:
    the scores and answer maps come one round at a time. The page's play,
    played_before and admin fields (?play=, ?played_before=, ?admin=) go to
    the log."""
    day = _player_day(request.args.get('day'))
    p, error = _served(day)
    if error:
        return error
    # A puzzle these rules can't score isn't served: the page says it couldn't
    # load, rather than failing at the first Lock in.
    if not _version_ok(p['puzzle']):
        return jsonify(error='unavailable'), 503
    _log('load', 'daily', p['line'], _page_fields(request.args), play_day=day, replay=p['replay'])
    return jsonify(day=day.isoformat(), number=number_of(day, first_day()), line=p['line'],
                   rounds=p['rounds'], replay=p['replay'])


@bp.route(PATH + '/score', methods=['POST'])
@limiter.limit(INTERACTIVE_LIMITS)
def doghorse_score():
    """Score one round: {day, round, line, points} -> {score, marks, v}, the
    round's answer map laid over the player's own, and its closest and
    farthest pairs. `line` must be the day's puzzle as the page shows it; a
    409 says it changed (James queued that day's own puzzle after the page
    loaded a replay), so the page starts over. The round goes to the log,
    with the page's seconds, moves, play, played_before and admin fields."""
    data = json_object()
    day = _player_day(data.get('day'))
    rnd, points = _round_from(data)
    p, error = _served(day)
    if error:
        return error
    if data.get('line') != p['line']:
        return jsonify(error='changed'), 409
    if not _version_ok(p['puzzle']):
        return jsonify(error='unavailable'), 503
    reply = _scored(p['puzzle'], rnd, points)
    _log_round('daily', p['line'], rnd, points, reply, data, play_day=day, replay=p['replay'])
    return jsonify(reply)


@bp.route(PATH + '/log', methods=['POST'])
@limiter.limit(INTERACTIVE_LIMITS)
def doghorse_log():
    """A moment only the page sees, for the log: {kind, day, line, replay,
    play, played_before, admin}, kind 'move' (the day's game's first move) or
    'share' (the Share button). 204, or a 400 for a body that isn't one."""
    data = json_object()
    kind, line = data.get('kind'), data.get('line')
    parsed = dh.parse_line(line) if isinstance(line, str) and len(line) <= LINE_MAX else None
    # The line as the table keeps puzzles: no day, words a-z only, one form.
    if (kind not in ('move', 'share') or parsed is None or parsed[0] is not None
            or not all(dh.WORD_RE.fullmatch(w) for w in [parsed[1], *(w for g in parsed[2] for w in g)])):
        raise ValidationError("kind must be 'move' or 'share', with the puzzle's line")
    line = dh.line_of(parsed[1], parsed[2])
    day = _player_day(data.get('day'))
    _log(kind, 'daily', line, _page_fields(data), play_day=day, replay=data.get('replay') is True)
    return '', 204


def _version_ok(puzzle):
    """Is this stored puzzle of a scoring version this code scores
    (functions/doghorse.SCORED_VERSIONS)? One of another version is never
    scored by these rules: that would change its scores silently."""
    if dh.puzzle_version(puzzle) in dh.SCORED_VERSIONS:
        return True
    alerts.alert_throttled('doghorse_unknown_version', msg=f'puzzle v{dh.puzzle_version(puzzle)}, '
                           f'scoring v{dh.SCORING_VERSION}')
    return False


def _round_from(data):
    """(round, points) from a score request, checked. Raises ValidationError."""
    rnd = data.get('round')
    rounds = len(dh.ROUND_SIZES)
    if not isinstance(rnd, int) or isinstance(rnd, bool) or not 1 <= rnd <= rounds:
        raise ValidationError(f'round must be 1 to {rounds}')
    try:
        return rnd, dh.board_points(data.get('points'), dh.ROUND_SIZES[rnd - 1])
    except ValueError as e:
        raise ValidationError(str(e))


def _scored(puzzle, rnd, points):
    """A round's reply: {score, marks, lost, lean, worst, v}, its answer map laid over the
    player's with the key word exactly on theirs, sized so the lines the page
    draws arrows on (dh.arrow_lines) shrink or grow the way they point, and
    the board's closest and farthest pairs. Each round is a board of its
    own, so each shows its answer once it's locked in."""
    rp = puzzle['rounds'][rnd - 1]
    reply = dh.score(points, rp['nb'], rp['w2v'], len(rp['words']), rp['ref'])
    reply['v'] = dh.puzzle_version(puzzle)
    reply['reference'] = dh.align(rp['ref'], points, anchor=0,
                                  marks=dh.arrow_lines(reply['lost'], reply['lean']))
    reply['closest'], reply['farthest'] = dh.extremes(rp['ref'])
    return reply


##### admin #####

# Lines one Check takes: a five-round line takes about 0.4 s here (2026-12-06),
# a dyno slower, and Heroku gives a request 30.
MAX_LINES = 25
# Fewer queued days than this from the latest live day on, and the page says so.
LOW_QUEUE_DAYS = 14
FORMAT_HELP = 'key word | two words | two words | three words | three words | four words'


def _word_data():
    """(Chainle data, Semantle data) for the checker; either may be None if
    its file won't load (the checker then says so)."""
    from routes import chainle, semantle
    return chainle.get_data(), semantle.get_data()


def queued_rows(first):
    """Every queued puzzle from `first` on, oldest first: (day, line)."""
    return [(row[0], row[1])
            for row in _fetch("SELECT play_day, words FROM doghorse_puzzles WHERE play_day >= %s "
                              "ORDER BY play_day", (first,))]


def _recent_words(rows, today):
    return {w for day, line in rows if day >= today - timedelta(days=dh.REPEAT_DAYS)
            for w in line.replace('|', ' ').split()}


def check_lines(text, rows):
    """Check each pasted line: (results, error). A result is the checker's
    verdict plus its pinned day (or None), a refusal of that day, if any,
    and `entry`, the line as the Add form sends it back."""
    lines = [line for line in (text or '').splitlines() if line.strip()]
    if not lines:
        return [], f'Paste one puzzle per line: {FORMAT_HELP}.'
    if len(lines) > MAX_LINES:
        return [], f'Up to {MAX_LINES} lines at a time, please (that was {len(lines)}).'
    cd, sd = _word_data()
    if cd is None:
        return [], "The word data didn't load, so nothing can be checked."
    earliest, _latest = live_days()
    taken = {day for day, _line in rows}
    recent = _recent_words(rows, earliest)
    results = []
    for line in lines:
        parsed = dh.parse_line(line)
        if parsed is None:
            results.append({'ok': False, 'errors': [f'not a puzzle line: {FORMAT_HELP}'], 'warnings': [],
                            'line': line.strip(), 'entry': line.strip(), 'day': None, 'day_error': None,
                            'summary': None, 'puzzle': None})
            continue
        day_text, key, groups = parsed
        verdict = dh.check(key, groups, cd, sd, recent)
        verdict['day'] = day_text
        verdict['day_error'] = None
        verdict['entry'] = f"{day_text} {verdict['line']}" if day_text else verdict['line']
        if day_text is not None:
            day = parse_iso_day(day_text)
            if day is None:
                verdict['day_error'] = f'{day_text} is not a real date'
            elif day < earliest:
                verdict['day_error'] = f'{day_text} has passed everywhere'
            elif day in taken:
                verdict['day_error'] = f'{day_text} already has a puzzle'
        results.append(verdict)
    # Two passing lines pinned to one free day: both are flagged, to fix or untick.
    pins = [v['day'] for v in results if v['ok'] and v['day'] and not v['day_error']]
    for v in results:
        if v['ok'] and v['day'] and not v['day_error'] and pins.count(v['day']) > 1:
            v['day_error'] = f"{v['day']} is pinned on more than one line"
    return results, None


def place(results, rows):
    """The day each passing result goes to: its pinned day, or else the
    first free day after every live day. Returns [(day, verdict)]."""
    _earliest, latest = live_days()
    taken = {day for day, _line in rows}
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
    """Queue these puzzles, all or none. Raises (a taken day or a puzzle
    queued already): the admin page says what happened."""
    now = pst_now_str()
    with db_cursor() as (conn, cursor):
        cursor.execute("START TRANSACTION")
        try:
            for day, v in placed:
                cursor.execute(
                    "INSERT INTO doghorse_puzzles (play_day, words, puzzle, created_at) VALUES (%s, %s, %s, %s)",
                    (day, v['line'], json.dumps(v['puzzle'], separators=(',', ':')), now))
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


def swap_puzzles(first, second, second_live=False):
    """Swap two days' puzzles (or move one to an empty day), both writes or
    neither. Returns (first had a puzzle, second had a puzzle). A live
    `second` was checked empty before; if a puzzle reached it since, the
    write itself finds it and nothing changes (raises): a live day's
    puzzle never moves."""
    parking = date(1000, 1, 1)
    with db_cursor() as (conn, cursor):
        cursor.execute("START TRANSACTION")
        try:
            cursor.execute("UPDATE doghorse_puzzles SET play_day = %s WHERE play_day = %s", (parking, first))
            had_first = cursor.rowcount > 0
            cursor.execute("UPDATE doghorse_puzzles SET play_day = %s WHERE play_day = %s", (first, second))
            had_second = cursor.rowcount > 0
            if had_second and second_live:
                raise ValueError(f'{second.isoformat()} is live and has a puzzle now')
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
    ahead = [day for day, _line in rows if day > latest]
    first = first_day()
    return render_template('doghorse_admin.html', rows=rows, load_error=load_error, results=results,
                           text=text, check_error=check_error, earliest=earliest, latest=latest,
                           number_of=lambda day: number_of(day, first), ahead=len(ahead),
                           low=len(ahead) < LOW_QUEUE_DAYS, low_days=LOW_QUEUE_DAYS, max_lines=MAX_LINES,
                           indexed=INDEXED)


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
        return _back(error='Tick at least one puzzle to add.')
    earliest, _latest = live_days()
    try:
        rows = queued_rows(earliest - timedelta(days=dh.REPEAT_DAYS))
    except Exception as e:
        return _back(error=f"The queue couldn't be read: {type(e).__name__}: {e}")
    results, error = check_lines('\n'.join(picked), rows)
    if error:
        return _back(error=error)
    good = [v for v in results if v['ok'] and not v['day_error']]
    bad = [v['line'] for v in results if v not in good]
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
        had_first, had_second = swap_puzzles(first, second, second_live=second <= live_days()[1])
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
# Typed lines already checked for test play, so a round doesn't check again.
_try_checked = OrderedDict()
TRY_CHECKED_KEEP = 16


def _checked_line(text):
    """(line, puzzle, error) for a typed puzzle line: the checker's puzzle,
    or why it fails."""
    parsed = dh.parse_line(text)
    if parsed is None:
        return None, None, f'A puzzle line is: {FORMAT_HELP}.'
    _day, key, groups = parsed
    line = dh.line_of(key, groups)
    if line in _try_checked:
        return line, _try_checked[line], None
    cd, sd = _word_data()
    if cd is None:
        return line, None, "The word data didn't load."
    verdict = dh.check(key, groups, cd, sd)
    if not verdict['ok']:
        return line, None, 'That puzzle fails the check: ' + '; '.join(verdict['errors'])
    _try_checked[line] = verdict['puzzle']
    while len(_try_checked) > TRY_CHECKED_KEEP:
        _try_checked.popitem(last=False)
    return line, verdict['puzzle'], None


def _day_puzzle(value):
    """(day, row, error) for one queued day's own puzzle: any day, past,
    live or still to come. Raises when the table can't be read."""
    day = parse_iso_day(value) if isinstance(value, str) and ISO_DATE.fullmatch(value) else None
    if day is None:
        return None, None, 'Not a date.'
    row = _row_for(day)
    if row is None:
        return day, None, f'{day.isoformat()} has no puzzle.'
    return day, row, None


@bp.route(TRY)
@auth.login_required
def doghorse_try():
    """Test play: any queued day (?day=, past, live or still to come) or any
    puzzle line that passes the check (?line=), as often as James likes.
    Nothing is saved, and his own game on /doghorse is never touched. With
    neither, the current or next queued puzzle; with nothing queued, the
    page says so (it's linked from /jj_admin, so it always opens)."""
    text = request.args.get('line')
    if text:
        line, puzzle, error = _checked_line(text)
        if error:
            return _back(error=error)
        return _test_page({'send': {'line': line}, 'line': line,
                           'rounds': [rp['words'] for rp in puzzle['rounds']],
                           'label': f"key word {puzzle['key'].upper()}"})
    value = request.args.get('day')
    try:
        if not value:
            ahead = queued_rows(live_days()[0])
            if not ahead:
                return _test_page({'send': None, 'line': None, 'rounds': None, 'label': 'nothing to play',
                                   'empty': 'Nothing is queued to play yet. Add puzzles on the admin page, '
                                            'or test a puzzle line of your own there.'})
            value = ahead[0][0].isoformat()
        day, row, error = _day_puzzle(value)
    except Exception as e:
        return _back(error=f"The queue couldn't be read: {type(e).__name__}: {e}")
    if error:
        return _back(error=error)
    # As the daily page: a puzzle these rules can't score never opens.
    if not _version_ok(row['puzzle']):
        return _back(error=f"{day.isoformat()}'s puzzle is scoring version {dh.puzzle_version(row['puzzle'])}, "
                           "which this code can't score.")
    number = number_of(day, first_day())
    return _test_page({'send': {'day': day.isoformat(), 'line': row['line']}, 'line': row['line'],
                       'rounds': row['rounds'],
                       'label': day.isoformat() + (f' (#{number})' if number else '')})


def _test_page(test):
    return _render_game(test=test, indexed=False, schema_data=None)


@bp.route(TRY + '/score', methods=['POST'])
@auth.login_required
def doghorse_try_score():
    """Score a test-play round: {line, or day and the line it shows, round,
    points}, the same reply as /doghorse/score. Nothing is saved to the queue
    or to James's own game; the round goes to the log as mode 'test', so his
    tries are kept apart from players'."""
    data = json_object()
    rnd, points = _round_from(data)
    day = None
    if data.get('line') is not None and data.get('day') is None:
        if not isinstance(data['line'], str):
            raise ValidationError('line must be a puzzle line')
        line, puzzle, error = _checked_line(data['line'])
    else:
        try:
            day, row, error = _day_puzzle(data.get('day'))
        except Exception as e:
            alerts.alert_throttled('doghorse_puzzle_read_failed', exc=type(e).__name__, msg=e)
            return jsonify(error='unavailable'), 503
        puzzle, line = (row['puzzle'], row['line']) if row else (None, None)
        # A day whose puzzle was swapped or replaced since the page opened is
        # never scored in place of the one on the board, so the page sends the
        # line it shows (its test config's `send`).
        if row and data.get('line') is None:
            raise ValidationError("line must be the puzzle line the board shows")
        if row and data['line'] != row['line']:
            return jsonify(error='changed'), 409
    if error:
        return jsonify(error=error), 400
    if not _version_ok(puzzle):
        return jsonify(error='unavailable'), 503
    reply = _scored(puzzle, rnd, points)
    _log_round('test', line, rnd, points, reply, data, play_day=day)
    return jsonify(reply)
