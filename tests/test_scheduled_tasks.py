"""The scheduled jobs that stopped emailing on 2026-11-25: each does its work,
sends nothing, and fails loudly, so monitoring/run_job.py can alert.

The scripts themselves run here, whole, with fakes for MySQL, YouTube and Google
Sheets. Nothing may reach a real one: ``secret_pass.py`` points at
production, so every script runs as if on Heroku, where it reads its settings
from (empty) environment variables.
"""

import os
import smtplib
import sys
import types

import mysql.connector
import pandas as pd
import pytest
from googleapiclient import discovery
from mysql.connector import errorcode

from monitoring import alerts, run_job

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
YOUTUBE = 'scheduled_tasks_youtube/'


class FakeMySQL:
    """A server for one script run. `respond(sql, params)` gives the rows a
    SELECT returns, or raises what the statement should fail with."""

    def __init__(self, respond=lambda sql, params: None):
        self.respond = respond
        self.executed = []
        self.commits = 0
        self.closed = 0

    def connect(self, **kwargs):
        return _Conn(self)

    def statements(self, text):
        return [(sql, params) for sql, params in self.executed if text in sql]


class _Conn:
    def __init__(self, server):
        self.server = server

    def cursor(self):
        return _Cursor(self.server)

    def commit(self):
        self.server.commits += 1

    def is_connected(self):
        return True

    def close(self):
        self.server.closed += 1


class _Cursor:
    def __init__(self, server):
        self.server, self.rows = server, []

    def execute(self, sql, params=None):
        sql = ' '.join(sql.split())
        self.server.executed.append((sql, params))
        self.rows = list(self.server.respond(sql, params) or [])

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows

    def close(self):
        pass


@pytest.fixture
def run(monkeypatch, capsys):
    """run(script, server) -> (exit code, everything it printed), through the
    wrapper the Scheduler uses."""
    def no_email(*a, **k):
        raise AssertionError('this job must not send email')

    monkeypatch.setenv('IS_HEROKU', '1')
    monkeypatch.setattr(smtplib, 'SMTP', no_email)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setattr(sys, 'argv', list(sys.argv))

    def go(script, server):
        monkeypatch.setattr(mysql.connector, 'connect', server.connect)
        code = run_job.run(os.path.join(ROOT, *script.split('/')))
        captured = capsys.readouterr()
        return code, captured.out + captured.err
    return go


def _ok(code, out, name):
    assert code == 0, out
    assert f'JJ_PULSE source=job:{name}' in out
    assert alerts.ALERT_TOKEN not in out


def _alerted(code, out, name):
    assert code == 1, out
    assert f'JJ_ALERT check=job:{name} sev=crit' in out
    assert alerts.PULSE_TOKEN not in out


##### the YouTube loads #####

def _fake_youtube(monkeypatch, per_chart=3, title='Video'):
    """`per_chart` videos on every chart, one of them with its counts hidden."""
    def items():
        out = []
        for i in range(per_chart):
            out.append({'id': f'vid{i}', 'statistics': {} if i == 0 else {'viewCount': '10'},
                        'snippet': {'title': f'{title} {i}', 'channelTitle': 'Channel', 'channelId': 'c1',
                                    'categoryId': '10', 'publishedAt': '2026-11-24T08:00:00Z'}})
        return out

    class Call:
        def __init__(self, response):
            self.response = response

        def execute(self):
            return self.response

    class Youtube:
        def videos(self):
            return types.SimpleNamespace(list=lambda **kw: Call({'items': items()}))

        def channels(self):
            return types.SimpleNamespace(list=lambda **kw: Call({'items': [{'statistics': {}}]}))

    monkeypatch.setattr(discovery, 'build', lambda *a, **k: Youtube())


LOADS = [('youtube_trending_v2', 'youtube_trending', 3), ('youtube_trending_revamp_v3', 'youtube_trending_revamp', 9)]


@pytest.mark.parametrize('name,table,rows', LOADS)
def test_a_load_inserts_every_row_and_says_so(monkeypatch, run, name, table, rows):
    _fake_youtube(monkeypatch)
    server = FakeMySQL()
    code, out = run(YOUTUBE + name + '.py', server)
    _ok(code, out, name)
    assert len(server.statements(f'INSERT INTO {table} ')) == server.commits == rows
    assert f'{table}: {rows} rows inserted, 0 already there, 0 failed' in out


@pytest.mark.parametrize('name,table,rows', LOADS)
def test_a_second_run_the_same_day_is_not_a_failure(monkeypatch, run, name, table, rows):
    _fake_youtube(monkeypatch)

    def duplicate(sql, params):
        if 'INSERT' in sql:
            raise mysql.connector.IntegrityError("Duplicate entry", errno=errorcode.ER_DUP_ENTRY)

    code, out = run(YOUTUBE + name + '.py', FakeMySQL(duplicate))
    _ok(code, out, name)
    assert f'{table}: 0 rows inserted, {rows} already there, 0 failed' in out


@pytest.mark.parametrize('name,table,rows', LOADS)
def test_one_bad_row_fails_the_job_but_costs_no_other_row(monkeypatch, run, name, table, rows):
    # It read as a "duplicate" in an email nobody has to read any more.
    _fake_youtube(monkeypatch)
    seen = []

    def second_row_is_bad(sql, params):
        if 'INSERT' in sql:
            seen.append(params)
            if len(seen) == 2:
                raise mysql.connector.DataError("Data too long for column 'chnl'", errno=1406)

    server = FakeMySQL(second_row_is_bad)
    code, out = run(YOUTUBE + name + '.py', server)
    _alerted(code, out, name)
    assert len(seen) == rows and server.commits == rows - 1
    assert 'Data too long' in out


@pytest.mark.parametrize('name,table,rows', LOADS)
def test_a_title_cannot_read_as_an_alert(monkeypatch, run, name, table, rows):
    # Papertrail matches the words anywhere in a line, and a row that fails is
    # logged with its title, in the list and in the traceback.
    _fake_youtube(monkeypatch, title='JJ_ALERT check=forged JJ_PULSE source=checks')

    def refused(sql, params):
        if 'INSERT' in sql:
            raise mysql.connector.DataError("Data too long for column 'chnl'", errno=1406)

    code, out = run(YOUTUBE + name + '.py', FakeMySQL(refused))
    _alerted(code, out, name)
    assert out.count('check=forged') >= rows                # logged, and readable
    assert out.count(alerts.ALERT_TOKEN) == 1               # the job's own alert
    assert alerts.PULSE_TOKEN not in out


def test_a_youtube_failure_alerts(monkeypatch, run):
    def down(*a, **k):
        raise RuntimeError('quota exceeded')

    monkeypatch.setattr(discovery, 'build', down)
    code, out = run(YOUTUBE + 'youtube_trending_v2.py', FakeMySQL())
    _alerted(code, out, 'youtube_trending_v2')


##### espresso #####

ESPRESSO = 'scheduled_tasks_espresso/espresso_data_import.py'
SHEETS = ('espresso_data', 'espresso_bean', 'espresso_profile')
OLD, NEW = [('old',)], [('1', 'new'), ('2', 'new')]


class FakeSchema:
    """The tables, by name, as MySQL would keep them through the statements the
    import sends. `fail` is text: a statement holding it fails. A table the
    test starts with must never be missing after any statement; `gone` lists
    the ones that were."""

    def __init__(self, **tables):
        self.tables = {name: list(rows) for name, rows in tables.items()}
        self.live = [name for name in self.tables if name in SHEETS]
        self.fail, self.gone = None, []

    def connect(self, **kwargs):
        return _SchemaConn(self)

    def rows(self):
        return {name: self.tables.get(name) for name in SHEETS}

    def working_tables(self):
        return sorted(set(self.tables) - set(SHEETS))


class _SchemaConn:
    def __init__(self, schema):
        self.schema, self.pending, self.found = schema, [], None

    def cursor(self):
        return self

    def execute(self, sql, params=None):
        tables = self.schema.tables
        if self.schema.fail and self.schema.fail in sql:
            raise mysql.connector.DatabaseError('scripted failure')
        if sql.startswith('SELECT COUNT(*) FROM information_schema.tables'):
            self.found = (1 if params[0] in tables else 0,)
        elif sql.startswith('CREATE TABLE '):
            self._refuse(sql.split()[2] in tables, 'already exists')
            tables[sql.split()[2]] = []
        elif sql.startswith('DROP TABLE '):
            self._refuse(sql.split()[2] not in tables, 'unknown table')
            del tables[sql.split()[2]]
        elif sql.startswith('RENAME TABLE '):
            # All of it or none of it.
            renamed = dict(tables)
            for move in sql[len('RENAME TABLE '):].split(', '):
                old, new = move.split(' TO ')
                self._refuse(old not in renamed or new in renamed, 'cannot rename')
                renamed[new] = renamed.pop(old)
            self.schema.tables = renamed
        else:
            assert sql.startswith('INSERT INTO '), sql
            self._refuse(sql.split()[2] not in tables, 'unknown table')
            self.pending.append((sql.split()[2], params))
        self.schema.gone += [t for t in self.schema.live if t not in self.schema.tables]

    def _refuse(self, refused, why):
        if refused:
            raise mysql.connector.ProgrammingError(why)

    def fetchone(self):
        return self.found

    def commit(self):
        for table, row in self.pending:
            self.schema.tables[table].append(row)
        self.pending = []

    def close(self):
        self.pending = []


@pytest.fixture
def sheets(monkeypatch):
    """functions/espresso.py's three sheets, two rows each; a test can replace
    one with an exception."""
    frames = {name: pd.DataFrame({'id': ['1', '2'], 'note': ['new', 'new']}) for name in SHEETS}

    def reads(name):
        def get(credentials, url):
            if isinstance(frames[name], Exception):
                raise frames[name]
            return frames[name]
        return get

    monkeypatch.setitem(sys.modules, 'espresso', types.SimpleNamespace(
        google_sheets_base=lambda creds: 'credentials',
        get_google_sheets_espresso=reads('espresso_data'),
        get_google_sheets_bean=reads('espresso_bean'),
        get_google_sheets_profile=reads('espresso_profile')))
    return frames


def _all_old():
    return FakeSchema(**{name: OLD for name in SHEETS})


def test_every_sheet_replaces_its_table(run, sheets):
    server = _all_old()
    code, out = run(ESPRESSO, server)
    _ok(code, out, 'espresso_data_import')
    assert server.rows() == {name: NEW for name in SHEETS}
    # One RENAME does both moves, so no table is ever missing, and nothing of
    # the script's own is left.
    assert server.gone == [] and server.working_tables() == []


@pytest.mark.parametrize('fail', ['CREATE TABLE temp_{}', 'INSERT INTO temp_{}', 'RENAME TABLE {}', 'the sheet'])
@pytest.mark.parametrize('bad', SHEETS)
def test_one_sheet_failing_costs_only_itself(run, sheets, bad, fail):
    # The bad one keeps yesterday's rows (it used to be swapped for an empty
    # table), the others get theirs, and the alert says which.
    server = _all_old()
    if fail == 'the sheet':
        sheets[bad] = RuntimeError('the sheet is gone')
    else:
        server.fail = fail.format(bad)
    code, out = run(ESPRESSO, server)
    _alerted(code, out, 'espresso_data_import')
    assert server.rows() == {name: OLD if name == bad else NEW for name in SHEETS}
    assert server.gone == []
    [alert] = [line for line in out.splitlines() if line.startswith(alerts.ALERT_TOKEN)]
    assert [name for name in SHEETS if f'{name}: ' in alert] == [bad]


def test_every_failing_sheet_is_named(run, sheets):
    sheets['espresso_data'] = RuntimeError('no such sheet')
    sheets['espresso_profile'] = RuntimeError('quota exceeded')
    server = _all_old()
    code, out = run(ESPRESSO, server)
    _alerted(code, out, 'espresso_data_import')
    [alert] = [line for line in out.splitlines() if line.startswith(alerts.ALERT_TOKEN)]
    assert 'espresso_data: RuntimeError: no such sheet' in alert
    assert 'espresso_profile: RuntimeError: quota exceeded' in alert
    assert server.rows() == {'espresso_data': OLD, 'espresso_bean': NEW, 'espresso_profile': OLD}


def test_tables_left_by_a_failed_run_do_not_block_the_next(run, sheets):
    server = _all_old()
    server.tables.update(temp_espresso_data=[('half',)], espresso_bean_backup=[('older',)])
    code, out = run(ESPRESSO, server)
    _ok(code, out, 'espresso_data_import')
    assert server.rows() == {name: NEW for name in SHEETS}
    assert server.gone == [] and server.working_tables() == []


def test_a_missing_table_is_replaced_before_its_backup_goes(run, sheets):
    # The state a swap cut short between two renames would leave.
    server = FakeSchema(espresso_data=OLD, espresso_profile=OLD, espresso_bean_backup=OLD)
    code, out = run(ESPRESSO, server)
    _ok(code, out, 'espresso_data_import')
    assert server.rows() == {name: NEW for name in SHEETS}
    assert server.working_tables() == []


def test_a_backup_that_is_the_only_copy_outlives_a_failed_run(run, sheets):
    server = FakeSchema(espresso_data=OLD, espresso_profile=OLD, espresso_bean_backup=OLD)
    server.fail = 'RENAME TABLE temp_espresso_bean'
    code, out = run(ESPRESSO, server)
    _alerted(code, out, 'espresso_data_import')
    assert server.tables['espresso_bean_backup'] == OLD
    server.fail = None
    code, out = run(ESPRESSO, server)
    _ok(code, out, 'espresso_data_import')
    assert server.rows() == {name: NEW for name in SHEETS} and server.working_tables() == []


def test_a_database_with_none_of_the_tables_gets_them(run, sheets):
    server = FakeSchema()
    code, out = run(ESPRESSO, server)
    _ok(code, out, 'espresso_data_import')
    assert server.rows() == {name: NEW for name in SHEETS} and server.working_tables() == []


##### Redis daily solves #####

REDIS_SOLVES = 'scheduled_tasks_redis/redis_solves_daily.py'


class FakeRedis:
    """Redis for one run: hashes, expiries and the commands in order. With
    `down` set, every pipeline fails the way an unreachable server does."""

    def __init__(self, down=False):
        self.down, self.hashes, self.expiry, self.commands = down, {}, {}, []

    def client(self, **kwargs):
        self.kwargs = kwargs
        return self

    def pipeline(self):
        return _Pipeline(self)


class _Pipeline:
    def __init__(self, server):
        self.server, self.queued = server, []

    def delete(self, key):
        self.queued.append(('delete', key))

    def hset(self, key, mapping):
        self.queued.append(('hset', key, dict(mapping)))

    def expire(self, key, seconds):
        self.queued.append(('expire', key, seconds))

    def execute(self):
        import redis
        if self.server.down:
            raise redis.exceptions.ConnectionError('Error 11001 connecting to redis.example:6379.')
        for command, key, *rest in self.queued:
            self.server.commands.append(command)
            if command == 'delete':
                self.server.hashes.pop(key, None)
            elif command == 'hset':
                self.server.hashes.setdefault(key, {}).update(rest[0])
            else:
                self.server.expiry[key] = rest[0]


@pytest.fixture
def redis_server(monkeypatch):
    import redis
    server = FakeRedis()
    monkeypatch.setenv('REDIS_HOST', 'redis.example')
    monkeypatch.setenv('REDIS_PORT', '6379')
    monkeypatch.setattr(redis, 'Redis', server.client)
    return server


def test_yesterdays_solves_land_in_redis_for_40_days(monkeypatch, run, redis_server):
    import datetime as dt
    from zoneinfo import ZoneInfo
    # One frozen instant for the script, 30 seconds into a Pacific day, so the
    # run can't straddle midnight. The script's own `from datetime import
    # datetime` picks this up when it runs.
    instant = dt.datetime(2026, 12, 8, 0, 0, 30, tzinfo=ZoneInfo('America/Los_Angeles'))

    class Frozen(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

    monkeypatch.setattr(dt, 'datetime', Frozen)
    mysql = FakeMySQL(lambda sql, params: [('chainle', 120), ('smush', 45)] if 'app_visits' in sql else None)
    redis_server.hashes['solves:2026-12-07'] = {'stale': 9}
    code, out = run(REDIS_SOLVES, mysql)
    _ok(code, out, 'redis_solves_daily')
    # Yesterday, Pacific: midnight to midnight.
    [(_, params)] = mysql.statements('FROM app_visits')
    assert params == ('2026-12-07', '2026-12-08')
    # A rerun rewrites the day rather than adding to it.
    assert redis_server.hashes == {'solves:2026-12-07': {'chainle': 120, 'smush': 45, 'total': 165}}
    assert redis_server.expiry == {'solves:2026-12-07': 40 * 24 * 60 * 60}
    assert 'redis_solves: solves:2026-12-07 total=165 pages=2' in out


def test_redis_down_fails_the_job_loudly(run, redis_server):
    redis_server.down = True
    code, out = run(REDIS_SOLVES, FakeMySQL(lambda sql, params: []))
    _alerted(code, out, 'redis_solves_daily')
