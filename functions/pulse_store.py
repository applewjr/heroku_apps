"""Pulse's list in MySQL: all of its SQL (mysql_tables/pulse.sql).

Every write goes through one named lock, so change numbers show up in the
order they were given out. Without it a device could read change 12 while 11
is still being saved, and never hear of 11.

A change and its number are saved in one transaction. A device that never got
the answer sends the change again under the same id, and the id is found in
the changes table: already done, skip it.

The first request of a new day, and any change to a repeat, also fills in the
days ahead (functions/pulse_repeats.py). Everything James typed is saved
before that, so if it ever breaks it costs none of it.

Lines from Google Calendar are put in by functions/pulse_calendar.py, through
calendar() here.
"""

import json
import secrets
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

from extensions import db_cursor, named_lock, real_site, transaction
from functions import pulse_days, pulse_ops, pulse_repeats
from monitoring import alerts

LOCK_SECONDS = 5
# How long the list's version number is trusted from memory. There is one web
# process, so this only delays changes made outside it (a job, the old dyno
# during a deploy).
HEAD_SECONDS = 60
ROWS_A_WRITE = 100
KEEP_DAYS = 90
RESTORE_LINES_MAX = 20000
OUT = 'out:'            # in sign_ins(): this number was signed out
PAD = 'notes:'          # the notes on a tab of James's own: this, and the tab's id. The first tab's are 'notes'

COLUMNS = ('id', 'parent', 'place', 'day', 'part', 'pos', 'text', 'state', 'done_at', 'text_rev', 'rev', 'own',
           'series', 'series_day', 'slot', 'once', 'cal', 'cal_day')
DAYS = ('day', 'series_day', 'cal_day')
# What a device gets: the rest is only for the server.
SENT = ('id', 'parent', 'place', 'day', 'part', 'pos', 'text', 'state', 'text_rev', 'own', 'series', 'series_day',
        'slot', 'once', 'cal', 'cal_day')
# The changes that hold what a tab's notes were before them.
NOTES_KINDS = "('notes', 'restored', 'tab_gone')"
# When a repeat is due. Its words are a line, so this table's own columns for
# them stay empty.
RULES = ('id', *pulse_ops.RULE)


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _loads(value):
    return json.loads(value) if value else {}


def _marks(n):
    return ', '.join(['%s'] * n)


def alert(check, e):
    """Without the error's message: a database error can quote a line's text."""
    frames = traceback.extract_tb(e.__traceback__)[-5:]
    alerts.alert_throttled(check, exc=type(e).__name__, errno=getattr(e, 'errno', None),
                           at=' < '.join(f'{f.name}:{f.lineno}' for f in reversed(frames)))


class Head:
    """Which list this is and how far it has got: its id, its newest change's
    number, how often "Sign out everywhere" was used, and the day it was last
    filled in for."""

    def __init__(self, rev, list_id, out, day, oldest=0, restored=0):
        self.rev, self.list_id, self.out, self.day = rev, list_id, out, day
        self.oldest = oldest            # the first change that isn't cleared away yet
        self.restored = restored        # the change that last put a list back


class Store:
    def __init__(self, prefix, lock):
        self.lines, self.rules, self.changes, self.kv = (prefix + t for t in ('lines', 'rules', 'changes', 'kv'))
        self.lock = lock
        self._guard = threading.Lock()
        self.forget()

    def forget(self):
        """Nothing in memory, as after a restart."""
        with self._guard:
            self._head, self._head_at, self._writes = None, 0.0, 0
            self._sign_ins, self._sign_ins_at, self._sign_ins_n = None, 0.0, 0

    # ---- the version number

    def _read_head(self, cursor):
        cursor.execute(f"SELECT MIN(id), MAX(id) FROM {self.changes}")
        oldest, rev = (id or 0 for id in cursor.fetchone())
        cursor.execute(f"SELECT k, v, rev FROM {self.kv} WHERE k IN ('list', 'out', 'day')")
        kv = {k: (v, at) for k, v, at in cursor.fetchall()}
        list_id, restored = kv.get('list', ('', 0))
        return Head(rev, list_id, int(kv.get('out', (0,))[0]), kv.get('day', ('',))[0], oldest, restored)

    def _remember(self, head, writes=None):
        """Keep it in memory. A read (writes: the count when it started) is
        dropped if something was saved meanwhile: it may be older. So is a
        save that gets here after a newer one."""
        with self._guard:
            if writes is None:
                self._writes += 1
                if self._head and (head.rev, head.day) < (self._head.rev, self._head.day):
                    return
            elif writes != self._writes:
                return
            self._head, self._head_at = head, time.monotonic()

    def head(self):
        with self._guard:
            head, read_at, writes = self._head, self._head_at, self._writes
        if head is not None and time.monotonic() - read_at < HEAD_SECONDS:
            return head
        with db_cursor() as (_conn, cursor):
            head = self._read_head(cursor)
        self._remember(head, writes)
        return head

    # ---- reading

    def state(self, since, list_id, now):
        """What a device needs to catch up from change `since`, or None when
        nothing is newer. That answer comes from memory."""
        head = self.head()
        if head.day != pulse_days.today_at(now).isoformat():
            with self._changing() as cursor:
                head = self._turn_day(cursor, self._read_head(cursor), now)
            self._remember(head)
        if since == head.rev and list_id == head.list_id:
            return None
        with db_cursor() as (_conn, cursor):
            return self._since(cursor, since, list_id)

    def _since(self, cursor, since, list_id):
        # The number first, then the lines: a change saved in between is sent
        # now and once more next time, never missed.
        head = self._read_head(cursor)
        # A device that was away for months may have missed lines that have
        # been cleared away since (forget_old()).
        whole = since <= 0 or list_id != head.list_id or since < head.oldest - 1
        found = {'rev': head.rev, 'list': head.list_id, 'day': head.day}
        if not whole and since > head.rev:
            cursor.execute(f"SELECT COUNT(*) FROM {self.lines} WHERE state = 'open'")
            return {**found, 'behind': True, 'open': cursor.fetchone()[0]}
        # Whole, it has the copies that were checked off or removed ahead of
        # time too: put back from a device, the list mustn't make them again.
        where, args = ("state IN ('open', 'miss') OR series_day >= %s AND state IN ('done', 'gone')",
                       (head.day or '9999-12-31',)) if whole else ("rev > %s", (since,))
        cursor.execute(f"SELECT {', '.join(SENT)} FROM {self.lines} WHERE {where}", args)
        found['lines'] = [self._plain(dict(zip(SENT, row))) for row in cursor.fetchall()]
        found['rules'] = self._rules(cursor, "1 = 1" if whole else "rev > %s", () if whole else (since,))
        text, rev = self._notes(cursor)
        if whole or rev > since:
            found['notes'] = {'text': text, 'rev': rev}
        for name in ('holidays', 'hidden', 'ends'):
            value, rev = self._kv(cursor, name)
            if whole or rev > since:
                found[name] = _loads(value)
        value, rev = self._kv(cursor, 'tabs')
        if whole or rev > since:
            found['tabs'] = _loads(value) or []
        cursor.execute(f"SELECT k, v, rev FROM {self.kv} WHERE k LIKE %s AND rev > %s", (PAD + '%', 0 if whole else since))
        pads = {k.removeprefix(PAD): {'text': v, 'rev': rev} for k, v, rev in cursor.fetchall()}
        if whole or pads:
            found['pads'] = pads
        if 'hidden' in found:       # a device only needs the words, to list them
            found['hidden'] = {key: entry['title'] for key, entry in found['hidden'].items()}
        if whole:
            found['whole'] = True
        return found

    @staticmethod
    def _plain(line):
        """A line as JSON can have it."""
        return {name: value.isoformat() if isinstance(value, date) else value for name, value in line.items()}

    def _rules(self, cursor, where="1 = 1", args=()):
        """[{id, ...}], as JSON can have them, like a device sends them."""
        cursor.execute(f"SELECT {', '.join(RULES)} FROM {self.rules} WHERE {where} ORDER BY id", args)
        rules = [self._plain(dict(zip(RULES, row))) for row in cursor.fetchall()]
        return [{**rule, 'slots': json.loads(rule['slots'])} for rule in rules]

    def _notes(self, cursor):
        return self._kv(cursor, 'notes')

    def _tabs(self, cursor):
        return _loads(self._kv(cursor, 'tabs')[0]) or []

    def _pad(self, cursor, tab):
        return self._kv(cursor, PAD + tab if tab else 'notes')

    def _kv(self, cursor, key):
        """(value, the change that set it), or ('', 0)."""
        cursor.execute(f"SELECT v, rev FROM {self.kv} WHERE k = %s", (key,))
        return cursor.fetchone() or ('', 0)

    def everything(self):
        """The whole list as one file: Settings, Download everything."""
        # One transaction, so every read is of the same moment: a restore saved
        # part way through can't put half of each list in the file.
        with db_cursor() as (conn, cursor), transaction(conn, cursor):
            head = self._read_head(cursor)
            cursor.execute(f"SELECT {', '.join(COLUMNS)} FROM {self.lines} WHERE state IN ('open', 'miss', 'done') "
                           "OR state = 'gone' AND series_day >= %s ORDER BY pos, id", (head.day or '9999-12-31',))
            lines = [self._plain(dict(zip(COLUMNS, row))) for row in cursor.fetchall()]
            there = {line['id'] for line in lines}
            rules, notes = [r for r in self._rules(cursor) if r['id'] in there], self._notes(cursor)[0]
            holidays, hidden, ends = (_loads(self._kv(cursor, name)[0]) for name in ('holidays', 'hidden', 'ends'))
            tabs = [{**tab, **({'notes': self._pad(cursor, tab['id'])[0]} if tab['id'] else {})}
                    for tab in self._tabs(cursor) if not tab.get('gone')]
        return {'pulse': 2, 'saved_at': utc_now().isoformat(timespec='seconds') + 'Z', 'rev': head.rev,
                'list': head.list_id, 'notes': notes, 'rules': rules, 'lines': lines,
                'holidays': holidays, 'hidden': hidden, 'ends': ends, 'tabs': tabs}

    def closed_lately(self, most=60):
        """The lines checked off and the ones deleted last, `most` of each,
        newest first, with what a device needs to put one back."""
        found = {}
        with db_cursor() as (_conn, cursor):
            for kind, state in (('check', 'done'), ('remove', 'gone')):
                cursor.execute(
                    f"SELECT c.id, c.op_id, c.at, c.became, l.id, l.text, l.cal, l.place, up.text, up.cal "
                    f"FROM {self.changes} c INNER JOIN {self.lines} l ON l.id = c.target "
                    f"LEFT JOIN {self.lines} up ON up.id = l.parent "
                    "WHERE c.kind = %s AND l.state = %s ORDER BY c.id DESC LIMIT %s", (kind, state, most))
                for rev, op_id, at, became, id, text, cal, place, under, under_cal in cursor.fetchall():
                    closed = _loads(became).get('closed', [])
                    if closed and text.strip():     # not the second of two checks, which did nothing
                        found.setdefault(id, (rev, {
                            'op': op_id, 'kind': kind, 'at': self._told(at), 'text': text, 'cal': bool(cal),
                            'repeat': place == 'rule', 'under': under, 'under_cal': bool(under_cal), 'closed': closed}))
        return [line for _rev, line in sorted(found.values(), key=lambda x: -x[0])]

    @staticmethod
    def _told(at):
        return at.isoformat(timespec='seconds') + 'Z'

    def earlier_notes(self, most=60):
        """Notes as they were before each stretch of typing, before a list was
        put back or before their tab was taken off, newest first: [{'rev',
        'at', 'lines', 'tab'}]. at: when they got to be like that. tab: its
        name, '' for the first. notes_before(rev) has the words."""
        with db_cursor() as (_conn, cursor):
            cursor.execute(
                f"SELECT c.id, c.was, c.at, c.target, (SELECT b.at FROM {self.changes} b WHERE b.id < c.id "
                "AND b.kind IN ('notes', 'restored') AND COALESCE(b.target, '') = COALESCE(c.target, '') "
                f"ORDER BY b.id DESC LIMIT 1) AS at FROM {self.changes} c "
                f"WHERE c.kind IN {NOTES_KINDS} AND c.was IS NOT NULL ORDER BY c.id DESC LIMIT %s", (most,))
            found = cursor.fetchall()
            names = {tab['id']: tab['name'] for tab in self._tabs(cursor) if tab['id']}
        found = [(rev, _loads(was).get('notes', ''), since or until, tab) for rev, was, until, tab, since in found]
        return [{'rev': rev, 'at': self._told(at), 'lines': len(text.strip().split('\n')), 'tab': names.get(tab, '')}
                for rev, text, at, tab in found if text.strip()]

    def notes_before(self, rev):
        """Notes as they were before change `rev`."""
        with db_cursor() as (_conn, cursor):
            cursor.execute(f"SELECT was FROM {self.changes} WHERE id = %s AND kind IN {NOTES_KINDS}", (rev,))
            row = cursor.fetchone()
        return _loads(row and row[0]).get('notes', '')

    # ---- writing

    @contextmanager
    def _changing(self):
        """One write to the list. The commit happens while the lock is held."""
        with db_cursor() as (conn, cursor), named_lock(cursor, self.lock, LOCK_SECONDS), transaction(conn, cursor):
            yield cursor

    def save(self, ops, since, list_id, now):
        """Do a batch of changes, in order. The answer holds a result for each
        and what the device needs to catch up. `now` is an aware datetime."""
        stamp = now.astimezone(timezone.utc).replace(tzinfo=None)
        with self._changing() as cursor:
            head = self._read_head(cursor)
            if list_id != head.list_id or since > head.rev:
                # The list was restored, or the database went back in time:
                # the device has to catch up before its changes make sense.
                return {**self._since(cursor, since, list_id), 'results': []}
            restored = head.restored
            head = self._turn_day(cursor, head, now)
            book, done = self._open_book(cursor, ops, now)
            results = []
            for op in ops:
                # One from before a list was put back is done again: that list may not have it.
                if done.get(op['id'], 0) > restored:
                    results.append({'id': op['id'], 'ok': True})
                    continue
                at = min(self._time(op.get('at'), stamp), stamp)
                try:
                    target, was, became = book.apply(op, at)
                except pulse_ops.Refused as why:
                    results.append({'id': op['id'], 'ok': False, 'why': str(why)})
                    continue
                if op['id'] in done:
                    if became == {'closed': []}:        # closed in that list too: the first time counts, for Undo
                        results.append({'id': op['id'], 'ok': True})
                        continue
                    cursor.execute(f"UPDATE {self.changes} SET op_id = NULL WHERE op_id = %s", (op['id'],))
                rev = self._log(cursor, op['kind'], at, op['id'], op.get('by'), target, was, became)
                book.finish(op, rev, at, became)
                done[op['id']] = rev
                results.append({'id': op['id'], 'ok': True, **({'aside': True} if 'aside' in (became or {}) else {})})
            self._write_book(cursor, book)
            for tab in sorted(book.pads_changed):
                self._set_kv(cursor, PAD + tab if tab else 'notes', *book.pads[tab])
            if book.tabs_rev:
                self._set_kv(cursor, 'tabs', json.dumps(book.tabs), book.tabs_rev)
            with self._may_fail(cursor, 'pulse_repeats_failed'):
                if book.dirty:
                    pulse_repeats.refill(book, book.dirty)
                book.tidy()
                self._write_made(cursor, book, stamp)
            answer = {**self._since(cursor, since, list_id), 'results': results}
        self._remember(Head(answer['rev'], head.list_id, head.out, head.day))
        return answer

    @contextmanager
    def _may_fail(self, cursor, check):
        """Work the list can do without for now: if it breaks, only that is
        taken back, and an alert says so."""
        cursor.execute("SAVEPOINT before_this")
        try:
            yield
        except Exception as e:
            cursor.execute("ROLLBACK TO SAVEPOINT before_this")
            alert(check, e)

    def _turn_day(self, cursor, head, now):
        """The first request of a new day lets go of what doesn't carry over,
        folds the repeats that weren't done, and fills in one more day.
        Returns the head as it is after that."""
        today = pulse_days.today_at(now)
        if head.day == today.isoformat():
            return head
        with self._may_fail(cursor, 'pulse_new_day_failed'):
            book, _done = self._open_book(cursor, [], now)
            pulse_repeats.refill(book)
            book.tidy(new_day=True)
            self._write_made(cursor, book, now.astimezone(timezone.utc).replace(tzinfo=None))
            head = self._read_head(cursor)
            self._set_kv(cursor, 'day', today.isoformat(), head.rev)
        # Also when it failed: it's tried again within a minute, not on every request.
        return Head(head.rev, head.list_id, head.out, today.isoformat())

    def _write_book(self, cursor, book):
        self._write_lines(cursor, [book.rows[id] for id in sorted(book.changed)])
        for id in sorted(book.rules_changed):
            self._write_rule(cursor, book.rules[id])
        if book.hidden_rev:
            self._set_kv(cursor, 'hidden', json.dumps(book.hidden), book.hidden_rev)
        if book.ends_rev:
            self._set_kv(cursor, 'ends', json.dumps(book.ends), book.ends_rev)
        book.changed, book.rules_changed, book.hidden_rev, book.ends_rev = set(), set(), None, None

    def _write_made(self, cursor, book, at):
        """What the server did by itself is one change of its own."""
        if book.touched():
            book.stamp(self._log(cursor, 'repeats', at))
            self._write_book(cursor, book)

    def _open_book(self, cursor, ops, now):
        """(the Book for this batch, {a change already done: its number})."""
        named = {id for op in ops for id in (op['id'], op.get('on'), op.get('undoes'))
                 if isinstance(id, str) and pulse_ops.ID.fullmatch(id)}
        changes = {}

        def read_changes(where, args):
            cursor.execute(f"SELECT id, op_id, kind, device, at, became FROM {self.changes} WHERE {where}", args)
            for rev, op_id, kind, device, at, became in cursor.fetchall():
                changes[rev] = changes[op_id or rev] = {
                    'rev': rev, 'kind': kind, 'device': device, 'at': at, 'became': _loads(became)}

        if named:
            read_changes(f"op_id IN ({_marks(len(named))})", tuple(sorted(named)))
        done = {op['id']: changes[op['id']]['rev'] for op in ops if op['id'] in changes}

        def change(key):
            if key not in changes and type(key) is int:
                read_changes("id = %s", (key,))
            return changes.get(key)

        def fetch(id):
            cursor.execute(f"SELECT {', '.join(COLUMNS)} FROM {self.lines} WHERE id = %s", (id,))
            row = cursor.fetchone()
            return dict(zip(COLUMNS, row)) if row else None

        def lines(where, args=()):
            cursor.execute(f"SELECT {', '.join(COLUMNS)} FROM {self.lines} WHERE {where}", args)
            return [dict(zip(COLUMNS, row)) for row in cursor.fetchall()]

        def many(ids):
            return lines(f"id IN ({_marks(len(ids))})", tuple(ids)) if ids else []

        today = pulse_days.today_at(now)
        rules = {rule['id']: {**pulse_ops.read_rule(rule), 'id': rule['id'], 'rev': 0} for rule in self._rules(cursor)}
        return pulse_ops.Book(
            lines("state IN ('open', 'miss')"), today, self._notes(cursor), fetch, change, rules,
            copies=lambda: lines("series_day >= %s AND state IN ('done', 'gone', 'off')", (today,)),
            off=lambda id: lines("parent = %s AND state = 'off'", (id,)),
            many=many, below=lambda id: lines("parent = %s", (id,)),
            hidden=_loads(self._kv(cursor, 'hidden')[0]),
            ends={**pulse_days.ENDS, **_loads(self._kv(cursor, 'ends')[0])},
            tabs=self._tabs(cursor), pad=lambda tab: self._pad(cursor, tab)), done

    @staticmethod
    def _time(ms, otherwise):
        """A device's time (milliseconds since 1970) as a UTC datetime."""
        if type(ms) is not int or not 0 < ms < 4_000_000_000_000:
            return otherwise
        return datetime(1970, 1, 1) + timedelta(milliseconds=ms)

    def _log(self, cursor, kind, at, op_id=None, device=None, target=None, was=None, became=None):
        """One row in the changes table. Returns its number."""
        cursor.execute(
            f"INSERT INTO {self.changes} (op_id, device, kind, target, was, became, at) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (op_id, device, kind, target, json.dumps(was) if was else None,
             json.dumps(became) if became else None, at))
        return cursor.lastrowid

    def _write_lines(self, cursor, rows):
        keep = ', '.join(f"{name} = new.{name}" for name in COLUMNS[1:])
        for i in range(0, len(rows), ROWS_A_WRITE):
            some = rows[i:i + ROWS_A_WRITE]
            cursor.execute(
                f"INSERT INTO {self.lines} ({', '.join(COLUMNS)}) VALUES "
                + ', '.join([f"({_marks(len(COLUMNS))})"] * len(some))
                + f" AS new ON DUPLICATE KEY UPDATE {keep}",
                tuple(row[name] for row in some for name in COLUMNS))

    def _write_rule(self, cursor, rule):
        names = (*RULES, 'rev', 'pos', 'text')
        row = {**rule, 'slots': json.dumps(rule['slots']), 'pos': 0, 'text': ''}
        cursor.execute(
            f"INSERT INTO {self.rules} ({', '.join(names)}) VALUES ({_marks(len(names))}) AS new "
            f"ON DUPLICATE KEY UPDATE {', '.join(f'{name} = new.{name}' for name in names[1:])}",
            tuple(row[name] for name in names))

    def _set_kv(self, cursor, key, value, rev):
        cursor.execute(f"INSERT INTO {self.kv} (k, v, rev) VALUES (%s, %s, %s) AS new "
                       "ON DUPLICATE KEY UPDATE v = new.v, rev = new.rev", (key, value, rev))

    # ---- the morning email (scheduled_tasks_pulse/pulse_email.py)

    def new_day(self, now):
        """Fill in the day, if nobody opened Pulse since it started."""
        with self._changing() as cursor:
            head = self._turn_day(cursor, self._read_head(cursor), now)
        self._remember(head)

    def emailed(self, now):
        """The email went out. datasets/health_checks.yaml alerts when this gets old."""
        with self._changing() as cursor:
            self._set_kv(cursor, 'emailed', now.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S'),
                         self._read_head(cursor).rev)

    def forget_old(self, now, days=KEEP_DAYS):
        """Clear away what was closed more than 90 days ago, and the changes
        from before that. Returns how many lines that was."""
        today = pulse_days.today_at(now)
        with self._changing() as cursor:
            # Up to the first one that isn't that old. `at` is the device's time,
            # so one made offline long ago can have a high number.
            cursor.execute(f"SELECT id FROM {self.changes} WHERE at >= %s ORDER BY id LIMIT 1",
                           (now.astimezone(timezone.utc).replace(tzinfo=None) - timedelta(days),))
            recent, newest = cursor.fetchone(), self._read_head(cursor).rev
            # The newest change always stays: its number is the list's version.
            last = min(recent[0] if recent else newest, newest) - 1
            if last <= 0:
                return 0
            cursor.execute(f"DELETE FROM {self.lines} WHERE state IN ('done', 'gone', 'off') AND rev <= %s "
                           "AND (series_day IS NULL OR series_day < %s)", (last, today))
            lines = cursor.rowcount
            cursor.execute(f"DELETE FROM {self.rules} WHERE id NOT IN (SELECT id FROM {self.lines})")
            cursor.execute(f"DELETE FROM {self.changes} WHERE id <= %s", (last,))
            self._forget_tabs(cursor)
        self.forget()
        return lines

    def _forget_tabs(self, cursor):
        """The tabs James took off, once no change is about them anymore."""
        value, rev = self._kv(cursor, 'tabs')
        tabs, keep = _loads(value) or [], []
        for tab in tabs:
            if tab.get('gone'):
                cursor.execute(f"SELECT id FROM {self.changes} WHERE target = %s LIMIT 1", (tab['id'],))
                if cursor.fetchone() is None:
                    cursor.execute(f"DELETE FROM {self.kv} WHERE k = %s", (PAD + tab['id'],))
                    continue
            keep.append(tab)
        if len(keep) < len(tabs):
            self._set_kv(cursor, 'tabs', json.dumps(keep), rev)

    # ---- signing in and out (routes/pulse.py)

    def sign_ins(self):
        """{a sign-in's number: until when it's good}, and {OUT + the number of
        one that was signed out: until when its cookie could be}. From memory
        for up to a minute, like the version number."""
        with self._guard:
            found, read_at, n = self._sign_ins, self._sign_ins_at, self._sign_ins_n
        if found is not None and time.monotonic() - read_at < HEAD_SECONDS:
            return found
        with db_cursor() as (_conn, cursor):
            found = _loads(self._kv(cursor, 'signins')[0])
        with self._guard:
            if n == self._sign_ins_n:       # if not, one was changed while this was being read
                self._sign_ins, self._sign_ins_at = found, time.monotonic()
        return found

    def _change_sign_ins(self, change):
        """change(them) alters them, under the lock. Not a change of the list,
        so its number stays."""
        with self._changing() as cursor:
            found, now = _loads(self._kv(cursor, 'signins')[0]), utc_now().isoformat(timespec='seconds')
            found = {id: until for id, until in found.items() if until > now}
            answer = change(found)
            self._set_kv(cursor, 'signins', json.dumps(found), self._read_head(cursor).rev)
        self._forget_sign_ins()
        return answer

    def use_code(self, step):
        """A sign-in code (functions/pulse_code.py) works once. step: the half
        minute it's for. False if that one or a later one was used before."""
        with self._changing() as cursor:
            if step <= int(self._kv(cursor, 'code')[0] or 0):
                return False
            self._set_kv(cursor, 'code', str(step), self._read_head(cursor).rev)
            return True

    def _forget_sign_ins(self):
        """They changed: read them again."""
        with self._guard:
            self._sign_ins, self._sign_ins_n = None, self._sign_ins_n + 1

    def is_signed_in(self, id, numbered=True):
        return self._counts(self.sign_ins(), id, numbered)

    @staticmethod
    def _counts(found, id, numbered):
        """numbered=False: a cookie from before sign-ins had a number. Nobody
        wrote those down, so it counts until it's signed out."""
        return id in found or not numbered and OUT + id not in found

    def sign_in(self, seconds, old=None, numbered=True):
        """A number for a new sign-in that's good for so long, or the same one
        (`old`) for longer. None when `old` was signed out meanwhile."""
        def change(found):
            if old is not None and not self._counts(found, old, numbered):
                return None
            id = old or secrets.token_hex(12)
            found[id] = self._until(seconds)
            return id
        return self._change_sign_ins(change)

    def sign_out(self, id, seconds):
        """seconds: how long a cookie with this number could still be good."""
        def change(found):
            found.pop(id, None)
            found[OUT + id] = self._until(seconds)
        self._change_sign_ins(change)

    @staticmethod
    def _until(seconds):
        return (utc_now() + timedelta(seconds=seconds)).isoformat(timespec='seconds')

    def sign_out_everywhere(self):
        """Every sign-in so far stops working. Returns the new count. Their
        numbers go in the same transaction: a moment later there can be a new
        sign-in among them, with the new count."""
        with self._changing() as cursor:
            head = self._read_head(cursor)
            head.out += 1
            head.rev = self._log(cursor, 'out', utc_now())
            self._set_kv(cursor, 'out', str(head.out), head.rev)
            self._set_kv(cursor, 'signins', '{}', head.rev)
        self._remember(head)
        self._forget_sign_ins()
        return head.out

    def restore(self, file, now):
        """Make the list what a downloaded file (or a device's own copy) says.
        The lines there now become 'gone', not deleted. The list gets a new
        id, so every device takes it whole. Raises Refused for a file that
        isn't one, before anything is changed."""
        lines, rules, notes, hidden, ends, tabs = self._read_file(file)
        with self._changing() as cursor:
            if tabs is not None:        # a file from before there were any leaves them alone
                gone, texts = self._restore_tabs(cursor, tabs)
            rev = self._log(cursor, 'restored', utc_now(), was={'notes': self._notes(cursor)[0]}, became={'lines': len(lines)})
            # Without its day, a calendar line the file doesn't have comes back at the next read.
            cursor.execute(f"UPDATE {self.lines} SET state = 'gone', cal_day = NULL, rev = %s "
                           "WHERE state IN ('open', 'miss')", (rev,))
            # The repeats' lines there now no longer count: the file says what was done.
            cursor.execute(f"UPDATE {self.lines} SET series = NULL, series_day = NULL, slot = NULL WHERE series IS NOT NULL")
            self._write_lines(cursor, [{**line, 'rev': rev, 'text_rev': rev} for line in lines])
            # Only the file says when its repeats are due. The ones it doesn't have keep theirs, for Undo.
            cursor.execute(f"DELETE FROM {self.rules} WHERE id IN "
                           f"(SELECT id FROM {self.lines} WHERE place = 'rule' AND state = 'open')")
            for rule in rules:
                self._write_rule(cursor, {**rule, 'rev': rev})
            self._set_kv(cursor, 'notes', notes, rev)
            if hidden is not None:      # a file from before the calendar leaves it alone
                self._set_kv(cursor, 'hidden', json.dumps(hidden), rev)
            if ends is not None:        # and one from before they could be set
                self._set_kv(cursor, 'ends', json.dumps(ends), rev)
            if tabs is not None:
                for id, text in texts.items():
                    self._set_kv(cursor, PAD + id, text, rev)
                self._set_kv(cursor, 'tabs', json.dumps([{'id': tab['id'], 'name': tab['name']} for tab in tabs] + gone), rev)
            self._set_kv(cursor, 'list', pulse_ops.new_id(), rev)
            self._set_kv(cursor, 'day', '', rev)
            head = self._turn_day(cursor, self._read_head(cursor), now)
            answer = self._since(cursor, 0, '')
        self._remember(head)
        return answer

    def _restore_tabs(self, cursor, tabs):
        """What a file's tabs change, each a change of its own for Earlier Notes:
        the 'restored' one is only about the first tab's. Returns the tabs
        there now that the file doesn't have, and {tab: its notes} for the
        ones that get other notes. A tab that stays the same is left alone."""
        there, texts = {tab['id'] for tab in tabs}, {}
        old = {tab['id']: tab for tab in self._tabs(cursor) if tab['id']}
        open_now = {id for id, tab in old.items() if not tab.get('gone')}
        for id in sorted(open_now - there):
            self._log(cursor, 'tab_gone', utc_now(), target=id, was={'notes': self._pad(cursor, id)[0], 'name': old[id]['name']})
        for tab in tabs:
            now = self._pad(cursor, tab['id'])[0] if tab['id'] else ''
            if tab['id'] and tab['notes'] != now:
                texts[tab['id']] = tab['notes']         # one that was gone had its notes kept when it went
                self._log(cursor, 'notes', utc_now(), target=tab['id'], was={'notes': now} if tab['id'] in open_now else None)
        return [{**tab, 'gone': 1} for id, tab in old.items() if id not in there], texts

    @staticmethod
    def _read_file(file):
        file = file if isinstance(file, dict) else {}
        lines, rules, notes = file.get('lines'), file.get('rules', []), file.get('notes', '')
        if not (isinstance(lines, list) and isinstance(rules, list) and isinstance(notes, str)
                and len(lines) <= RESTORE_LINES_MAX):
            raise pulse_ops.Refused("That isn't a file from Pulse.")
        blank = {name: None for name in COLUMNS} | {'own': 1, 'once': 0, 'state': 'open'}
        out = {}
        for n, line in enumerate(lines, 1):
            try:
                row = blank | {name: line[name] for name in COLUMNS if name in line}
                for name in DAYS:
                    row[name] = date.fromisoformat(row[name]) if row[name] else None
                row['done_at'] = datetime.fromisoformat(row['done_at']) if row['done_at'] else None
                row['own'], row['once'] = int(row['own']), int(row['once'])
                good = (pulse_ops.ID.fullmatch(row['id']) and isinstance(row['text'], str)
                        and (row['cal'] is None or isinstance(row['cal'], str) and len(row['cal']) <= 20)
                        and type(row['pos']) is int and row['state'] in ('open', 'miss', 'done', 'gone')
                        and (row['state'] != 'gone' if row['series'] is None
                             else pulse_ops.ID.fullmatch(row['series']) and row['series_day'] is not None)
                        and (row['place'] == 'day' and row['day'] is not None and row['part'] in pulse_days.PARTS
                             or row['place'] in ('backlog', 'rule')
                             or row['place'] == 'sub' and pulse_ops.ID.fullmatch(row['parent'])))
            except (KeyError, TypeError, ValueError):
                good = False
            if not good or row['id'] in out:
                raise pulse_ops.Refused(f"Line {n:,} of that file can't be read, so nothing was changed.")
            out[row['id']] = row
        for row in [r for r in out.values() if r['state'] in pulse_ops.LIVE]:
            # Every line has to be reachable from the top.
            seen, up = set(), row
            while up['place'] == 'sub':
                seen.add(up['id'])
                up = out.get(up['parent'])
                if up is None or up['id'] in seen or up['state'] not in pulse_ops.LIVE:
                    raise pulse_ops.Refused("A line in that file sits under one that isn't there, so nothing was changed.")
        try:
            rules = [{**pulse_ops.read_rule(rule), 'id': rule['id']} for rule in rules if out[rule['id']]['place'] == 'rule']
        except (KeyError, TypeError, AttributeError, pulse_ops.Refused):
            raise pulse_ops.Refused("A repeat in that file can't be read, so nothing was changed.") from None
        hidden = file.get('hidden')
        if isinstance(hidden, dict):    # {key: {'title', 'lines'}}, or just the words, from a device's copy
            hidden = {key: entry if isinstance(entry, dict) else {'title': entry} for key, entry in hidden.items()}
            hidden = {key: {'title': str(entry.get('title', '')),
                            'lines': [id for id in entry.get('lines') or ()
                                      if isinstance(id, str) and pulse_ops.ID.fullmatch(id)]}
                      for key, entry in hidden.items() if pulse_ops.ID.fullmatch(key)}
        else:
            hidden = None
        try:
            ends = pulse_ops.read_ends(file['ends']) if 'ends' in file else None
        except pulse_ops.Refused:
            raise pulse_ops.Refused("The day's parts in that file can't be read, so nothing was changed.") from None
        return list(out.values()), rules, notes, hidden, ends, Store._read_tabs(file)

    @staticmethod
    def _read_tabs(file):
        """The tabs in a file, each but the first with its notes. None when
        the file is from before there were any."""
        if 'tabs' not in file:
            return None
        try:
            tabs = [{'id': tab['id'], 'name': tab['name'], **({'notes': tab['notes']} if tab['id'] else {})}
                    for tab in file['tabs']]
            good = (isinstance(file['tabs'], list) and len({tab['id'] for tab in tabs}) == len(tabs)
                    and all((n == 0 if tab['id'] == '' else pulse_ops.ID.fullmatch(tab['id']) and isinstance(tab['notes'], str))
                            and isinstance(tab['name'], str) and 0 < len(tab['name']) <= pulse_ops.TAB_MAX
                            for n, tab in enumerate(tabs)))
        except (KeyError, TypeError):
            good = False
        if not good:
            raise pulse_ops.Refused("The tabs in that file can't be read, so nothing was changed.")
        return tabs

    # ---- Google Calendar (functions/pulse_calendar.py)

    def calendar_span(self):
        """(the day of the last read where every calendar answered, the oldest
        day Google gave a line that's still open), each None when there's none."""
        with db_cursor() as (_conn, cursor):
            read_last = self._kv(cursor, 'cal_read')[0]
            cursor.execute(f"SELECT MIN(cal_day) AS cal_day FROM {self.lines} "
                           "WHERE state IN ('open', 'miss') AND cal IS NOT NULL")
            oldest = cursor.fetchone()[0]
        return date.fromisoformat(read_last) if read_last else None, oldest

    def calendar(self, now, put, holidays=None, good_day=None):
        """One read of Google Calendar, as a change of the server's own.
        put(book) puts the events in the list. Nothing is written when nothing
        is different. holidays: {day: names}, or None to leave them. good_day:
        today, when every calendar answered. Returns how many lines changed."""
        stamp = now.astimezone(timezone.utc).replace(tzinfo=None)
        with self._changing() as cursor:
            head = self._turn_day(cursor, self._read_head(cursor), now)
            book, _done = self._open_book(cursor, [], now)
            put(book)
            book.tidy()
            news = holidays is not None and holidays != _loads(self._kv(cursor, 'holidays')[0])
            rev, changed = head.rev, 0
            if book.touched() or news:
                rev = self._log(cursor, 'calendar', stamp)
                book.stamp(rev)
                changed = len(book.changed)
                self._write_book(cursor, book)
                if news:
                    self._set_kv(cursor, 'holidays', json.dumps(holidays), rev)
            if good_day and self._kv(cursor, 'cal_read')[0] != good_day:
                self._set_kv(cursor, 'cal_read', good_day, rev)
        self._remember(Head(rev, head.list_id, head.out, head.day))
        return changed


REAL = Store('pulse_', 'jj:pulse')
PRACTICE = Store('pulse_try_', 'jj:pulse_try')


def store():
    """This request's list: the real one only on the live site. Staging
    shares prod's database, so a test there must not reach it."""
    return REAL if real_site() else PRACTICE
