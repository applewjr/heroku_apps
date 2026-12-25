"""What each change does to Pulse's list. No database in here: a Book holds
the lines in memory while functions/pulse_store.py saves one batch.

A device sends what James meant ("put this line after that one"), never a
position number, so a change still makes sense when the list has moved on
since. The kinds:

    add      line, text, to, after
    text     line, text, over, on      his new words for a line
    move     line, to, after
    check    line                      it and what's under it
    uncheck  undoes                    the id of the check it takes back
    remove   line
    restore  undoes                    the id of the remove it takes back
    notes    text, over, on            the whole Notes box

`to` is {place: 'day', day, part}, {place: 'backlog'} or {place: 'sub',
parent}. `after` is the line it goes after there, or None for the top.

static/pulse/list.js does the same on the device, so the page doesn't wait
for the server. Change one and change the other: tests/browser/
test_pulse_page.py compares them.

Always true after every change: an open line's parents are open.
"""

import re
import secrets
from datetime import date, timedelta

from functions.pulse_days import PARTS, first_pos

LINE_MAX = 4000
NOTES_MAX = 60000
STEP = 1024             # the usual room between two lines in the order

# Both devices changed the same words: the newer stay in the line, and the
# others go right under it, starting with this.
OTHER = '(other version) '
NOTES_OTHER = '\n\n(other version)\n'

NOTES_STRETCH = timedelta(minutes=10)

ID = re.compile(r'[0-9a-z]{8,24}')


class Refused(Exception):
    """This one change can't be done: str() says why, in words for James.
    The ones after it still are."""


def new_id():
    return 's' + secrets.token_hex(11)


def _id(value, what):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise Refused(f"it names no {what}")
    return value


def _text(value, limit, what):
    if not isinstance(value, str):
        raise Refused("it has no text")
    if len(value) > limit:
        raise Refused(f"{what} holds {limit:,} characters and this is {len(value):,}")
    # Half an emoji can't be stored as UTF-8. A page can send one when the
    # text was cut in the middle of it.
    return value.encode('utf-8', 'replace').decode('utf-8')


class Book:
    """The list, in memory, while a batch of changes is worked out.

    rows: the open lines, as dicts with the table's columns.
    fetch(id): a line that isn't open, or None.
    change(key): what an earlier change did, by op id or by rev:
        {'rev', 'kind', 'device', 'at', 'became'}, or None.
    """

    def __init__(self, rows, today, notes=('', 0), fetch=lambda id: None, change=lambda key: None):
        self.rows = {row['id']: row for row in rows}
        self.today = today
        self.notes = notes              # (text, rev)
        self._fetch, self._change = fetch, change
        self._mine = {}                 # op id -> what it did, for this batch's own changes
        self._undo = []                 # to take back a change that turns out to be refused halfway
        self._now = {}                  # line id -> whether its words changed, in the change being done
        self.changed = set()            # the lines to write back
        self.notes_changed = False

    # ---- one change

    def apply(self, op, at):
        """Do one change. Returns (target, was, became) for the changes
        table; finish() has to follow. Raises Refused, and then the list is
        as it was."""
        do = self._KINDS.get(op.get('kind'))
        self._undo, self._now, notes = [], {}, self.notes
        try:
            if do is None:
                raise Refused("this version of Pulse doesn't know that change")
            return do(self, op, at)
        except Refused:
            for row, old in reversed(self._undo):
                if old is None:
                    self.rows.pop(row['id'], None)
                else:
                    row.update(old)
            self.notes, self._now = notes, {}
            raise

    def finish(self, op, rev, at, became):
        """The change got its number: everything it touched carries it."""
        for id, words in self._now.items():
            row = self.rows[id]
            row['rev'] = rev
            if words:
                row['text_rev'] = rev
        self.changed |= set(self._now)
        if op['kind'] == 'notes':
            self.notes = (self.notes[0], rev)
            self.notes_changed = True
        self._mine[op['id']] = self._mine[rev] = {
            'rev': rev, 'kind': op['kind'], 'device': op.get('by'), 'at': at, 'became': became or {}}

    def _did(self, key):
        return self._mine.get(key) or self._change(key)

    # ---- the lines

    def get(self, id):
        row = self.rows.get(id)
        if row is None:
            row = self._fetch(id)
            if row is not None:
                self.rows[id] = row
        return row

    def _need(self, op):
        row = self.get(_id(op.get('line'), 'line'))
        if row is None:
            raise Refused("that line isn't on the server")
        return row

    def _set(self, row, words=False, **fields):
        self._undo.append((row, {name: row[name] for name in fields}))
        row.update(fields)
        self._now[row['id']] = words or self._now.get(row['id'], False)

    def _new(self, id, text, to, after):
        row = {'id': id, 'parent': None, 'place': '', 'day': None, 'part': None, 'pos': 0, 'text': text,
               'state': 'open', 'done_at': None, 'text_rev': 0, 'rev': 0, 'own': 1, 'series': None,
               'series_day': None, 'slot': None, 'once': 0, 'cal': None, 'cal_day': None}
        self.rows[id] = row
        self._undo.append((row, None))
        self._now[id] = True
        self._put(row, to, after)
        return row

    def shown_on(self, day):
        """The day a line meant for `day` shows on: today, once it's past."""
        return max(day, self.today)

    def _where(self, to):
        """(place, day, part, parent) from a change's `to`."""
        to = to if isinstance(to, dict) else {}
        place = to.get('place')
        if place == 'backlog':
            return 'backlog', None, None, None
        if place == 'sub':
            return 'sub', None, None, _id(to.get('parent'), 'line to go under')
        if place == 'day' and to.get('part') in PARTS:
            try:
                return 'day', date.fromisoformat(to['day']), to['part'], None
            except (KeyError, TypeError, ValueError):
                pass
        raise Refused("it names no place in the list")

    def _is_in(self, row, place, day, part, parent):
        return (row['place'] == place and row['parent'] == parent and row['part'] == part
                and (place != 'day' or self.shown_on(row['day']) == self.shown_on(day)))

    def _put(self, row, to, after):
        """Move `row` to its place in the list. If the line it should follow
        has left that place, it goes on top."""
        place, day, part, parent = where = self._where(to)
        there = [r for r in self.rows.values() if r['state'] == 'open' and r is not row and self._is_in(r, *where)]
        anchor = self.get(after) if isinstance(after, str) and after != row['id'] else None
        if anchor is not None and not self._is_in(anchor, *where):
            anchor = None
        if anchor is not None and anchor not in there:      # checked off meanwhile: it still marks the spot
            there.append(anchor)
        there.sort(key=lambda r: (r['pos'], r['id']))
        at = there.index(anchor) + 1 if anchor is not None else 0
        before = there[at - 1]['pos'] if at else None
        behind = there[at]['pos'] if at < len(there) else None
        if before is None:
            pos = first_pos(day) if behind is None else behind - STEP
        elif behind is None:
            pos = before + STEP
        elif behind - before > 1:
            pos = (before + behind) // 2
        else:                                               # no number left between them: push the next ones down
            pos = last = before + STEP
            for r in there[at:]:
                if r['pos'] > last:
                    break
                last += STEP
                self._set(r, pos=last)
        if place == 'day' and row['place'] == 'day' and self.shown_on(row['day']) == self.shown_on(day):
            day = row['day']        # only its order changed: it's still the line from Tuesday
        self._set(row, place=place, day=day, part=part, parent=parent, pos=pos)

    def _under(self, row):
        """The open lines under `row`, at any depth."""
        found, layer = [], {row['id']}
        while layer:
            kids = [r for r in self.rows.values() if r['state'] == 'open' and r['parent'] in layer]
            found += kids
            layer = {r['id'] for r in kids}
        return found

    def _open(self, row):
        """Open a line, and whatever it sits in."""
        while row is not None:
            if row['state'] != 'open':
                self._set(row, state='open', done_at=None)
            row = self.get(row['parent']) if row['parent'] else None

    # ---- the kinds of change

    def _add(self, op, at):
        id = _id(op.get('line'), 'line')
        text = _text(op.get('text'), LINE_MAX, 'A line')
        if self.get(id) is not None:
            raise Refused("that line is already there")
        to = op.get('to')
        if isinstance(to, dict) and to.get('place') == 'sub':
            parent = self.get(_id(to.get('parent'), 'line to go under'))
            if parent is None:
                raise Refused("the line it goes under isn't on the server")
            self._open(parent)      # typed under a line that was checked off elsewhere: show both
        self._new(id, text, to, op.get('after'))
        return id, None, None

    def _words(self, op, at):
        row = self._need(op)
        text = _text(op.get('text'), LINE_MAX + len(OTHER), 'A line')
        over = op.get('over') if type(op.get('over')) is int else 0
        did = self._did(op['on']) if isinstance(op.get('on'), str) else None
        if did is not None:
            over = did['rev']
            aside = self.get(did['became']['aside']) if 'aside' in did['became'] else None
            if aside is not None:       # what he typed just before went into a sub line, so this does too
                row, text = aside, OTHER + text
        was = row['text']
        became = {'aside': row['id']} if row['id'] != op['line'] else None
        if text == was:
            return row['id'], None, became
        if row['text_rev'] > over:
            theirs = self._did(row['text_rev'])
            if theirs is None or theirs['at'] <= at:
                kept, lost = text, was
            else:
                kept, lost = was, text
            if lost.strip() and lost not in kept:
                sub = self._new(new_id(), OTHER + lost, {'place': 'sub', 'parent': row['id']}, None)
                if lost is text:
                    became = {'aside': sub['id']}
            text = kept
        if text != was:
            self._set(row, words=True, text=text, own=1)
        self._open(row)
        return row['id'], {'text': was}, became

    def _move(self, op, at):
        row = self._need(op)
        to = op.get('to')
        _place, _day, _part, parent = self._where(to)
        up = self.get(parent) if parent else None
        if parent and (up is None or up['state'] != 'open'):
            raise Refused("the line it goes under is gone")
        while up is not None:
            if up is row:
                raise Refused("a line can't go under itself")
            up = self.get(up['parent']) if up['parent'] else None
        was = {name: row[name] for name in ('place', 'part', 'parent', 'pos')}
        was['day'] = row['day'].isoformat() if row['day'] else None
        self._put(row, to, op.get('after'))
        return row['id'], was, None

    def _check(self, op, at):
        return self._close(op, 'done', at.replace(microsecond=0))

    def _remove(self, op, at):
        return self._close(op, 'gone', None)

    def _close(self, op, state, done_at):
        row = self._need(op)
        closing = [row] + self._under(row) if row['state'] == 'open' else []
        for r in closing:
            self._set(r, state=state, done_at=done_at)
        return row['id'], None, {'closed': [r['id'] for r in closing]}

    def _uncheck(self, op, at):
        return self._reopen(op, 'check', 'done')

    def _restore(self, op, at):
        return self._reopen(op, 'remove', 'gone')

    def _reopen(self, op, kind, state):
        """Exactly the lines that one check or remove closed, and no others."""
        did = self._did(op['undoes']) if isinstance(op.get('undoes'), str) else None
        if did is None or did['kind'] != kind:
            raise Refused("there is nothing to undo")
        for id in did['became'].get('closed', []):
            row = self.get(id)
            if row is not None and row['state'] == state:
                self._open(row)
        return None, None, None

    def _notes(self, op, at):
        text = _text(op.get('text'), NOTES_MAX, 'Notes')
        now, rev = self.notes
        last = self._did(rev)
        over = op.get('over') if type(op.get('over')) is int else 0
        did = self._did(op['on']) if isinstance(op.get('on'), str) else None
        # The other device's words that an earlier change of this typing kept
        # above or below: the box he's typing in doesn't show them yet.
        above = below = ''
        if did is not None:
            over = did['rev']
            above, below = did['became'].get('above', ''), did['became'].get('below', '')
        if rev > over and now not in (text, ''):
            above = below = ''
            if last is None or last['at'] <= at:
                below = '' if now in text else NOTES_OTHER + now
            else:
                above = now + NOTES_OTHER
        # Theirs already has all of it: nothing to add yet.
        self.notes = (now if above == now + NOTES_OTHER and text in now else above + text + below, rev)
        kept = {name: words for name, words in (('above', above), ('below', below)) if words}
        # Typed a moment ago on the same page: the old text is kept once per
        # stretch of typing, not once a second.
        going_on = last is not None and last['device'] == op.get('by') and at - last['at'] < NOTES_STRETCH
        return None, None if going_on else {'notes': now}, kept or None

    _KINDS = {'add': _add, 'text': _words, 'move': _move, 'notes': _notes, 'check': _check,
              'uncheck': _uncheck, 'remove': _remove, 'restore': _restore}
