"""Pulse's list in MySQL: all of its SQL (mysql_tables/pulse.sql).

Every write goes through one named lock, so change numbers show up in the
order they were given out. Without it a device could read change 12 while 11
is still being saved, and never hear of 11.

A change and its number are saved in one transaction. A device that never got
the answer sends the change again under the same id, and the id is found in
the changes table: already done, skip it.
"""

import json
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone

from extensions import db_cursor, named_lock, real_site, transaction
from functions import pulse_days, pulse_ops

LOCK_SECONDS = 5
# How long the list's version number is trusted from memory. There is one web
# process, so this only delays changes made outside it (a job, the old dyno
# during a deploy).
HEAD_SECONDS = 60
ROWS_A_WRITE = 100
RESTORE_LINES_MAX = 20000

COLUMNS = ('id', 'parent', 'place', 'day', 'part', 'pos', 'text', 'state', 'done_at', 'text_rev', 'rev', 'own',
           'series', 'series_day', 'slot', 'once', 'cal', 'cal_day')
DAYS = ('day', 'series_day', 'cal_day')
# What a device gets: the rest is only for the server.
SENT = ('id', 'parent', 'place', 'day', 'part', 'pos', 'text', 'state', 'text_rev')


def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _loads(value):
    return json.loads(value) if value else {}


def _marks(n):
    return ', '.join(['%s'] * n)


class Head:
    """Which list this is and how far it has got: its id, its newest change's
    number, and how often "Sign out everywhere" was used."""

    def __init__(self, rev, list_id, out):
        self.rev, self.list_id, self.out = rev, list_id, out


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

    # ---- the version number

    def _read_head(self, cursor):
        cursor.execute(f"SELECT MAX(id) FROM {self.changes}")
        rev = cursor.fetchone()[0] or 0
        cursor.execute(f"SELECT k, v FROM {self.kv} WHERE k IN ('list', 'out')")
        kv = dict(cursor.fetchall())
        return Head(rev, kv.get('list', ''), int(kv.get('out', 0)))

    def _remember(self, head, writes=None):
        """Keep it in memory. A read (writes: the count when it started) is
        dropped if something was saved meanwhile: it may be older."""
        with self._guard:
            if writes is None:
                self._writes += 1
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

    def state(self, since, list_id):
        """What a device needs to catch up from change `since`, or None when
        nothing is newer. That answer comes from memory."""
        head = self.head()
        if since == head.rev and list_id == head.list_id:
            return None
        with db_cursor() as (_conn, cursor):
            return self._since(cursor, since, list_id)

    def _since(self, cursor, since, list_id):
        # The number first, then the lines: a change saved in between is sent
        # now and once more next time, never missed.
        head = self._read_head(cursor)
        whole = since <= 0 or list_id != head.list_id
        found = {'rev': head.rev, 'list': head.list_id}
        if not whole and since > head.rev:
            cursor.execute(f"SELECT COUNT(*) FROM {self.lines} WHERE state = 'open'")
            return {**found, 'behind': True, 'open': cursor.fetchone()[0]}
        where, args = ("state = 'open'", ()) if whole else ("rev > %s", (since,))
        cursor.execute(f"SELECT {', '.join(SENT)} FROM {self.lines} WHERE {where}", args)
        found['lines'] = [dict(zip(SENT, row)) for row in cursor.fetchall()]
        for line in found['lines']:
            line['day'] = line['day'].isoformat() if line['day'] else None
        text, rev = self._notes(cursor)
        if whole or rev > since:
            found['notes'] = {'text': text, 'rev': rev}
        if whole:
            found['whole'] = True
        return found

    def _notes(self, cursor):
        cursor.execute(f"SELECT v, rev FROM {self.kv} WHERE k = 'notes'")
        return cursor.fetchone() or ('', 0)

    def everything(self):
        """The whole list as one file: Settings, Download everything."""
        with db_cursor() as (_conn, cursor):
            head = self._read_head(cursor)
            cursor.execute(f"SELECT {', '.join(COLUMNS)} FROM {self.lines} WHERE state <> 'gone' ORDER BY pos, id")
            lines = [dict(zip(COLUMNS, row)) for row in cursor.fetchall()]
            notes = self._notes(cursor)[0]
        for line in lines:
            for name in (*DAYS, 'done_at'):
                line[name] = line[name].isoformat() if line[name] else None
        return {'pulse': 1, 'saved_at': utc_now().isoformat(timespec='seconds') + 'Z', 'rev': head.rev,
                'list': head.list_id, 'notes': notes, 'lines': lines}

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
            book, seen = self._open_book(cursor, ops, now)
            results = []
            for op in ops:
                if op['id'] in seen:
                    results.append({'id': op['id'], 'ok': True})
                    continue
                at = min(self._time(op.get('at'), stamp), stamp)
                try:
                    target, was, became = book.apply(op, at)
                except pulse_ops.Refused as why:
                    results.append({'id': op['id'], 'ok': False, 'why': str(why)})
                    continue
                rev = self._log(cursor, op['kind'], at, op['id'], op.get('by'), target, was, became)
                book.finish(op, rev, at, became)
                seen.add(op['id'])
                results.append({'id': op['id'], 'ok': True, **({'aside': True} if 'aside' in (became or {}) else {})})
            self._write_lines(cursor, [book.rows[id] for id in sorted(book.changed)])
            if book.notes_changed:
                self._set_kv(cursor, 'notes', *book.notes)
            answer = {**self._since(cursor, since, list_id), 'results': results}
        self._remember(Head(answer['rev'], head.list_id, head.out))
        return answer

    def _open_book(self, cursor, ops, now):
        """(the Book for this batch, the ids of the changes already done)."""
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
        seen = {op['id'] for op in ops if op['id'] in changes}

        def change(key):
            if key not in changes and type(key) is int:
                read_changes("id = %s", (key,))
            return changes.get(key)

        def fetch(id):
            cursor.execute(f"SELECT {', '.join(COLUMNS)} FROM {self.lines} WHERE id = %s", (id,))
            row = cursor.fetchone()
            return dict(zip(COLUMNS, row)) if row else None

        cursor.execute(f"SELECT {', '.join(COLUMNS)} FROM {self.lines} WHERE state = 'open'")
        rows = [dict(zip(COLUMNS, row)) for row in cursor.fetchall()]
        return pulse_ops.Book(rows, pulse_days.today_at(now), self._notes(cursor), fetch, change), seen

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

    def _set_kv(self, cursor, key, value, rev):
        cursor.execute(f"INSERT INTO {self.kv} (k, v, rev) VALUES (%s, %s, %s) AS new "
                       "ON DUPLICATE KEY UPDATE v = new.v, rev = new.rev", (key, value, rev))

    def sign_out_everywhere(self):
        """Every sign-in so far stops working. Returns the new count."""
        with self._changing() as cursor:
            head = self._read_head(cursor)
            head.out += 1
            head.rev = self._log(cursor, 'out', utc_now())
            self._set_kv(cursor, 'out', str(head.out), head.rev)
        self._remember(head)
        return head.out

    def restore(self, file):
        """Make the list what a downloaded file (or a device's own copy) says.
        The lines there now become 'gone', not deleted. The list gets a new
        id, so every device takes it whole. Raises Refused for a file that
        isn't one, before anything is changed."""
        lines, notes = self._read_file(file)
        with self._changing() as cursor:
            rev = self._log(cursor, 'restored', utc_now(), became={'lines': len(lines)})
            cursor.execute(f"UPDATE {self.lines} SET state = 'gone', rev = %s WHERE state = 'open'", (rev,))
            self._write_lines(cursor, [{**line, 'rev': rev, 'text_rev': rev} for line in lines])
            self._set_kv(cursor, 'notes', notes, rev)
            self._set_kv(cursor, 'list', pulse_ops.new_id(), rev)
            head = self._read_head(cursor)
            answer = self._since(cursor, 0, '')
        self._remember(head)
        return answer

    @staticmethod
    def _read_file(file):
        lines = file.get('lines') if isinstance(file, dict) else None
        notes = file.get('notes', '') if isinstance(file, dict) else None
        if not isinstance(lines, list) or not isinstance(notes, str) or len(lines) > RESTORE_LINES_MAX:
            raise pulse_ops.Refused("That isn't a file from Pulse.")
        blank = {name: None for name in COLUMNS} | {'own': 1, 'once': 0, 'state': 'open'}
        out = {}
        for n, line in enumerate(lines, 1):
            try:
                row = blank | {name: line[name] for name in COLUMNS if name in line}
                for name in DAYS:
                    row[name] = date.fromisoformat(row[name]) if row[name] else None
                row['done_at'] = datetime.fromisoformat(row['done_at']) if row['done_at'] else None
                good = (pulse_ops.ID.fullmatch(row['id']) and isinstance(row['text'], str)
                        and type(row['pos']) is int and row['state'] in ('open', 'done')
                        and (row['place'] == 'day' and row['day'] is not None and row['part'] in pulse_days.PARTS
                             or row['place'] == 'backlog' or row['place'] == 'sub' and pulse_ops.ID.fullmatch(row['parent'])))
            except (KeyError, TypeError, ValueError):
                good = False
            if not good or row['id'] in out:
                raise pulse_ops.Refused(f"Line {n:,} of that file can't be read, so nothing was changed.")
            out[row['id']] = row
        for row in out.values():
            # Every line has to be reachable from the top.
            seen, up = set(), row
            while up['place'] == 'sub':
                seen.add(up['id'])
                up = out.get(up['parent'])
                if up is None or up['id'] in seen or row['state'] == 'open' != up['state']:
                    raise pulse_ops.Refused("A line in that file sits under one that isn't there, so nothing was changed.")
        return list(out.values()), notes


REAL = Store('pulse_', 'jj:pulse')
PRACTICE = Store('pulse_try_', 'jj:pulse_try')


def store():
    """This request's list: the real one only on the live site. Staging
    shares prod's database, so a test there must not reach it."""
    return REAL if real_site() else PRACTICE
