"""Pulse's calendar: James's Google calendars, as lines in the list.

GET is the only thing done here. Each calendar is shared with a robot account
as "See event details", so Google refuses any change. On top of that the key is
only asked for permission to read events, and an answer that doesn't say
"reader" changes nothing.

An event is an ordinary line with `cal` set to the calendar's short name: it's
checked off, moved, typed under and saved like the others. Its words are
Google's. `cal_day` is the day Google gave, or None once Google no longer has
it. A line's id is made from the event's iCalUID, and for a repeating one the
time it was first due, which are the same on every calendar it's on, so it's
never added twice. A repeating event, and one that lasts several days, has a
`series`: a missed day folds into the next, like a repeat.

The lines of an event's note (functions/pulse_event_note.py) are lines under
it, with `slot` NOTE. Each has an id made from its words, so changing one line
in Google leaves the check marks of the others alone, and a `series` that is
the same every time the event comes around, for hiding and folding.

A read is started by a page asking for news (poke()) and by the morning email.
It runs beside the site, never inside a request.

Settings: GCAL_KEY_JSON is the robot account's key file, and GCAL_CALENDARS a
list like [{"name": "Home", "id": "..."},
           {"name": "Holidays", "id": "...", "holidays": true}].
Without both, Pulse has no calendar. Never log a title or an id.
"""

import hashlib
import json
import threading
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from urllib.parse import quote

import config
from functions import pulse_days, pulse_event_note, pulse_ops
from functions.pulse_ops import NOTE
from functions.pulse_store import alert
from helpers import PACIFIC
from monitoring import alerts

SCOPE = 'https://www.googleapis.com/auth/calendar.events.readonly'
EVENTS = 'https://www.googleapis.com/calendar/v3/calendars/{}/events'
TIMEOUT = (3, 8)        # seconds: to connect, then to answer
FIELDS = ('accessRole,nextPageToken,items(id,iCalUID,status,summary,description,visibility,eventType,recurringEventId,'
          'originalStartTime,start,end,attendees(self,responseStatus))')
EVERY = 300             # seconds between two reads
STALE = 3600            # seconds of failed reads before the page says so
DAYS_AHEAD = 14         # with today, like the repeats
DAYS_BACK = 60          # how far back an open line is still checked
NAME_MAX = 20           # the column a calendar's name goes in


class Refused(Exception):
    """Google answered with something other than the events."""


class Setup(Exception):
    """The settings don't make sense. str() says which, never what's in them."""


##### asking Google #####

def session(key):
    """A signed-in session for the robot account. `key` is its key file, read
    as JSON. google-auth is imported here: it costs about 4.5 MB of memory."""
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account
    return AuthorizedSession(
        service_account.Credentials.from_service_account_info(key, scopes=[SCOPE]))


def _why(response):
    """Google's reason for a refusal: "404 notFound: Not Found"."""
    try:
        error = response.json()['error']
        return f"{response.status_code} {error['errors'][0]['reason']}: {error['message']}"
    except (ValueError, KeyError, IndexError, TypeError):
        return str(response.status_code)


def events(client, calendar_id, start, end):
    """(access role, events) of one calendar between two aware datetimes. Every
    page or nothing: half a list would look as if events had been deleted."""
    # The id goes in the address, and the holiday calendar's has a # in it.
    url = EVENTS.format(quote(calendar_id, safe=''))
    params = {'singleEvents': 'true', 'orderBy': 'startTime', 'maxResults': 2500,
              'timeMin': start.isoformat(), 'timeMax': end.isoformat(), 'fields': FIELDS}
    found = []
    while True:
        response = client.get(url, params=params, timeout=TIMEOUT)
        if response.status_code != 200:
            raise Refused(_why(response))
        page = response.json()
        found += page.get('items', [])
        if not page.get('nextPageToken'):
            return page.get('accessRole', ''), found
        params = {**params, 'pageToken': page['nextPageToken']}


##### what an event says #####

def _pacific(at):
    return datetime.fromisoformat(at['dateTime']).astimezone(PACIFIC)


def days_of(event):
    """(first, last) day an event is on. An all-day event's end date is the day
    after it. A timed one goes by Pulse's days, which start at 0300: at 0030 on
    Thursday it's still Wednesday."""
    start, end = event['start'], event['end']
    if 'date' in start:
        first = date.fromisoformat(start['date'])
        last = date.fromisoformat(end['date']) - timedelta(days=1)
    else:
        night = timedelta(hours=pulse_days.NEW_DAY_HOUR)
        first = (_pacific(start) - night).date()
        last = (_pacific(end) - night - timedelta(microseconds=1)).date()
    return first, max(first, last)


def shown(event):
    """Not cancelled, not one James declined, and not a "working from" mark."""
    return (event.get('status') != 'cancelled' and event.get('eventType') != 'workingLocation'
            and not any(a.get('self') and a.get('responseStatus') == 'declined' for a in event.get('attendees', ())))


def _title(event):
    title = ' '.join(str(event.get('summary') or '').split())
    # A view-only sharer isn't told what a Private event is about.
    return title or ('(private)' if event.get('visibility') in ('private', 'confidential') else '(no title)')


def words(event, n, one_day):
    """(what the line says, its time or '') on the n-th day of an event."""
    if n or 'date' in event['start']:
        return _title(event)[:pulse_ops.LINE_MAX], ''
    begins, ends = _pacific(event['start']), _pacific(event['end'])
    at = f'{begins:%H%M}'
    until = f'-{ends:%H%M}' if one_day and ends > begins else ''
    return f'{at}{until} - {_title(event)}'[:pulse_ops.LINE_MAX], at


def line_id(*parts):
    return 'g' + hashlib.sha256('\n'.join(parts).encode()).hexdigest()[:23]


def _due(event):
    """Which time of a repeating event this is: when it was first due, which
    stays when that one is moved. In UTC, as two calendars can say it with
    different offsets."""
    first = event.get('originalStartTime') or event['start']
    if 'date' in first:
        return first['date']
    return datetime.fromisoformat(first['dateTime']).astimezone(timezone.utc).isoformat()


def _note(event, id, series, hidden):
    """The lines of an event's note, for its line `id`: [{'id', 'parent',
    'series', 'text'}], without what James hid and what's under that."""
    found, times, above = [], Counter(), []         # above: [(level, id or None when hidden)]
    for level, text in event.get('note', ()):
        text = text[:pulse_ops.LINE_MAX]
        times[text] += 1                            # the same words twice are two lines
        said = (NOTE, text, str(times[text]))
        while above and above[-1][0] >= level:
            above.pop()
        parent = above[-1][1] if above else id
        line = {'id': line_id(id, *said), 'parent': parent, 'series': line_id(series or id, *said), 'text': text}
        shows = parent is not None and line['series'] not in hidden
        above.append((level, line['id'] if shows else None))
        if shows:
            found.append(line)
    return found


def _days_in(event, start, end):
    """(which day of the event, the day) for each of its days from `start` up
    to `end`."""
    first, last = days_of(event)
    day = max(first, start)
    while day <= last and day < end:
        yield (day - first).days, day
        day += timedelta(1)


def lines_of(answers, hidden, start, end):
    """{line id: what Google says it is} for the days from `start` up to `end`,
    with the lines of its note in `note`.
    answers: [(calendar's name, its id, its events)]. hidden: what James hid."""
    found = {}
    for order, (name, calendar_id, some) in enumerate(answers):
        for event in filter(shown, some):
            first, last = days_of(event)
            repeats = event.get('recurringEventId')
            # iCalUID is what an event's copies share. The calendar's id, or the
            # event's own, can give each copy a line of its own.
            whose = event.get('iCalUID') or line_id(calendar_id, repeats or event['id'])
            one = line_id(whose, _due(event)) if repeats else line_id(whose)
            series = line_id(whose) if repeats else one if last > first else None
            if (series or one) in hidden:
                continue
            for n, day in _days_in(event, start, end):
                id = line_id(one, str(n)) if n else one
                if id not in found:         # not already in from another calendar
                    text, at = words(event, n, first == last)
                    found[id] = {'text': text, 'time': at, 'day': day, 'series': series, 'cal': name, 'order': order,
                                 'note': _note(event, id, series, hidden)}
    return found


def holidays_of(answers, start, end):
    """{day: the holidays on it}, for the label beside the date."""
    found = defaultdict(list)
    for event in (event for some in answers for event in filter(shown, some)):
        for _n, day in _days_in(event, start, end):
            if _title(event) not in found[day.isoformat()]:
                found[day.isoformat()].append(_title(event))
    return {day: ' / '.join(names) for day, names in sorted(found.items())}


##### putting it in the list #####

def merge(book, lines, answered, start, end, floor):
    """Put one read into the list (a pulse_ops.Book).

    lines: {id: as lines_of() has it}. answered: the names of the calendars that
    were read, and only their lines can be taken away, those of the days from
    `start` up to `end`. New lines start at day `floor`."""
    known = {*lines, *(line['id'] for new in lines.values() for line in new['note'])}
    book.load(known)
    for id, new in sorted(lines.items(), key=lambda item: (item[1]['day'], item[1]['time'], item[1]['order'])):
        row = book.rows.get(id)
        if row is None:
            if new['day'] >= floor:
                row = book.new(id, new['text'], own=0, cal=new['cal'], cal_day=new['day'], series=new['series'],
                               series_day=new['day'] if new['series'] else None)
                _place(book, row, new['day'], new['time'])
        elif row['cal']:        # without: it's James's own line now
            _follow(book, row, new)
    going = {r['id']: r for r in book.rows.values()
             if r['state'] in pulse_ops.LIVE and r['cal'] in answered and r['id'] not in known
             and (r['cal_day'] is None or start <= r['cal_day'] < end)}
    for id, new in lines.items():
        if id in book.rows and book.rows[id]['cal']:
            _follow_note(book, book.rows[id], new, going)
    for row in going.values():
        _gone(book, row, going)


def _follow(book, row, new):
    """A line that's there already, and what Google says about it now."""
    day, series = new['day'], new['series']
    said = {'cal': new['cal'], 'series': series, 'series_day': day if series else None}
    if row['cal_day'] != day:       # moved, or gone and back again: open, on that day
        _bring_back(book, row)
        book.set(row, words=row['text'] != new['text'], text=new['text'], own=0, state='open', done_at=None,
                 cal_day=day, **said)
        _place(book, row, day, new['time'])
        return
    changed = {name: value for name, value in said.items() if row[name] != value}
    if changed:
        book.set(row, **changed)
    if row['text'] != new['text']:
        # A new time puts it in its new place, unless James moved it elsewhere.
        again = (pulse_days.time_of(row['text']) != new['time'] and row['state'] == 'open'
                 and row['place'] == 'day' and row['day'] == day and not row['parent'])
        book.set(row, words=True, text=new['text'])
        if again:
            _place(book, row, day, new['time'])


def _follow_note(book, event, new, going):
    """The lines of an event's note, under it, as Google has them now. going:
    {id: line} of what this read takes away, a line that can't stay is added."""
    placed = defaultdict(list)          # parent -> the note's lines there, in Google's order
    for line in new['note']:
        row, up = book.rows.get(line['id']), book.rows.get(line['parent'])
        if row is not None and up is not None and book.inside(up, row):
            # James put the one it goes under below it. Never in a circle: right under the event, if that isn't below it too.
            up = None if book.inside(event, row) else event
        said = {'cal': new['cal'], 'cal_day': new['day'], 'series': line['series'], 'series_day': new['day'], 'slot': NOTE}
        # Nothing new under a line that's checked off, removed or folded.
        may = up is not None and up['state'] == 'open' and up['id'] not in going
        if row is None:
            if not may:
                continue
            row = book.new(line['id'], line['text'], own=0, **said)
            _under(book, row, up, placed[up['id']])
        elif row['cal']:                # without: it's James's own line now
            if row['cal_day'] is None:              # it was gone from Google, and is back
                if not may:
                    continue
                book.set(row, state='open', done_at=None, own=0, **said)
                _under(book, row, up, placed[up['id']])
            elif any(row[name] != value for name, value in said.items()):
                book.set(row, **said)
            # `own` says that James put it where it is. It only moves then when that place goes away.
            stuck = row['parent'] in going
            if row['state'] in pulse_ops.LIVE and (stuck or not row['own'] and up is not None and row['parent'] != up['id']):
                if may:
                    book.set(row, own=0)
                    _under(book, row, up, placed[up['id']])
                elif stuck:
                    going[row['id']] = row
        if up is not None and row['parent'] == up['id'] and row['state'] in ('open', 'done'):
            placed[row['parent']].append(row)
    for rows in placed.values():        # in another order in Google: they trade places
        rows = [r for r in rows if not r['own']]
        if event['state'] == 'open':
            for row, pos in zip(rows, sorted(r['pos'] for r in rows)):
                if row['pos'] != pos:
                    book.set(row, pos=pos)


def _under(book, row, up, before):
    """Put a note's line under `up`: after the ones `before` it, or on top.
    What James typed there himself comes after all of them."""
    there = [r for r in book.kids(up['id'], None) if r is not row and r['state'] in ('open', 'done')]
    pos = book.room(there, there.index(before[-1]) + 1 if before and before[-1] in there else 0, pulse_days.first_pos(None))
    book.set(row, place='sub', parent=up['id'], day=None, part=None, pos=pos)


def _bring_back(book, row):
    """What was closed under a line by the same change opens with it."""
    if row['state'] not in ('done', 'gone') or row['cal_day'] is None:
        return
    state, rev, todo = row['state'], row['rev'], [row['id']]
    while todo:
        id = todo.pop()
        book.load_below(id)
        for kid in book.kids(id, state):
            if kid['rev'] == rev:
                book.set(kid, state='open', done_at=None)
                todo.append(kid['id'])


def _place(book, row, day, at):
    """An all-day event goes at the top of its day, a timed one in time order."""
    part = pulse_days.part_at(day, at, book.ends) if at else 'a'
    there = sorted((r for r in book.rows.values() if r is not row and r['state'] == 'open' and r['place'] == 'day'
                    and not r['parent'] and r['day'] == day and r['part'] == part), key=lambda r: (r['pos'], r['id']))
    late, time_of = pulse_days.late, pulse_days.time_of
    after = [n for n, r in enumerate(there, 1)
             if (time_of(r['text']) and late(time_of(r['text'])) <= late(at) if at else r['cal'])]
    pos = book.room(there, after[-1] if after else 0, pulse_days.first_pos(day))
    book.set(row, place='day', day=day, part=part, parent=None, pos=pos)


def _stays(book, row, going):
    """Is there anything here that doesn't go: this line, or one under it?"""
    return row['id'] not in going or any(_stays(book, kid, going) for kid in book.kids(row['id']))


def _gone(book, row, going):
    """Deleted or declined in Google, or not in the event's note anymore. What
    James typed under it stays in view, under a line of his own with the same
    words."""
    if any(_stays(book, kid, going) for kid in book.kids(row['id'])):
        if row['cal_day'] is None:      # opened again by hand since: it's his line now
            book.set(row, cal=None, series=None, series_day=None, slot=None, own=1)
            return
        mine = book.new(pulse_ops.new_id(), row['text'], place=row['place'], day=row['day'], part=row['part'],
                        pos=row['pos'], parent=None if row['state'] == 'miss' else row['parent'])
        for kid in book.kids(row['id']):
            book.set(kid, parent=mine['id'])
    book.set(row, state='gone', done_at=None, cal_day=None)


##### reading, now and then #####

def configured():
    return bool(config.GCAL_KEY_JSON and config.GCAL_CALENDARS)


def settings():
    """(the key, [(name, id, is it the holidays)]) from the settings."""
    try:
        key = json.loads(config.GCAL_KEY_JSON)
    except (TypeError, ValueError):
        key = None
    if not isinstance(key, dict):
        raise Setup('GCAL_KEY_JSON')
    try:
        calendars = [(c['name'].strip(), c['id'].strip(), bool(c.get('holidays')))
                     for c in json.loads(config.GCAL_CALENDARS)]
    except (TypeError, ValueError, KeyError, AttributeError):
        calendars = []
    names = {name for name, _id, _holidays in calendars}
    if not (calendars and len(names) == len(calendars)
            and all(0 < len(name) <= NAME_MAX and id for name, id, _holidays in calendars)):
        raise Setup('GCAL_CALENDARS')
    return key, calendars


class _Known:
    """What this process knows about one list's reads."""

    def __init__(self):
        self.lock = threading.Lock()
        self.running, self.tried = False, None
        self.read_at = None             # when every calendar last answered
        self.well_at = time.time()      # the same, or when the process started
        self.problems = {}              # calendar's name -> what's wrong
        self.trouble = ''               # '', 'setup', 'role' or 'failed'
        self.client = None


_lists = defaultdict(_Known)


def forget():
    """Nothing in memory, as after a restart."""
    _lists.clear()


def trouble(store):
    """What the page says next to Saved: '' when all is well or there's no
    calendar, else setup, role (not view only) or old (not read for an hour)."""
    if not configured():
        return ''
    known = _lists[store.lock]
    if known.trouble == 'failed':
        return 'old' if time.time() - known.well_at > STALE else ''
    return known.trouble


def status(store):
    """For Settings."""
    if not configured():
        return {'set_up': False}
    known = _lists[store.lock]
    try:
        _key, calendars = settings()
    except Setup as e:
        return {'set_up': True, 'problem': f'The {e} setting on Heroku can\'t be read.', 'calendars': []}
    return {'set_up': True, 'problem': 'The key in GCAL_KEY_JSON can\'t be used.' if known.trouble == 'setup' else '',
            'read_at': known.read_at and known.read_at.isoformat(timespec='seconds') + 'Z',
            'calendars': [{'name': name, 'problem': known.problems.get(name, '')} for name, _id, _h in calendars]}


def poke(store, now):
    """A page asked for news. Read Google if that's due, without keeping the
    page waiting."""
    if not configured():
        return
    known = _lists[store.lock]
    with known.lock:
        if known.running or known.tried is not None and time.monotonic() - known.tried < EVERY:
            return
        known.running, known.tried = True, time.monotonic()

    def run():
        try:
            refresh(store, now)
        finally:
            known.running = False

    threading.Thread(target=run, name='pulse-calendar', daemon=True).start()


def again(store):
    """Read at the next chance, not in five minutes."""
    _lists[store.lock].tried = None


def refresh(store, now):
    """Read every calendar and put it in the list. Never raises: a failure
    changes nothing, is kept for the page to show, and is alerted."""
    if not configured():
        return
    known = _lists[store.lock]
    try:
        _refresh(store, now, known)
    except Setup as e:
        known.trouble, known.problems = 'setup', {}
        alerts.alert_throttled('pulse_calendar_setup', setting=str(e))
    except Exception as e:
        known.trouble = 'setup' if known.client is None else 'failed'
        alert('pulse_calendar_failed', e)


def _at(day, hour):
    return PACIFIC.localize(datetime(day.year, day.month, day.day, hour))


def _refresh(store, now, known):
    key, calendars = settings()
    if known.client is None:
        known.client = session(key)
    today = pulse_days.today_at(now)
    read_last, oldest = store.calendar_span()
    # New lines from the day of the last good read, so that a few days of
    # failures lose nothing. Lines still open are checked further back.
    floor = max(min(read_last or today, today), today - timedelta(DAYS_BACK))
    start = max(min(floor, oldest or floor), today - timedelta(DAYS_BACK))
    end = today + timedelta(DAYS_AHEAD)

    answers, holidays, problems, wrong_role = [], [], {}, False
    for name, calendar_id, is_holidays in calendars:
        # No database connection is held while Google is being asked.
        try:
            role, found = events(known.client, calendar_id, _at(start, 0), _at(end, pulse_days.NEW_DAY_HOUR))
        except Refused as e:
            problems[name] = f'Google answered {e}'
            continue
        except Exception as e:      # its message can quote the address, which holds the id
            problems[name] = f'Couldn\'t reach Google ({type(e).__name__})'
            continue
        if role != 'reader':
            problems[name], wrong_role = f'Google says "{role}", not view only. Nothing is read from it.', True
        elif is_holidays:
            holidays.append(found)
        else:
            for event in found:         # here, and not while the list is locked
                event['note'] = pulse_event_note.lines_of(event.get('description'))
            answers.append((name, calendar_id, found))

    def put(book):
        merge(book, lines_of(answers, book.hidden, start, end), {name for name, _id, _found in answers},
              start, end, floor)

    all_holidays = len(holidays) == sum(is_holidays for _name, _id, is_holidays in calendars)
    changed = store.calendar(now, put, holidays_of(holidays, start, end) if all_holidays else None,
                             None if problems else today.isoformat())
    if changed:
        print(f'pulse_app: calendar, {changed} lines changed', flush=True)

    known.problems = problems
    known.trouble = 'role' if wrong_role else 'failed' if problems else ''
    if not problems:
        known.well_at, known.read_at = time.time(), datetime.now(timezone.utc).replace(tzinfo=None)
    elif wrong_role or time.time() - known.well_at > STALE:
        alerts.alert_throttled('pulse_calendar_failed', calendars=len(problems), trouble=known.trouble)
