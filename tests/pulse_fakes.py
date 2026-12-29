"""For Pulse's tests: made-up changes, and a database with the tables of
mysql_tables/pulse.sql, never the live ones.

    lite    SQLite in a temp file, always there. The few statements
            functions/pulse_store.py uses are put into SQLite's words.
    mysql   a throwaway MySQL on 127.0.0.1:33999, when one is running, for the
            SQL as it is:
              mysqld --no-defaults --initialize-insecure --datadir=DIR
              mysqld --no-defaults --datadir=DIR --port=33999 --bind-address=127.0.0.1 --mysqlx=OFF
                     --sql-mode=NO_ENGINE_SUBSTITUTION --default-time-zone=+00:00

pulse_store.db_cursor is swapped for the database's own `cursor`.
"""

import contextlib
import functools
import re
import sqlite3
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import mysql.connector

SQL = (Path(__file__).resolve().parent.parent / 'mysql_tables' / 'pulse.sql').read_text(encoding='utf-8')
PORT = 33999

TODAY = date(2027, 3, 10)        # a Wednesday
NOW = datetime(2027, 3, 10, 20, 0, tzinfo=timezone.utc)      # noon in Pacific time


class Device:
    """Makes changes the way a page does, each with an id of its own."""

    def __init__(self, name):
        self.name, self.n = name.ljust(8, '0'), 0

    def op(self, kind, line=None, at=NOW, **more):
        self.n += 1
        op = {'id': f'{self.name}op{self.n:06}', 'by': self.name, 'at': int(at.timestamp() * 1000), 'kind': kind}
        return {**op, **({'line': line} if line else {}), **more}


def day(n=0, part='e'):
    return {'place': 'day', 'day': (TODAY + timedelta(n)).isoformat(), 'part': part}


def under(parent):
    return {'place': 'sub', 'parent': parent}


BACKLOG, RULE_PLACE = {'place': 'backlog'}, {'place': 'rule'}


def waiting(days):
    """Backlog, for a line that has been there that long."""
    return {**BACKLOG, 'day': (TODAY - timedelta(days)).isoformat()}


# When a repeat is due, as (the rule, the first day to look, how many days, the
# days it's due with the part unless that's the evening). The server and the
# page both have to get these.
THU, SUN = [['e', '', [3]]], [['e', '', [6]]]
DUE = [
    ({'slots': [['e', '1700', [0, 1, 2, 3, 4]], ['m', '0800', [5, 6]], ['d', '1700', [5, 6]]]}, '2027-01-08', 4,
     '1/8, 1/9 m d, 1/10 m d, 1/11'),
    ({'slots': [['e', '1700', [1]], ['e', '1900', [1, 2]]]}, '2027-01-05', 2, '1/5 e e2, 1/6 e2'),
    ({'how': 'week2', 'starts': '2026-12-31', 'slots': THU}, '2026-12-20', 45, '12/31, 1/14, 1/28'),
    ({'how': 'week2', 'starts': '2027-01-07', 'slots': THU}, '2026-12-20', 40, '1/7, 1/21'),
    ({'how': 'week2', 'starts': '2027-01-05', 'slots': SUN}, '2026-12-20', 56, '1/10, 1/24, 2/7'),
    ({'how': 'week2', 'starts': '2027-01-06', 'slots': [['e', '', [0, 1, 2, 3, 4]]]}, '2027-01-01', 25,
     '1/6, 1/7, 1/8, 1/18, 1/19, 1/20, 1/21, 1/22'),
    ({'how': 'week2', 'starts': '2027-03-04', 'slots': THU}, '2027-03-01', 60, '3/4, 3/18, 4/1, 4/15, 4/29'),     # past a clock change
    ({'how': 'day', 'month_part': 'e', 'month_day': 31}, '2026-12-01', 120, '12/31, 1/31, 2/28'),
    ({'how': 'day', 'month_part': 'e', 'month_day': 30}, '2028-02-01', 60, '2/29, 3/30'),
    ({'how': 'nth', 'month_part': 'e', 'month_nth': 2, 'month_wd': 1}, '2027-01-01', 80, '1/12, 2/9, 3/9'),
    ({'how': 'nth', 'month_part': 'e', 'month_nth': -1, 'month_wd': 4}, '2026-12-01', 90, '12/25, 1/29, 2/26'),
    ({'how': 'nth', 'month_part': 'm', 'month_nth': 1, 'month_wd': 4}, '2027-01-01', 60, '1/1 m, 2/5 m'),
    ({'how': 'last', 'month_part': 'd'}, '2027-01-15', 60, '1/31 d, 2/28 d'),
    ({'slots': [['e', '', [0, 1, 2, 3, 4, 5, 6]]], 'ends': '2027-01-03'}, '2027-01-01', 9, '1/1, 1/2, 1/3'),
]


# (a day in January 2027, a time, the part of the day it's in). Before 0300 it's
# still the evening before. The server and the page both have to get these.
PARTS_OF = [(5, '0300', 'm'), (5, '0559', 'm'), (5, '0600', 'd'), (5, '1459', 'd'), (5, '1500', 'e'), (5, '2359', 'e'),
            (5, '0000', 'e'), (5, '0259', 'e'), (9, '0300', 'm'), (9, '0959', 'm'), (9, '1000', 'd'), (9, '1800', 'e'), (9, '0030', 'e')]
# The same with the ends James set in Settings, one of them past midnight.
ENDS = {'week_m': '0700', 'week_d': '1430', 'weekend_m': '0900', 'weekend_d': '0030'}
PARTS_BY_ENDS = [(5, '0659', 'm'), (5, '0700', 'd'), (5, '1429', 'd'), (5, '1430', 'e'), (9, '0859', 'm'), (9, '0900', 'd'),
                 (9, '2359', 'd'), (9, '0029', 'd'), (9, '0030', 'e'), (9, '0259', 'e')]


def random_op(rng, device, lines, known, today=TODAY):
    """Any change a page could send, sensible or not, as if from a device that
    is behind: `known` is what it last saw of each line's text_rev."""
    line = rng.choice(lines)
    to = rng.choice([{**day(part=rng.choice('amde')), 'day': (today + timedelta(rng.randint(-2, 8))).isoformat()},
                     rng.choice([BACKLOG, RULE_PLACE, waiting(rng.randint(0, 20)), {**BACKLOG, 'day': None}]), under(rng.choice(lines))])
    kind = rng.choice(['add'] * 4 + ['text'] * 4 + ['move'] * 6 + ['check', 'remove', 'undo', 'undo'])
    if kind == 'add':
        line = f'{device.name[0]}line{len(lines):05}{rng.randint(100, 999)}'
        lines.append(line)
        return device.op('add', line, text='new ' + line, to=to, after=rng.choice([None, *lines]))
    if kind == 'text':
        return device.op('text', line, text=f'words {rng.random()}', over=known.get(line, 0), **rng.choice([{}, {}, {'own': 0}]))
    if kind == 'move':
        return device.op('move', line, to=to, after=rng.choice([None, *lines]))
    if kind == 'undo':
        return device.op(rng.choice(['uncheck', 'restore']), undoes=f'{device.name}op{rng.randint(1, max(1, device.n)):06}')
    return device.op(kind, line, **rng.choice([{}, {'seen': rng.sample(lines, rng.randint(0, len(lines)))}]))


def random_rule(rng, device, repeats, lines):
    """Any change to a repeat, sensible or not."""
    line, some = rng.choice(repeats), lambda: sorted(rng.sample(range(7), rng.randint(0, 7)))
    if rng.random() < .15:
        return device.op('rule', line, set={}, first=rng.choice(lines), subs={rng.choice(lines): rng.choice(lines)})
    if rng.random() < .15:
        return device.op('rule', line, apart=rng.sample(lines, min(3, len(lines))))
    return device.op('rule', line, set=rng.choice([
        {'how': 'week', 'slots': [[part, rng.choice(['', '0700']), some()] for part in rng.sample('mde', 2)]},
        {'how': 'week2', 'starts': day(rng.randint(-20, 9))['day'], 'slots': [['e', '', some()]]},
        {'how': 'day', 'month_part': 'd', 'month_day': rng.randint(1, 31)}, {'if_missed': 'drop'}, {'if_missed': 'carry'},
        {'how': 'last', 'month_part': 'm'}, {'slots': [['e', '', [0, 1, 2, 3, 4, 5, 6]]], 'how': 'week'}, {'how': 'nonsense'}]))


def statements():
    """pulse.sql, one statement at a time, without its comments."""
    text = '\n'.join(re.sub(r'\s*--.*', '', line) for line in SQL.splitlines())
    return [s.strip() for s in text.split(';') if s.strip()]


class Lite:
    DAYS, TIMES = {'day', 'series_day', 'cal_day', 'starts', 'ends'}, {'done_at', 'at'}

    def __init__(self, folder):
        self.path = str(folder / 'pulse.db')
        self.locks = {}
        with contextlib.closing(sqlite3.connect(self.path)) as db:
            db.execute('PRAGMA journal_mode = WAL')
            for sql in statements():
                if sql.startswith('CREATE TABLE'):
                    db.execute(self._table(sql))

    @staticmethod
    def _table(sql):
        sql = re.sub(r'\) ENGINE=.*', ')', sql, flags=re.S)
        sql = re.sub(r' CHARACTER SET ascii', '', sql)
        sql = re.sub(r'\n\s+KEY \w+ \([^)]*\),?', '', sql)
        sql = re.sub(r'UNIQUE KEY \w+ ', 'UNIQUE ', sql)
        if 'AUTO_INCREMENT' in sql:
            sql = re.sub(r'BIGINT\s+NOT NULL AUTO_INCREMENT', 'INTEGER PRIMARY KEY AUTOINCREMENT', sql)
            sql = re.sub(r'\n\s+PRIMARY KEY \(id\),?', '', sql)
        return re.sub(r',\s*\)$', '\n)', sql)

    @contextlib.contextmanager
    def cursor(self):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=20, check_same_thread=False)
        cursor = _LiteCursor(self, db)
        try:
            yield _LiteConn(db), cursor
        finally:
            cursor.let_go()
            db.close()

    def drop(self):
        pass


class _LiteConn:
    def __init__(self, db):
        self.db = db

    def commit(self):
        if self.db.in_transaction:
            self.db.execute('COMMIT')


class _LiteCursor:
    def __init__(self, base, db):
        self.base, self.db, self.held, self.lastrowid, self.rows, self.names = base, db, None, None, [], []

    def execute(self, sql, args=()):
        if 'GET_LOCK' in sql:
            lock = self.base.locks.setdefault(args[0], threading.Lock())
            got = lock.acquire(timeout=args[1])
            self.held = lock if got else None
            self.rows = [(1 if got else 0,)]
            return
        if 'RELEASE_LOCK' in sql:
            self.let_go()
            self.rows = [(1,)]
            return
        sql = {'START TRANSACTION': 'BEGIN IMMEDIATE'}.get(sql, sql).replace('%s', '?')
        if 'ON DUPLICATE KEY UPDATE' in sql:
            head, tail = sql.split(' AS new ON DUPLICATE KEY UPDATE ')
            sql = head + ' ON CONFLICT DO UPDATE SET ' + tail.replace('new.', 'excluded.')
        args = tuple(a.isoformat(' ') if isinstance(a, datetime) else a.isoformat() if isinstance(a, date) else a
                     for a in args)
        done = self.db.execute(sql, args)
        self.names = [d[0] for d in done.description or ()]
        self.rows, self.lastrowid, self.rowcount = done.fetchall(), done.lastrowid, done.rowcount

    def _row(self, row):
        return tuple(value if value is None else date.fromisoformat(value) if name in self.base.DAYS
                     else datetime.fromisoformat(value) if name in self.base.TIMES else value
                     for name, value in zip(self.names or [''] * len(row), row))

    def fetchall(self):
        rows, self.rows = [self._row(r) for r in self.rows], []
        return rows

    def fetchone(self):
        return self._row(self.rows.pop(0)) if self.rows else None

    def let_go(self):
        if self.held:
            self.held.release()
            self.held = None

    def close(self):
        pass


class MySQL:
    def __init__(self):
        self.name = 'pulse_test_' + uuid.uuid4().hex[:8]
        with contextlib.closing(self._connect(None)) as db:
            cursor = db.cursor()
            cursor.execute('SELECT @@port')
            assert cursor.fetchone()[0] == PORT
            cursor.execute(f'CREATE DATABASE {self.name}')
        with contextlib.closing(self._connect(self.name)) as db:
            for sql in statements():
                db.cursor().execute(sql)

    @staticmethod
    def _connect(name):
        return mysql.connector.connect(host='127.0.0.1', port=PORT, user='root', password='', database=name,
                                       autocommit=True, connection_timeout=2)

    @classmethod
    @functools.cache            # asked once a run: when there's none, finding out takes 2 seconds
    def running(cls):
        try:
            cls._connect(None).close()
            return True
        except mysql.connector.Error:
            return False

    @contextlib.contextmanager
    def cursor(self):
        db = self._connect(self.name)
        try:
            yield db, db.cursor()
        finally:
            db.close()

    def drop(self):
        with contextlib.closing(self._connect(None)) as db:
            db.cursor().execute(f'DROP DATABASE {self.name}')
