"""What each change does to Pulse's list. No database in here: a Book holds
the lines in memory while functions/pulse_store.py saves one batch.

A device sends what James meant ("put this line after that one"), never a
position number, so a change still makes sense when the list has moved on
since. The kinds:

    add      line, text, to, after
    text     line, text, over, on      new words for a line
    move     line, to, after
    check    line, seen                it and what's under it. seen: the lines the
                                       screen showed there (_unseen())
    uncheck  undoes                    the id of the check it takes back
    remove   line, seen
    restore  undoes                    the id of the remove it takes back
    notes    text, over, on, tab       a whole Notes box. tab: which one (Book.tabs), none for the first
    tab      tab, name                 names a tab, and adds it when there's none like it yet
    tab_gone tab                       takes one off, with its notes
    tab_back tab                       takes a tab_gone back
    rule     line, set, first, subs, apart     when a repeat is due (_rule())
    cal_hide line                      a calendar line, and every one like it, for good
    cal_show key, every                takes a cal_hide back
    ends     set                       when the parts of a day end (read_ends())

`to` is {place: 'day', day, part}, {place: 'backlog', day}, {place: 'rule'} (the
repeats in Settings) or {place: 'sub', parent}. `after` is the line it goes
after there, or None for the top. Backlog's `day` is when the line started
waiting, which the page counts from. None: James doesn't want that one counted.
Without a `day` a line keeps the one it has there, and a new one starts today.

A repeat is a line like any other, in place 'rule', with the lines under it.
Book.rules has when it's due. The lines it puts in the days are its copies
(functions/pulse_repeats.py makes them): `series` is the repeat's line,
`series_day` the day it's for, `slot` which of that day's, and `own` is 0 until
James changes it. A line's state:

    open
    done   checked off
    gone   James removed it, or its day passed and it's set to be let go
    miss   a copy that wasn't done, folded under the newer one that is its
           parent: today shows one line, with a tag
    off    a copy its repeat doesn't want any more. Back when it does again

static/pulse/list.js does the same on the device, so the page doesn't wait
for the server. Change one and change the other: tests/browser/
test_pulse_page.py compares them.

A line from Google Calendar (functions/pulse_calendar.py) has `cal` set. Its
words are Google's, so typing over them is refused. The lines of an event's
note are under it with `slot` NOTE, which tells them from an event that James
put under a line. `own` only says that he moved one.

Always true after every change: an open line's parents are open, or folded.
"""

import re
import secrets
from datetime import date, timedelta

from functions.pulse_days import ENDS, MONTHLY, PARTS, WEEKLY, first_pos, late, slots_on, without_time

LINE_MAX = 4000
NOTES_MAX = 60000
# TABS_MAX is only for adding one. One that comes back (Undo, or typed in on a
# device that didn't know it was gone) can be one more, and so can a file have.
TAB_MAX, TABS_MAX = 40, 20
STEP = 1024             # the usual room between two lines in the order

# Both devices changed the same words: the newer stay in the line, and the
# others go right under it, starting with this.
OTHER = '(other version) '
NOTES_OTHER = '\n\n(other version)\n'

NOTES_STRETCH = timedelta(minutes=10)

ID = re.compile(r'[0-9a-z]{8,24}')
LIVE = ('open', 'miss')
NOTE = 'note'
SUBS_MAX, SLOTS_MAX = 1000, 12


class Refused(Exception):
    """This one change can't be done: str() says why, in words for James.
    The ones after it still are."""


def new_id():
    return 's' + secrets.token_hex(11)


def _has(text, words):
    """Does `text` say all of `words`? Whole words: "not sure" doesn't say "no"."""
    return re.search(r'(?<!\w)' + re.escape(words.strip()) + r'(?!\w)', text) is not None


def _only_in(text, other):
    """The lines of `text` that `other` doesn't have."""
    have = {NOTES_OTHER.strip(), *other.split('\n')}
    return '\n'.join(line for line in text.split('\n') if line.strip() and line not in have)


def _id(value, what):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise Refused(f"it names no {what}")
    return value


def _tab(value):
    """Which tab a change is about. The first one's id is ''."""
    return '' if value in (None, '') else _id(value, 'tab')


def _text(value, limit, what):
    if not isinstance(value, str):
        raise Refused("it has no text")
    if len(value) > limit:
        raise Refused(f"{what} holds {limit:,} characters and this is {len(value):,}")
    # Half an emoji can't be stored as UTF-8. A page can send one when the
    # text was cut in the middle of it.
    return value.encode('utf-8', 'replace').decode('utf-8')


RULE = ('how', 'slots', 'month_part', 'month_day', 'month_nth', 'month_wd', 'starts', 'ends', 'if_missed')
NEW_RULE = {'how': 'week', 'slots': [], 'month_part': None, 'month_day': None, 'month_nth': None, 'month_wd': None,
            'starts': None, 'ends': None, 'if_missed': 'carry'}


def read_rule(fields):
    """When a repeat is due, checked, from {name: value} as JSON has them.
    Raises Refused when it doesn't make sense."""
    def whole(value, most, least=0):
        return type(value) is int and least <= value <= most

    def which(value):
        return whole(value, 4, -1) and value != 0

    def a_slot(slot):
        return (isinstance(slot, list) and len(slot) == 3 and slot[0] in ('m', 'd', 'e')
                and isinstance(slot[1], str) and re.fullmatch(r'(([01]\d|2[0-3])[0-5]\d)?', slot[1])
                and isinstance(slot[2], list) and all(whole(day, 6) for day in slot[2]))

    rule = {name: fields.get(name, blank) for name, blank in NEW_RULE.items()}
    try:
        for name in ('starts', 'ends'):
            rule[name] = date.fromisoformat(rule[name]) if rule[name] else None
        good = (rule['how'] in WEEKLY + MONTHLY and rule['if_missed'] in ('carry', 'drop')
                and isinstance(rule['slots'], list) and len(rule['slots']) <= SLOTS_MAX and all(map(a_slot, rule['slots']))
                and rule['month_part'] in (None, 'm', 'd', 'e') and (rule['how'] in WEEKLY or rule['month_part'])
                and (rule['how'] != 'week2' or rule['starts'] is not None)
                and (whole(rule['month_day'], 31, 1) or rule['month_day'] is None and rule['how'] != 'day')
                and (which(rule['month_nth']) and whole(rule['month_wd'], 6)
                     or rule['how'] != 'nth' and (rule['month_nth'] is None or which(rule['month_nth']))
                     and (rule['month_wd'] is None or whole(rule['month_wd'], 6))))
    except (TypeError, ValueError):
        good = False
    if not good:
        raise Refused("that isn't a way to repeat")
    rule['slots'] = [[part, time, sorted(set(days))] for part, time, days in rule['slots']]
    return rule


def read_ends(ends):
    """When the parts of a day end, checked: {'week_m': '0600', ...}, with
    pulse_days.ENDS for what isn't set."""
    ends = {**ENDS, **ends} if isinstance(ends, dict) else {}
    if not (set(ends) == set(ENDS) and all(isinstance(at, str) and re.fullmatch('([01][0-9]|2[0-3])[0-5][0-9]', at)
                                           for at in ends.values())
            and all('0300' < late(ends[which + '_m']) < late(ends[which + '_d']) for which in ('week', 'weekend'))):
        raise Refused("the parts of a day can't end then")
    return ends


def plain_rule(rule):
    """The same as JSON can have it."""
    return {name: rule[name].isoformat() if isinstance(rule[name], date) else rule[name] for name in RULE}


class Book:
    """The list, in memory, while a batch of changes is worked out.

    rows: the open and folded lines, as dicts with the table's columns.
    fetch(id): any other line, or None.
    change(key): what an earlier change did, by op id or by rev:
        {'rev', 'kind', 'device', 'at', 'became'}, or None.
    rules: {a repeat's line: when it's due}
    copies(): the lines from repeats that aren't open, today's and later.
    off(id): the ones right under a line that its repeat took away.
    many(ids), below(id): those lines, and all the ones right under one, in any state.
    hidden: {what James hid from the calendar: {'title', 'lines'}}
    ends: when the parts of a day end, as read_ends() has them.
    tabs: [{'id', 'name', and 'gone' once James took it off}], in order. The
        first tab, with Backlog, is only in it (as '') when he named it.
    pad(tab): the (text, rev) of the notes on another tab than the first.
    """

    def __init__(self, rows, today, notes=('', 0), fetch=lambda id: None, change=lambda key: None, rules=None,
                 copies=lambda: (), off=lambda id: (), many=lambda ids: (), below=lambda id: (), hidden=None,
                 ends=ENDS, tabs=(), pad=lambda tab: ('', 0)):
        self.rows, self._kids = {}, {}
        for row in rows:
            self._take(row)
        self.today = today
        self.pads = {'': notes}         # tab -> (text, rev), those read so far
        self._pad = pad
        self.tabs, self.tabs_rev = [dict(tab) for tab in tabs], None
        self.rules = rules or {}
        self._fetch, self._change, self._copies, self._off = fetch, change, copies, off
        self._many, self._below = many, below
        self.hidden = dict(hidden or {})
        self.hidden_rev = None          # the change that last altered it, in this batch
        self.ends, self.ends_rev = ends, None
        self._mine = {}                 # op id -> what it did, for this batch's own changes
        self._undo = []                 # to take back a change that turns out to be refused halfway
        self._tabs_new = False          # did the change being done alter `tabs`?
        self._now = {}                  # line id -> whether its words changed, in the change being done
        self.changed = set()            # the lines to write back
        self.rules_changed = set()
        self.pads_changed = set()
        self.dirty = set()              # repeats whose copies may have to change
        self.moved = set()              # lines of repeats that got another place in the order

    # ---- one change

    def apply(self, op, at):
        """Do one change. Returns (target, was, became) for the changes
        table; finish() has to follow. Raises Refused, and then the list is
        as it was."""
        do = self._KINDS.get(op.get('kind'))
        self._undo, self._now, self._tabs_new = [], {}, False
        try:
            if do is None:
                raise Refused("this version of Pulse doesn't know that change")
            return do(self, op, at)
        except Refused:
            for back in reversed(self._undo):
                back()
            self._now, self._tabs_new = {}, False
            raise

    def finish(self, op, rev, at, became):
        """The change got its number: everything it touched carries it."""
        self.stamp(rev)
        if op['kind'] == 'rule':
            self.rules[op['line']]['rev'] = rev
            self.rules_changed.add(op['line'])
        if op['kind'] == 'notes':
            tab = _tab(op.get('tab'))
            self.pads[tab] = (self.pads[tab][0], rev)
            self.pads_changed.add(tab)
        if self._tabs_new:
            self._tabs_new, self.tabs_rev = False, rev
        if op['kind'] in ('cal_hide', 'cal_show'):
            self.hidden_rev = rev
        if op['kind'] == 'ends':
            self.ends_rev = rev
        self._mine[op['id']] = self._mine[rev] = {
            'rev': rev, 'kind': op['kind'], 'device': op.get('by'), 'at': at, 'became': became or {}}

    def touched(self):
        """Is there anything for stamp() to number?"""
        return bool(self._now)

    def stamp(self, rev):
        for id, words in self._now.items():
            row = self.rows[id]
            row['rev'] = rev
            if words:
                row['text_rev'] = rev
        self.changed |= set(self._now)
        self._undo, self._now = [], {}

    def _did(self, key):
        return self._mine.get(key) or self._change(key)

    # ---- the lines

    def get(self, id):
        row = self.rows.get(id)
        if row is None:
            row = self._fetch(id)
            if row is not None:
                self._take(row)
        return row

    def _take(self, row):
        self.rows[row['id']] = row
        self._kids.setdefault(row['parent'], set()).add(row['id'])

    def load_copies(self):
        self._load(self._copies())

    def load(self, ids):
        self._load(self._many(sorted(id for id in ids if id not in self.rows)))

    def load_below(self, id):
        self._load(self._below(id))

    def _load(self, rows):
        for row in rows:
            if row['id'] not in self.rows:
                self._take(row)

    def kids(self, id, state='open'):
        """The lines right under a line, in order. state None: in any state."""
        rows = (self.rows[kid] for kid in self._kids.get(id, ()))
        return sorted((r for r in rows if state in (None, r['state'])), key=lambda r: (r['pos'], r['id']))

    def typed(self, row):
        """Did James write any of it: the line, or one under it?"""
        return bool(row['own']) and row['slot'] != NOTE or any(self.typed(kid) for kid in self.kids(row['id']))

    def template(self, row):
        """The repeat in Settings that this line is, or is under. None for any other line."""
        while row is not None and row['place'] == 'sub':
            row = self.get(row['parent'])
        return row if row is not None and row['place'] == 'rule' else None

    def _need(self, op):
        row = self.get(_id(op.get('line'), 'line'))
        if row is None:
            raise Refused("that line isn't on the server")
        return row

    def set(self, row, words=False, **fields):
        old = {name: row[name] for name in fields}
        self._undo.append(lambda: self._write(row, old))
        self._dirty(row)
        self._write(row, fields)
        self._dirty(row)
        self._now[row['id']] = words or self._now.get(row['id'], False)

    def _write(self, row, fields):
        if 'parent' in fields:
            self._kids.get(row['parent'], set()).discard(row['id'])
            self._kids.setdefault(fields['parent'], set()).add(row['id'])
        row.update(fields)

    def _dirty(self, row):
        repeat = self.template(row)
        if repeat is not None:
            self.dirty.add(repeat['id'])

    def new(self, id, text, **fields):
        row = {'id': id, 'parent': None, 'place': '', 'day': None, 'part': None, 'pos': 0, 'text': text,
               'state': 'open', 'done_at': None, 'text_rev': 0, 'rev': 0, 'own': 1, 'series': None,
               'series_day': None, 'slot': None, 'once': 0, 'cal': None, 'cal_day': None, **fields}
        self._take(row)
        self._undo.append(lambda: self._forget(row))
        self._now[id] = True
        return row

    def _forget(self, row):
        self._kids[row['parent']].discard(row['id'])
        del self.rows[row['id']]

    def shown_on(self, day):
        """The day a line meant for `day` shows on: today, once it's past."""
        return max(day, self.today)

    def _where(self, to):
        """(place, day, part, parent) from a change's `to`."""
        to = to if isinstance(to, dict) else {}
        place = to.get('place')
        if place == 'rule':
            return place, None, None, None
        if place == 'backlog':
            try:
                return place, date.fromisoformat(to['day']) if to.get('day') is not None else None, None, None
            except (TypeError, ValueError):
                raise Refused("it names no day it has waited since") from None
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
        pos = self.room(there, there.index(anchor) + 1 if anchor is not None else 0, first_pos(day if place == 'day' else None))
        if place == 'day' and row['place'] == 'day' and self.shown_on(row['day']) == self.shown_on(day):
            day = row['day']        # only its order changed: it's still the line from Tuesday
        if place == 'backlog' and 'day' not in to:
            day = row['day'] if row['place'] == 'backlog' else self.today
        self.set(row, place=place, day=day, part=part, parent=parent, pos=pos)

    def room(self, there, at, first):
        """A number in the order for a line that goes in at place `at` of the
        lines `there`. `first` is for a place with nothing in it yet."""
        before = there[at - 1]['pos'] if at else None
        behind = there[at]['pos'] if at < len(there) else None
        if before is None:
            return first if behind is None else behind - STEP
        if behind is None:
            return before + STEP
        if behind - before > 1:
            return (before + behind) // 2
        pos = last = before + STEP                          # no number left between them: push the next ones down
        for r in there[at:]:
            if r['pos'] > last:
                break
            last += STEP
            self.set(r, pos=last)
        return pos

    def under(self, row):
        """The lines under `row` that aren't closed, at any depth."""
        found = [kid for kid in self.kids(row['id'], None) if kid['state'] in LIVE]
        return found + [r for kid in found for r in self.under(kid)]

    def inside(self, row, other):
        """Is `row` the line `other`, or under it at any depth? `other` can't go
        under `row` then: that's a circle, which nothing here gets out of."""
        while row is not None and row is not other:
            row = self.get(row['parent']) if row['parent'] else None
        return row is not None

    def _open(self, row):
        """Open a line, and whatever it sits in."""
        if row['state'] == 'off':           # changed on a device that didn't know yet: with all it had
            self._all_back(row)
        while row is not None:
            if row['place'] == 'day' and row['parent']:     # a missed copy: a line of its own, until tidy() folds it again
                self.set(row, state='open', done_at=None, parent=None)
            elif row['state'] != 'open':
                self.set(row, state='open', done_at=None)
            row = self.get(row['parent']) if row['parent'] else None

    def _all_back(self, row):
        self.set(row, state='open')
        self._load(self._off(row['id']))
        for kid in self.kids(row['id'], 'off'):
            self._all_back(kid)

    # ---- the kinds of change

    def _add(self, op, at):
        id = _id(op.get('line'), 'line')
        text = _text(op.get('text'), LINE_MAX, 'A line')
        row, to = self.get(id), op.get('to')
        if row is not None:
            if self._did(op['id']) is None:
                raise Refused("that line is already there")
            if row['state'] != 'gone':      # added before a list was put back (Store.save()), and that list has it
                return id, None, None
        if isinstance(to, dict) and to.get('place') == 'sub':
            parent = self.get(_id(to.get('parent'), 'line to go under'))
            if parent is None:
                raise Refused("the line it goes under isn't on the server")
            self._open(parent)      # typed under a line that was checked off elsewhere: show both
        if row is None:
            row = self.new(id, text)
        else:
            self.set(row, words=True, text=text, state='open', own=1)
        self._put(row, to, op.get('after'))
        return id, None, None

    def _words(self, op, at):
        row = self._need(op)
        text = _text(op.get('text'), LINE_MAX + len(OTHER), 'A line')
        if row['cal']:
            raise Refused('its words come from Google Calendar')
        over = op.get('over') if type(op.get('over')) is int else 0
        did = self._did(op['on']) if isinstance(op.get('on'), str) else None
        if did is not None:
            over = did['became'].get('over', did['rev'])
            aside = self.get(did['became']['aside']) if 'aside' in did['became'] else None
            if aside is not None:       # what was typed just before went into a sub line, so this does too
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
            if lost.strip() and not _has(kept, lost):
                sub = self.new(new_id(), OTHER + lost)
                self._put(sub, {'place': 'sub', 'parent': row['id']}, None)
                if lost is text:
                    became = {'aside': sub['id']}
            elif lost is text:              # theirs has it all. But theirs isn't on this screen yet, and the typing may go on
                became = {**(became or {}), 'over': over}
            text = kept
        if text != was:
            self.set(row, words=True, text=text, own=0 if op.get('own') == 0 and self._as_made(row, text) else 1)
        self._open(row)
        return row['id'], {'text': was}, became

    def _as_made(self, row, text):
        """Undo gives a copy its old words or its place back, and says it's
        untouched again (own: 0). Only when they are the repeat's words: a
        copy that counts as untouched can be rewritten. A calendar line's
        words are always Google's."""
        if row['cal']:
            return True
        like = self.get(row['series']) if row['series'] else None
        return like is not None and without_time(like['text']) == without_time(text)

    def _move(self, op, at):
        row = self._need(op)
        to = op.get('to')
        place, _day, _part, parent = self._where(to)
        if 'rule' in (place, row['place']) and place != row['place'] and 'sub' not in (place, row['place']):
            raise Refused("a repeat stays in Settings")
        up = self.get(parent) if parent else None
        if parent and (up is None or up['state'] != 'open'):
            raise Refused("the line it goes under is gone")
        if up is not None and self.inside(up, row):
            raise Refused("a line can't go under itself")
        was = {name: row[name] for name in ('place', 'part', 'parent', 'pos')}
        was['day'] = row['day'].isoformat() if row['day'] else None
        self._put(row, to, op.get('after'))
        if row['state'] in ('miss', 'off'):
            self._open(row)
        if parent:                      # in a missed copy it would be out of view
            self._open(self.get(parent))
        # A copy put in Backlog or under another line is James's from here on,
        # and so is a line taken out from under a copy. On another day it isn't.
        # A line of an event's note stays wherever he puts it.
        if row['series'] and (was['place'] != place or row['slot'] == NOTE or place == 'sub' and was['parent'] != parent):
            self.set(row, own=1)
        if op.get('own') == 0 and self._as_made(row, row['text']):
            self.set(row, own=0)
        if self.template(row) is not None:
            self.moved.add(row['id'])
        return row['id'], was, None

    def _check(self, op, at):
        return self._close(op, 'done', at.replace(microsecond=0))

    def _remove(self, op, at):
        return self._close(op, 'gone', None)

    def _close(self, op, state, done_at):
        row = self._need(op)
        if state == 'done' and self.template(row) is not None:
            raise Refused("a repeat isn't done, only the lines it makes are")
        closing = [row] + self.under(row) if row['state'] in LIVE else []
        stays = self._unseen(op, row, closing)
        closing = [r for r in closing if r['id'] not in stays]
        for r in closing:
            self.set(r, state=state, done_at=done_at)
        return closing[0]['id'] if closing else row['id'], None, {'closed': [r['id'] for r in closing]}

    def _unseen(self, op, row, closing):
        """What stays open of the lines a check or remove would close: the ones
        James put under it on another device, when the screen he did this on
        didn't have them yet, and what those are under. Not for a repeat:
        stopping one is about all of it."""
        seen, stays = op.get('seen'), set()
        if not isinstance(seen, list) or self.template(row) is not None:
            return stays
        seen = {id for id in seen if isinstance(id, str)}
        for r in closing[1:]:
            # Not his: a repeat's own lines, missed copies, and an event's note, which belongs to the event.
            if r['id'] in seen or not (r['own'] or r['cal'] and r['slot'] != NOTE):
                continue
            while r['id'] not in stays:
                stays.add(r['id'])
                if r is not row:
                    r = self.get(r['parent'])
        return stays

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
            if row is None or row['state'] != state:
                continue
            if row['place'] == 'day' and row['parent']:     # it was folded, and so it is again
                self.set(row, state='miss', done_at=None)
            else:
                self._open(row)
        return None, None, None

    def _rule(self, op, at):
        """When a repeat is due. `set` has what changes.
        first, subs   an ordinary line James made a repeat of becomes its
                      first copy, and the ones under it the copy's: {a line:
                      the repeat's line it's like}. Only when it's due that
                      day: a copy of a day it isn't due is taken off the list
        apart         copies that go back to being James's own lines"""
        row = self._need(op)
        if row['place'] != 'rule':
            raise Refused("that line isn't a repeat")
        change, first, subs, apart = (op.get(name) for name in ('set', 'first', 'subs', 'apart'))
        change, subs, apart = change or {}, subs or {}, apart or []
        if not (isinstance(change, dict) and isinstance(subs, dict) and isinstance(apart, list)
                and len(subs) + len(apart) <= SUBS_MAX):
            raise Refused("that isn't a way to repeat")
        old = self.rules.get(row['id'])
        rule = read_rule((plain_rule(old) if old else {}) | {k: v for k, v in change.items() if k in RULE})
        self._undo.append(lambda: self.rules.pop(row['id'], None) if old is None else self.rules.update({row['id']: old}))
        self.rules[row['id']] = {**rule, 'id': row['id'], 'rev': 0}
        self.dirty.add(row['id'])
        for id in apart:
            line = self.get(_id(id, 'line'))
            if line is not None and line['series']:
                self.set(line, own=1, series=None, series_day=None, slot=None)
                if line['state'] in (*LIVE, 'off'):
                    self._open(line)
        top = self.get(_id(first, 'line')) if first else None
        if top is not None and not top['cal'] and top['place'] == 'day' and top['state'] == 'open':
            day = self.shown_on(top['day'])
            due = slots_on(rule, day)
            slot = next((name for name, part, _time in due if part == top['part']), due[0][0] if due else None)
            if slot:
                self._make_like(top, row, day, slot)
            for id, like in subs.items() if slot else ():
                line, like = self.get(_id(id, 'line')), self.get(_id(like, 'line'))
                if line is not None and like is not None and self.template(like) is row:
                    self._make_like(line, like, day, '-' + slot)
        return row['id'], {'rule': plain_rule(old)} if old else None, None

    def _make_like(self, line, like, day, slot):
        same = without_time(line['text']) == without_time(like['text'])
        self.set(line, own=0 if same else 1, series=like['id'], series_day=day, slot=slot)

    def _notes(self, op, at):
        text, tab = _text(op.get('text'), NOTES_MAX, 'Notes'), _tab(op.get('tab'))
        if tab:
            self._tab_back(op, at)      # typed there on a device that didn't know yet
        now, rev = self.pad(tab)
        last = self._did(rev)
        over = op.get('over') if type(op.get('over')) is int else 0
        did = self._did(op['on']) if isinstance(op.get('on'), str) else None
        # The other device's words that an earlier change of this typing kept
        # above or below: the box being typed in doesn't show them yet. Only
        # the lines it doesn't have, or Notes would double with every clash.
        above = below = ''
        if did is not None:
            over = did['rev']
            above, below = did['became'].get('above', ''), did['became'].get('below', '')
        if rev > over and now not in (text, ''):
            above = below = ''
            if last is None or last['at'] <= at:
                below = '' if _has(text, now) else _only_in(now, text)
            else:
                above = now
        more = below if not above else '' if _has(above, text) else _only_in(text, above)
        self.pads[tab] = ((above or text) + (NOTES_OTHER + more if more else ''), rev)
        kept = {name: words for name, words in (('above', above), ('below', below)) if words}
        # Typed a moment ago on the same page: the old text is kept once per
        # stretch of typing, not once a second. It's also kept when most of it
        # goes at once, which can be a mistake. Settings lists them, as Earlier Notes.
        going_on = (last is not None and last['device'] == op.get('by') and at - last['at'] < NOTES_STRETCH
                    and len(text) * 2 > len(now))
        return tab or None, None if going_on else {'notes': now}, kept or None

    # ---- the tabs above Notes

    @property
    def notes(self):
        return self.pads['']

    def pad(self, tab):
        if tab not in self.pads:
            self.pads[tab] = self._pad(tab)
        return self.pads[tab]

    def _find_tab(self, tab):
        return next((n for n, t in enumerate(self.tabs) if t['id'] == tab), None)

    def _set_tabs(self, tabs):
        was = self.tabs
        self._undo.append(lambda: setattr(self, 'tabs', was))
        self.tabs, self._tabs_new = tabs, True

    def _name_tab(self, op, at):
        tab, name = _tab(op.get('tab')), ' '.join(_text(op.get('name'), 1000, "A tab's name").split())
        if not name or len(name) > TAB_MAX:
            raise Refused(f"a tab's name has 1 to {TAB_MAX} characters")
        n = self._find_tab(tab)
        if tab and n is None and sum(bool(t['id']) and not t.get('gone') for t in self.tabs) >= TABS_MAX:
            raise Refused(f"{TABS_MAX} tabs is the most")
        one, was = {'id': tab, 'name': name}, None if n is None else {'name': self.tabs[n]['name']}
        if n is None:
            self._set_tabs([one, *self.tabs] if not tab else [*self.tabs, one])
        else:
            self._set_tabs([*self.tabs[:n], one, *self.tabs[n + 1:]])
        return tab or None, was, None

    def _tab_gone(self, op, at):
        tab = _tab(op.get('tab'))
        n = self._find_tab(tab)
        if not tab or n is None:
            raise Refused("that tab isn't on the server")
        if not self.tabs[n].get('gone'):
            self._set_tabs([*self.tabs[:n], {**self.tabs[n], 'gone': 1}, *self.tabs[n + 1:]])
        return tab, {'notes': self.pad(tab)[0], 'name': self.tabs[n]['name']}, None

    def _tab_back(self, op, at):
        tab = _tab(op.get('tab'))
        n = self._find_tab(tab)
        if n is None:
            raise Refused("that tab isn't on the server")
        if self.tabs[n].get('gone'):
            self._set_tabs([*self.tabs[:n], {'id': tab, 'name': self.tabs[n]['name']}, *self.tabs[n + 1:]])
        return tab or None, None, None

    def _cal_hide(self, op, at):
        """Take a calendar line off the list, and keep it off: one that repeats
        or lasts several days, every time."""
        row = self._need(op)
        if not row['cal']:
            raise Refused("that line isn't from the calendar")
        key = row['series'] or row['id']
        closing = [row] + self.under(row) if row['state'] in LIVE else []
        for other in list(self.rows.values()):
            if other['cal'] and other['state'] in LIVE and (other['series'] or other['id']) == key:
                closing += [other] + self.under(other)
        ids = list(dict.fromkeys(r['id'] for r in closing))
        for id in ids:
            self.set(self.rows[id], state='gone', done_at=None)
        old = self.hidden.get(key)
        self._undo.append(lambda: self.hidden.pop(key, None) if old is None else self.hidden.update({key: old}))
        self.hidden[key] = {'title': without_time(row['text']),
                            'lines': list(dict.fromkeys((old['lines'] if old else []) + ids))}
        return row['id'], None, {'closed': ids}

    def _cal_show(self, op, at):
        """Stop hiding, and bring back what hiding closed. every: all of it
        (Undo). Without: not the days that have gone by."""
        key = op.get('key')
        entry = self.hidden.pop(key, None) if isinstance(key, str) else None
        if entry is None:
            return None, None, None
        self._undo.append(lambda: self.hidden.update({key: entry}))
        self.load(entry['lines'])
        for id in entry['lines']:           # a line comes before the ones under it
            row = self.rows.get(id)
            if row is None or row['state'] != 'gone':
                continue
            if row['cal']:
                if not op.get('every') and (row['cal_day'] is None or row['cal_day'] < self.today):
                    continue
            alone = not row['parent'] if row['slot'] == NOTE else row['cal']      # needs no line above it
            if not alone and not (row['parent'] and (self.get(row['parent']) or {}).get('state') in LIVE):
                continue
            if row['place'] == 'day' and row['parent']:     # it was folded, and so it is again
                self.set(row, state='miss', done_at=None)
            else:
                self._open(row)
        return None, None, None

    def _ends(self, op, at):
        """Only the times. The lines that go along to another part are moves
        of their own, from the device (P.setEnd() in view.js)."""
        was, change = self.ends, op.get('set')
        if not isinstance(change, dict):
            raise Refused("the parts of a day can't end then")
        self.ends = read_ends({**was, **change})
        return None, {'ends': was}, None

    _KINDS = {'add': _add, 'text': _words, 'move': _move, 'notes': _notes, 'check': _check,
              'uncheck': _uncheck, 'remove': _remove, 'restore': _restore, 'rule': _rule,
              'cal_hide': _cal_hide, 'cal_show': _cal_show, 'ends': _ends,
              'tab': _name_tab, 'tab_gone': _tab_gone, 'tab_back': _tab_back}

    # ---- the copies of one repeat, as days go by

    def tidy(self, new_day=False):
        """Fold the copies of a repeat that weren't done under the newest one
        that is due. What James typed in or under them moves over to it first,
        so it stays in view. new_day: copies set to be let go when their day
        is over are, unless something was typed there."""
        for row in [r for r in self.rows.values() if r['state'] == 'miss']:
            above = self.rows.get(row['parent'])
            if above is None or above['state'] not in LIVE:
                self.set(row, state='open', parent=None)
        series = {}
        for row in [r for r in self.rows.values() if r['state'] == 'open']:
            if row['place'] != 'day' or not row['series'] or row['own'] or row['day'] > self.today:
                continue
            if new_day and row['once'] and row['day'] < self.today and not self.typed(row):
                for r in [row] + self.under(row):
                    self.set(r, state='gone')
            elif row['series_day'] <= self.today:
                series.setdefault(row['series'], []).append(row)
        for copies in series.values():
            newest = max(r['series_day'] for r in copies)
            copies.sort(key=lambda r: (r['series_day'], PARTS.index(r['part']), r['pos'], r['id']))
            first = next(r for r in copies if r['series_day'] == newest)
            for row in copies:
                if row['series_day'] < newest:
                    self._hand_over(row, first)
                    self.set(row, state='miss', parent=first['id'])

    def _hand_over(self, old, new):
        """What James typed under `old` goes under `new`, in the same sub line
        if `new` has it. If not, the sub line comes along."""
        for kid in self.kids(old['id']):
            if not self.typed(kid):
                continue
            there = self.kids(new['id'])
            twin = next((r for r in there if kid['series'] and r['series'] == kid['series']
                         and (kid['slot'] == NOTE or not (kid['own'] or r['own']))), None)
            if twin is not None:
                self._hand_over(kid, twin)
            else:
                self.set(kid, parent=new['id'], pos=there[-1]['pos'] + STEP if there else 0, own=1)
