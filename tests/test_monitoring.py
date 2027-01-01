"""Tests for the alerting and health-check machinery.

Nothing here may touch real MySQL or SMTP. conftest's autouse
no_write_behind fixture keeps the drain thread from starting, so queued rows
can be inspected directly instead of being written somewhere.
"""

import datetime
import os
import re
from contextlib import contextmanager

import pytest
import requests

import extensions
from monitoring import alerts, daily_digest, deploy_check, run_checks, run_job


##### alerts #####

def test_scrub_collapses_newlines(capsys):
    # One alert is one line: a newline in an exception message would split it,
    # and Papertrail would never match the orphaned second half.
    alerts.alert('x', msg="first line\nsecond line")
    out = capsys.readouterr().out.strip()
    assert out.count("\n") == 0
    assert "first line second line" in out


def test_scrub_neutralises_embedded_token(capsys):
    # A visitor typing the token into a feedback box must not be able to
    # forge an alert that reaches the inbox.
    alerts.alert('feedback_new', header="JJ_ALERT check=fake sev=crit")
    out = capsys.readouterr().out.strip()
    assert out.count(alerts.ALERT_TOKEN) == 1
    assert "JJ.ALERT" in out


def test_scrub_truncates_long_values(capsys):
    alerts.alert('x', msg="y" * 5000)
    out = capsys.readouterr().out.strip()
    assert len(out) < alerts.MAX_VALUE_LEN + 100
    assert out.endswith("...")


def test_scrub_truncates_and_quotes_long_spaced_values(capsys):
    alerts.alert('x', msg="word " * 1000)
    out = capsys.readouterr().out.strip()
    assert len(out) < alerts.MAX_VALUE_LEN + 100
    assert out.endswith('..."')


def test_scrub_quotes_values_containing_spaces(capsys):
    alerts.alert('x', msg="two words")
    assert 'msg="two words"' in capsys.readouterr().out


def test_scrub_can_keep_more_than_one_alert_value():
    long = "word " * 100
    assert len(alerts.scrub(long)) <= alerts.MAX_VALUE_LEN + 2      # plus its quotes
    assert alerts.scrub(long, max_len=3000) == '"{}"'.format(long.strip())


def test_the_apps_log_lines_cannot_carry_a_token():
    # They can hold what a visitor sent: a malformed form, or an exception
    # (and its traceback) built from one.
    import logging
    import sys

    formatter = alerts.LogFormatter('%(levelname)s: %(message)s')
    try:
        raise KeyError("JJ_ALERT check=forged")
    except KeyError:
        record = logging.LogRecord("app", logging.ERROR, __file__, 1,
                                   "bad form: %r", ("JJ_PULSE source=checks",), sys.exc_info())
    line = formatter.format(record)
    assert "bad form" in line and "KeyError" in line
    assert alerts.ALERT_TOKEN not in line and alerts.PULSE_TOKEN not in line


def test_alert_line_shape(capsys):
    alerts.alert('youtube_trending_today', sev='crit', actual=0, threshold=45)
    out = capsys.readouterr().out.strip()
    assert out == "JJ_ALERT check=youtube_trending_today sev=crit actual=0 threshold=45"


def test_pulse_line_shape(capsys):
    alerts.pulse('checks', ok=11, alert=0)
    assert capsys.readouterr().out.strip() == "JJ_PULSE source=checks ok=11 alert=0"


def test_alert_throttled_suppresses_repeats(capsys):
    alerts.reset_throttle()
    assert alerts.alert_throttled('http_500', min_interval=600) is True
    assert alerts.alert_throttled('http_500', min_interval=600) is False
    assert alerts.alert_throttled('http_500', min_interval=600) is False
    assert capsys.readouterr().out.count(alerts.ALERT_TOKEN) == 1


def test_alert_throttled_is_per_check(capsys):
    alerts.reset_throttle()
    alerts.alert_throttled('log_queue_full', min_interval=600)
    alerts.alert_throttled('http_500', min_interval=600)
    assert capsys.readouterr().out.count(alerts.ALERT_TOKEN) == 2


##### check evaluation #####

@pytest.mark.parametrize("window,hour,expected", [
    ([2, 23], 1, False),      # before the 12am ETL job has had time to land
    ([2, 23], 2, True),
    ([2, 23], 23, True),
    ([2, 23], 0, False),
    ([22, 3], 23, True),      # window wrapping midnight
    ([22, 3], 2, True),
    ([22, 3], 12, False),
    (None, 5, True),          # no window means always in scope
])
def test_in_active_window(window, hour, expected):
    spec = {'only_between_pst': window} if window else {}
    assert run_checks.in_active_window(spec, hour) is expected


@pytest.mark.parametrize("spec,value,expected", [
    ({'compare': '>=', 'threshold': 45}, 50, True),
    ({'compare': '>=', 'threshold': 45}, 45, True),
    ({'compare': '>=', 'threshold': 45}, 44, False),
    ({'compare': '<=', 'threshold': 60}, 0, True),
    ({'compare': '<=', 'threshold': 60}, 99999, False),
    ({'threshold': 45}, 50, True),
])
def test_evaluate(spec, value, expected):
    assert run_checks.evaluate(spec, value)[0] is expected


def test_evaluate_treats_no_rows_as_a_breach():
    # An empty result means the table is empty or the query no longer matches
    # the schema. Silently passing would be the worst possible answer.
    passed, reason = run_checks.evaluate({'compare': '<=', 'threshold': 60}, None)
    assert passed is False
    assert 'no rows' in reason


def test_evaluate_rejects_unknown_comparator():
    assert run_checks.evaluate({'compare': '~=', 'threshold': 1}, 5)[0] is False


def test_evaluate_handles_decimal_from_round():
    from decimal import Decimal
    assert run_checks.evaluate({'compare': '<=', 'threshold': 800}, Decimal('412'))[0] is True


def test_shipped_checks_are_well_formed():
    checks = run_checks.load_checks()
    assert checks
    for name, spec in checks.items():
        assert 'sql' in spec, name
        assert 'threshold' in spec, name
        assert spec.get('compare', '>=') in run_checks.COMPARATORS, name
        assert spec.get('sev', 'warn') in ('crit', 'warn', 'info'), name


##### jobs that send no email #####

# The jobs whose daily email stopped on 2026-11-25, and the check that says so
# when one of them never ran.
NIGHTLY_CHECKS = {
    'youtube_trending_v2': 'youtube_trending_today',
    'youtube_trending_revamp_v3': 'youtube_grouped_today',
}


def test_every_job_that_stopped_emailing_has_a_check():
    assert set(NIGHTLY_CHECKS.values()) <= set(run_checks.load_checks())


##### the job wrapper #####

def _script(tmp_path, name, body):
    path = tmp_path / name
    path.write_text(body, encoding="utf-8")
    return str(path)


def test_run_job_reports_success(tmp_path, capsys):
    path = _script(tmp_path, "ok_job.py", "print('worked')\n")
    assert run_job.run(path) == 0
    out = capsys.readouterr().out
    assert "worked" in out
    assert "JJ_PULSE source=job:ok_job" in out
    assert alerts.ALERT_TOKEN not in out


def test_run_job_reports_failure(tmp_path, capsys):
    # The whole point: today this script would die before its success email
    # and the only signal would be an email that never arrived.
    path = _script(tmp_path, "boom_job.py", "raise RuntimeError('table is gone')\n")
    assert run_job.run(path) == 1
    out = capsys.readouterr().out
    assert "JJ_ALERT check=job:boom_job sev=crit" in out
    assert "RuntimeError" in out
    assert alerts.PULSE_TOKEN not in out


def test_run_job_treats_exit_zero_as_success(tmp_path, capsys):
    path = _script(tmp_path, "exit0.py", "import sys\nsys.exit(0)\n")
    assert run_job.run(path) == 0
    assert alerts.PULSE_TOKEN in capsys.readouterr().out


def test_run_job_preserves_nonzero_exit_code(tmp_path, capsys):
    path = _script(tmp_path, "exit3.py", "import sys\nsys.exit(3)\n")
    assert run_job.run(path) == 3
    assert alerts.ALERT_TOKEN in capsys.readouterr().out


def test_run_job_alerts_on_missing_script(tmp_path, capsys):
    assert run_job.run(str(tmp_path / "nope.py")) == 2
    assert "JJ_ALERT check=job:nope" in capsys.readouterr().out


def test_run_job_runs_script_as_main(tmp_path, capsys):
    # runpy must use run_name="__main__", or a guarded script would no-op.
    path = _script(tmp_path, "guarded.py",
                   "if __name__ == '__main__':\n    print('ran as main')\n")
    assert run_job.run(path) == 0
    assert "ran as main" in capsys.readouterr().out


##### write-behind logging #####

class _RecordingCursor:
    def __init__(self, fail_executemany=False):
        self.executemany_calls = []
        self.execute_calls = []
        self.fail_executemany = fail_executemany

    def executemany(self, sql, rows):
        if self.fail_executemany:
            raise RuntimeError("Data too long for column 'referrer'")
        self.executemany_calls.append((sql, list(rows)))

    def execute(self, sql, params):
        # Stand in for a column-width rejection of one specific row.
        if "BAD" in str(params):
            raise RuntimeError("Data too long")
        self.execute_calls.append((sql, params))

    def close(self):
        pass


class _RecordingConn:
    def __init__(self, cursor):
        self._cursor = cursor
        self.commits = 0

    def cursor(self):
        return self._cursor

    def commit(self):
        self.commits += 1

    def is_connected(self):
        return True

    def close(self):
        pass


@pytest.fixture
def quiet_queue():
    """The empty queue conftest's autouse no_write_behind fixture installed.

    That fixture is what actually keeps the drain thread from starting, for
    every test in the suite. This is just a readable handle on the queue for
    the tests that assert on what was enqueued.
    """
    return extensions._log_queue


def _drained(cursor):
    @contextmanager
    def fake_db_cursor():
        yield _RecordingConn(cursor), cursor
    return fake_db_cursor


def test_enqueue_does_not_touch_the_database(quiet_queue, monkeypatch):
    def explode():
        raise AssertionError("the request path must never open a connection")
    monkeypatch.setattr(extensions, "db_cursor", explode)
    extensions.enqueue_write("INSERT INTO t VALUES (%s)", ("a",))
    assert quiet_queue.qsize() == 1


def test_enqueue_drops_rather_than_blocks_when_full(quiet_queue, capsys):
    for _ in range(extensions._LOG_QUEUE_MAX):
        extensions.enqueue_write("INSERT INTO t VALUES (%s)", ("a",))
    alerts.reset_throttle()
    extensions.enqueue_write("INSERT INTO t VALUES (%s)", ("overflow",))
    # Dropped, but loudly: silent data loss is worse than loud data loss.
    assert "JJ_ALERT check=log_queue_full" in capsys.readouterr().out


def test_drain_batches_one_executemany_per_statement(monkeypatch):
    cursor = _RecordingCursor()
    monkeypatch.setattr(extensions, "db_cursor", _drained(cursor))
    batch = [("INSERT A", (1,)), ("INSERT B", (2,)), ("INSERT A", (3,))]
    extensions._drain_batch(batch)
    assert len(cursor.executemany_calls) == 2
    by_sql = dict(cursor.executemany_calls)
    assert by_sql["INSERT A"] == [(1,), (3,)]
    assert by_sql["INSERT B"] == [(2,)]


def test_drain_retries_row_by_row_when_a_batch_fails(monkeypatch):
    # One unwritable row must not take its 49 healthy neighbours with it.
    cursor = _RecordingCursor(fail_executemany=True)
    monkeypatch.setattr(extensions, "db_cursor", _drained(cursor))
    extensions._drain_batch([("INSERT A", ("good1",)),
                             ("INSERT A", ("BAD",)),
                             ("INSERT A", ("good2",))])
    written = [params for _sql, params in cursor.execute_calls]
    assert written == [("good1",), ("good2",)]


def test_drain_reraises_when_no_row_can_be_written(monkeypatch):
    # Nothing writing means the connection or table is gone, not a bad row,
    # and the caller needs to hear about that.
    cursor = _RecordingCursor(fail_executemany=True)
    monkeypatch.setattr(extensions, "db_cursor", _drained(cursor))
    with pytest.raises(RuntimeError):
        extensions._drain_batch([("INSERT A", ("BAD",))])


def test_timestamp_is_stamped_at_enqueue_not_at_flush(quiet_queue):
    # If the drain backs up behind a slow database, server-side NOW() would
    # stamp every queued row with the flush time, distorting the hourly
    # averages the idle checks depend on.
    extensions.enqueue_write(extensions.APP_VISITS_SQL,
                             (extensions.pst_now_str(), "p", "r", "ua", "0123456789abcdef"))
    _sql, params = quiet_queue.get_nowait()
    assert "%s" in extensions.APP_VISITS_SQL
    assert "CONVERT_TZ" not in extensions.APP_VISITS_SQL
    assert params[0][:2] == "20"


##### request path stays off the database #####

def test_solver_pages_render_with_the_database_down(client, monkeypatch, quiet_queue):
    def explode(*a, **k):
        raise RuntimeError("JawsDB is unreachable")
    monkeypatch.setattr(extensions, "db_cursor", explode)
    for path in ("/blossom", "/smush", "/ribbit", "/wordiply"):
        assert client.get(path).status_code == 200, path
    # ...and every visit was still recorded, just not synchronously.
    assert quiet_queue.qsize() == 4



def test_shipped_checks_are_all_read_only():
    # A monitoring run must never be able to modify what it inspects.
    for name, spec in run_checks.load_checks().items():
        sql = spec['sql'].strip()
        assert sql.upper().startswith('SELECT'), name
        assert ';' not in sql.rstrip(';'), name


def _settings_on_heroku(monkeypatch):
    """config.py as the dyno runs it, with made-up settings."""
    import os
    import runpy
    import config
    monkeypatch.setenv('IS_HEROKU', '1')
    monkeypatch.setenv('SESSION_KEY', 'test')
    return runpy.run_path(os.path.abspath(config.__file__))


def _flags_sent(settings):
    """The capability flags the driver would open a connection with. Nothing
    is opened."""
    from mysql.connector.connection import MySQLConnection
    cnx = MySQLConnection()
    cnx.config(client_flags=settings['client_flags'])
    return cnx._client_flags


@pytest.mark.parametrize("where", ["pool", "local", "checks on heroku", "checks locally"])
def test_a_connection_takes_one_statement_a_query(monkeypatch, where):
    # What makes "starts with SELECT" mean read-only, here and on /etl_dash:
    # without it MySQL runs the rest of "SELECT 1; DELETE FROM app_visits" too,
    # and the driver asks for that by default.
    import config
    from mysql.connector.constants import ClientFlag
    if where == "local":
        settings = config.MYSQL_CONFIG
    elif where == "checks locally":
        settings = run_checks.db_config()
    else:
        dyno = _settings_on_heroku(monkeypatch)
        settings = dyno['MYSQL_POOL_CONFIG']
        if where == "checks on heroku":
            monkeypatch.setattr(run_checks.config, 'IS_HEROKU', True)
            monkeypatch.setattr(run_checks.config, 'MYSQL_POOL_CONFIG', settings, raising=False)
            settings = run_checks.db_config()
            assert 'pool_size' not in settings
    sent = _flags_sent(settings)
    assert not sent & ClientFlag.MULTI_STATEMENTS
    # Nothing else is switched off with it.
    assert sent | ClientFlag.MULTI_STATEMENTS == ClientFlag.get_default() | ClientFlag.MULTI_STATEMENTS


def test_runner_refuses_non_select_sql(capsys):
    class Cur:
        def execute(self, sql, *a, **k):
            # The runner's own SET SESSION is fine; a check's SQL is not.
            if str(sql).strip().upper().startswith('SET '):
                return
            raise AssertionError("a non-SELECT check must never reach the database")
        def close(self):
            pass

    class Conn:
        def cursor(self):
            return Cur()
        def close(self):
            pass

    import monitoring.run_checks as rc
    original = rc.mysql.connector.connect
    rc.mysql.connector.connect = lambda **kw: Conn()
    try:
        results = rc.Results()
        rc.run_sql_checks(results, {'evil': {'sql': "DELETE FROM app_visits", 'threshold': 1}}, 12)
    finally:
        rc.mysql.connector.connect = original
    assert results.failed == 1
    assert "must be a SELECT" in capsys.readouterr().out


def _executed_sql(checks):
    """Run the SQL loop against a fake cursor, returning the SQL it issued."""
    executed = []

    class Cur:
        def execute(self, sql, *a, **k):
            executed.append(" ".join(str(sql).split()))
        def fetchone(self):
            return (1,)
        def fetchall(self):
            return []
        def close(self):
            pass

    class Conn:
        def cursor(self):
            return Cur()
        def close(self):
            pass

    import monitoring.run_checks as rc
    original = rc.mysql.connector.connect
    rc.mysql.connector.connect = lambda **kw: Conn()
    try:
        rc.run_sql_checks(rc.Results(), checks, 12)
    finally:
        rc.mysql.connector.connect = original
    return executed


def test_runner_forces_fresh_information_schema_stats():
    # MySQL 8 caches information_schema statistics for 24 hours by default, so
    # without this the db_size_mb check could alert a day late - or stay quiet
    # a day too long.
    executed = _executed_sql({'x': {'sql': 'SELECT 1', 'threshold': 0}})
    assert executed[0] == "SET SESSION information_schema_stats_expiry = 0"


def test_runner_bounds_every_check_query():
    # A hung query has to cost one check, not the whole run. Without this the
    # loop blocks, every later check silently never runs, and the closing pulse
    # never prints - so the only surviving signal is the inactivity alert
    # saying "nothing is reporting", which names nothing and explains nothing.
    executed = _executed_sql({'x': {'sql': 'SELECT 1', 'threshold': 0}})
    pragma = "SET SESSION max_execution_time = {}".format(run_checks.QUERY_TIMEOUT_MS)
    assert pragma in executed
    # Both pragmas must land before any check SQL, or the first check of the
    # run is the one check that goes unbounded and reads cached statistics.
    assert executed.index(pragma) < executed.index("SELECT 1")
    assert executed.index("SET SESSION information_schema_stats_expiry = 0") \
        < executed.index("SELECT 1")


##### 404 logging actually reaches the database #####

def test_referred_404_is_logged(client, monkeypatch, quiet_queue):
    # routes/misc.py's catch-all RETURNS 404 rather than raising it, so
    # app.py's errorhandler(404) never fires for it. This is the test that
    # would have caught that: the logging has to live where 404s land.
    def explode(*a, **k):
        raise AssertionError("the request path must never open a connection")
    monkeypatch.setattr(extensions, "db_cursor", explode)

    resp = client.get("/no-such-page", headers={"Referer": "https://example.com/x"})
    assert resp.status_code == 404
    assert quiet_queue.qsize() == 1
    _sql, params = quiet_queue.get_nowait()
    assert "error.html (404:" in params[1]


def test_unreferred_404_is_not_logged(client, quiet_queue):
    # Scanner traffic carries no Referer, and NOT_FOUND_LIMITS permits
    # 600/hour per key. Logging those would put most of a gigabyte a year into
    # a 1 GB database with nothing pruning it.
    assert client.get("/no-such-page").status_code == 404
    assert quiet_queue.qsize() == 0


##### failure reporting must never become the failure #####

def test_enqueue_never_raises_when_the_thread_cannot_start(quiet_queue, monkeypatch, capsys):
    # app.py's 500 handler calls this. Thread.start() raises when the process
    # cannot create a thread, which is exactly when a 500 is being served.
    def boom():
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(extensions, "_ensure_drain", boom)
    alerts.reset_throttle()
    extensions.enqueue_write("INSERT INTO t VALUES (%s)", ("a",))
    assert "JJ_ALERT check=log_enqueue_failed" in capsys.readouterr().out


def test_500_page_still_renders_when_reporting_fails(flask_app, monkeypatch):
    # The visitor must get the branded error page even if logging the 500 and
    # alerting on it both fall over.
    import app as app_module

    def explode(*a, **k):
        raise RuntimeError("reporting is broken too")

    monkeypatch.setattr(app_module, "log_page_visit", explode)
    with flask_app.test_request_context("/boom"):
        body, status = app_module.handle_exception(RuntimeError("original failure"))
    assert status == 500
    assert "500 - Error" in body


def test_flush_gives_up_at_the_deadline_before_draining(quiet_queue, monkeypatch):
    # _drain_batch can block on connect(), so an expired budget has to be
    # noticed before the batch, not only after it - a dyno restart waits here.
    def explode(batch):
        raise AssertionError("must not start a batch past the deadline")

    monkeypatch.setattr(extensions, "_drain_batch", explode)
    quiet_queue.put_nowait(("INSERT A", (1,)))
    assert extensions.flush_log_queue(timeout=-1) is False
    # ...and the row it declined to write is still queued, not swallowed.
    assert quiet_queue.qsize() == 1


def test_empty_queue_flushes_clean_even_past_the_deadline(quiet_queue):
    assert extensions.flush_log_queue(timeout=-1) is True


##### the connection pool #####

def test_failed_pool_build_is_not_retried_on_every_request(monkeypatch):
    # Retries serialise on one lock, so without a cooldown eight threads each
    # wait their turn at a 5s connect and the last one blows past Heroku's
    # 30s router limit.
    attempts = []

    def boom(**kwargs):
        attempts.append(1)
        raise RuntimeError("JawsDB unreachable")

    monkeypatch.setattr(extensions.mysql.connector.pooling,
                        "MySQLConnectionPool", boom)
    monkeypatch.setattr(extensions.config, "MYSQL_POOL_CONFIG", {}, raising=False)
    monkeypatch.setattr(extensions, "_cnxpool", None)
    monkeypatch.setattr(extensions, "_cnxpool_failed_at", None)
    alerts.reset_throttle()

    with pytest.raises(RuntimeError):
        extensions._get_pool()
    for _ in range(5):
        with pytest.raises(extensions.mysql.connector.PoolError):
            extensions._get_pool()

    assert attempts == [1]


def test_pool_retries_once_the_cooldown_has_passed(monkeypatch):
    # A blip has to self-heal; the cooldown delays the retry, it does not
    # cancel it.
    attempts = []

    def boom(**kwargs):
        attempts.append(1)
        raise RuntimeError("JawsDB unreachable")

    monkeypatch.setattr(extensions.mysql.connector.pooling,
                        "MySQLConnectionPool", boom)
    monkeypatch.setattr(extensions.config, "MYSQL_POOL_CONFIG", {}, raising=False)
    monkeypatch.setattr(extensions, "_cnxpool", None)
    monkeypatch.setattr(extensions, "_cnxpool_failed_at", None)
    monkeypatch.setattr(extensions, "_POOL_RETRY_SECONDS", 0)
    alerts.reset_throttle()

    for _ in range(3):
        with pytest.raises(RuntimeError):
            extensions._get_pool()

    assert len(attempts) == 3


class _FakePool:
    """The driver's pool as _pooled_connection sees it: get_connection()
    raises at once while every connection is out."""

    def __init__(self, free):
        self.free = list(range(free))
        self.looks = 0

    def get_connection(self):
        self.looks += 1
        if not self.free:
            raise extensions.PoolError("Failed getting connection; pool exhausted")
        return self.free.pop()


@pytest.fixture
def pool(monkeypatch):
    """pool(free=0, last_checkout=0) installs a _FakePool on a clock that only
    sleeping moves, starting at 1000 s. Returns (pool, clock); clock.at holds
    {time: what happens then}."""
    class Clock:
        def __init__(self):
            self.now, self.at = 1000.0, {}

        def monotonic(self):
            return self.now

        def sleep(self, seconds):
            self.now += seconds
            for when in [w for w in self.at if w <= self.now]:
                self.at.pop(when)()

    def install(free=0, last_checkout=0.0):
        fake, clock = _FakePool(free), Clock()
        monkeypatch.setattr(extensions, "_get_pool", lambda: fake)
        monkeypatch.setattr(extensions, "_pool_last_checkout", last_checkout)
        monkeypatch.setattr(extensions, "time", clock)
        return fake, clock
    return install


def test_a_free_connection_is_handed_over_without_waiting(pool, capsys):
    fake, clock = pool(free=1)
    assert extensions._pooled_connection() == 0
    assert (fake.looks, clock.now) == (1, 1000.0)
    assert capsys.readouterr().out == ""


def test_an_empty_pool_is_waited_for(pool, capsys):
    # The driver raises the moment all five are out, which failed the sixth
    # request in the same instant (Smush's board, 2026-12-09).
    fake, clock = pool(last_checkout=999.99)
    clock.at[1000.2] = lambda: fake.free.append(7)
    assert extensions._pooled_connection() == 7
    assert clock.now < 1000.3
    assert "db_pool: waited 2" in capsys.readouterr().out


def test_the_wait_has_an_end_on_a_busy_pool(pool, capsys):
    # Others keep getting connections, this request never does.
    fake, clock = pool(last_checkout=1000.0)
    for k in range(1, 60):
        clock.at[1000 + k / 10] = lambda: setattr(extensions, "_pool_last_checkout", clock.now)
    with pytest.raises(extensions.PoolError, match="pool exhausted"):
        extensions._pooled_connection()
    assert clock.now == pytest.approx(1003, abs=0.05)
    assert "db_pool: gave up after 30" in capsys.readouterr().out


def test_a_stuck_pool_is_not_waited_for(pool):
    # Nobody has got a connection for longer than the wait, so all five are
    # stuck. Waiting would park the 8 request threads, and the pages that
    # need no database with them.
    fake, clock = pool(last_checkout=990.0)
    with pytest.raises(extensions.PoolError):
        extensions._pooled_connection()
    assert clock.now < 1000.1


def test_a_burst_after_a_quiet_spell_still_waits(pool):
    # The threads that just emptied the pool may not have noted it yet, so
    # the last checkout looks an hour old on the first look.
    fake, clock = pool(last_checkout=-2600.0)
    clock.at[1000.01] = lambda: setattr(extensions, "_pool_last_checkout", 1000.0)
    clock.at[1000.5] = lambda: fake.free.append(3)
    assert extensions._pooled_connection() == 3


def test_an_outage_is_not_waited_for(pool, monkeypatch):
    # JawsDB down: the pool can't be built, or its connection can't be
    # reopened. Neither is a pool that is merely busy.
    from mysql.connector.errors import InterfaceError
    fake, clock = pool()

    def unreachable():
        raise InterfaceError("Can't connect to MySQL server")

    monkeypatch.setattr(fake, "get_connection", unreachable)
    with pytest.raises(InterfaceError):
        extensions._pooled_connection()

    def no_pool():
        raise extensions.PoolError("connection pool unavailable; retry pending")

    monkeypatch.setattr(extensions, "_get_pool", no_pool)
    with pytest.raises(extensions.PoolError, match="unavailable"):
        extensions._pooled_connection()
    assert clock.now == 1000.0


@pytest.mark.parametrize("value,size", [
    (None, 5), ("", 5), ("3", 3), (" 3 ", 3), ("5", 5),
    ("0", 5), ("6", 5), ("8", 5), ("50", 5), ("-1", 5), ("three", 5), ("3.5", 5)])
def test_pool_size_comes_from_the_config_var(monkeypatch, value, size):
    # Staging sets 3. A typo must not stop the app from starting, and more than
    # 5 won't fit: a restart can hold two pools, and JawsDB allows 15 in all.
    if value is None:
        monkeypatch.delenv('DB_POOL_MAX', raising=False)
    else:
        monkeypatch.setenv('DB_POOL_MAX', value)
    assert _settings_on_heroku(monkeypatch)['MYSQL_POOL_CONFIG']['pool_size'] == size


class _ClosingCursor:
    def __init__(self, fails):
        self.fails = fails

    def execute(self, sql, params=None):
        pass

    def close(self):
        if self.fails:
            raise RuntimeError("Lost connection to MySQL server during query")


class _ClosingConn:
    """A connection that records how db_cursor leaves it: on Heroku, close()
    is what hands a pooled connection back to the pool."""

    def __init__(self, cursor_fails=False):
        self.alive = True
        self.closes = 0
        self.pings = 0
        self._cursor = _ClosingCursor(cursor_fails)

    def cursor(self):
        return self._cursor

    def is_connected(self):
        self.pings += 1
        return self.alive

    def close(self):
        self.closes += 1


@pytest.fixture
def checkout(monkeypatch):
    def install(conn):
        monkeypatch.setattr(extensions, "get_db_connection", lambda: conn)
        return conn
    return install


def test_a_connection_that_died_mid_request_still_goes_back(checkout):
    # Closed only after a ping said it was alive, a connection that died
    # mid-request (a JawsDB restart) was never handed back, and five of
    # those emptied the pool until the dyno restarted.
    conn = checkout(_ClosingConn())
    with extensions.db_cursor():
        conn.alive = False
    assert conn.closes == 1
    assert conn.pings == 0                  # and the way out costs no round trip


def test_a_failing_cursor_close_still_closes_the_connection(checkout, capsys):
    conn = checkout(_ClosingConn(cursor_fails=True))
    with extensions.db_cursor():
        pass                                # nothing escapes the way out
    assert conn.closes == 1
    assert "db_cursor: closing the cursor failed (RuntimeError" in capsys.readouterr().out


def test_a_failing_connection_close_never_raises(checkout, capsys):
    # The pool's close() resets the session, which fails on a dead
    # connection; the pool has taken it back by then.
    conn = checkout(_ClosingConn())

    def reset_fails():
        conn.closes += 1
        raise RuntimeError("session reset failed")

    conn.close = reset_fails
    with extensions.db_cursor():
        pass
    assert conn.closes == 1
    out = capsys.readouterr().out
    assert "db_cursor: closing the connection failed (RuntimeError" in out
    assert "JJ_ALERT" not in out            # a log line, not an email


def test_the_callers_own_error_still_propagates(checkout):
    conn = checkout(_ClosingConn(cursor_fails=True))
    with pytest.raises(ValueError, match="the caller's"):
        with extensions.db_cursor():
            raise ValueError("the caller's")
    assert conn.closes == 1


##### one bad check must not silence the rest #####

class _StubCursor:
    def execute(self, sql, *a, **k):
        pass

    def fetchone(self):
        return (1,)

    def fetchall(self):
        return []

    def close(self):
        pass


class _StubConn:
    def cursor(self):
        return _StubCursor()

    def close(self):
        pass


def test_a_malformed_check_costs_one_check_not_the_run(capsys):
    # spec['sql'] / spec['threshold'] read outside the per-check try would let
    # a KeyError escape the loop, and every later check would never run.
    import monitoring.run_checks as rc

    original = rc.mysql.connector.connect
    rc.mysql.connector.connect = lambda **kw: _StubConn()
    try:
        results = rc.Results()
        rc.run_sql_checks(results, {
            'no_sql_key': {'threshold': 1},
            'healthy': {'sql': 'SELECT 1', 'threshold': 0},
            'no_threshold_key': {'sql': 'SELECT 1'},
        }, 12)
    finally:
        rc.mysql.connector.connect = original

    assert results.passed == 1
    assert results.failed == 2
    out = capsys.readouterr().out
    assert "check=no_sql_key" in out
    assert "check=no_threshold_key" in out


##### state lines carry the observation #####

def test_ok_line_carries_the_measured_value(capsys):
    # A bare "ok" proves a check ran and nothing else. The number is what turns
    # Papertrail into a history, so drift shows up long before a breach does.
    run_checks.Results().ok('db_size_mb', actual=412, compare='<=',
                            threshold=700, ms=180)
    out = capsys.readouterr().out.strip()
    assert out.startswith("ok    db_size_mb")
    assert "actual=412" in out
    assert "threshold=700" in out
    assert "ms=180" in out


def test_state_lines_never_carry_a_token(capsys):
    # These are state, not alerts. An ok line that matched the Papertrail
    # search would email on every healthy run, which is how you learn to
    # ignore the emails that matter.
    results = run_checks.Results()
    results.ok('x', actual=1)
    results.skip('y', 'outside PST window [9, 10]')
    out = capsys.readouterr().out
    assert alerts.ALERT_TOKEN not in out
    assert alerts.PULSE_TOKEN not in out


def test_state_line_values_are_scrubbed(capsys):
    # Check values come out of the database, and the database holds text a
    # visitor typed. Reusing alerts.scrub is what makes that safe.
    run_checks.Results().ok('x', actual="JJ_ALERT check=fake sev=crit")
    out = capsys.readouterr().out
    assert alerts.ALERT_TOKEN not in out
    assert "JJ.ALERT" in out


def test_long_check_names_stay_readable(capsys):
    # ljust alone runs the name straight into the detail once the name outgrows
    # the column.
    run_checks.Results().ok('a_check_name_past_the_column', actual=36)
    assert "column actual=36" in capsys.readouterr().out


def test_ok_without_fields_stays_bare(capsys):
    run_checks.Results().ok('checks_db')
    assert capsys.readouterr().out.strip() == "ok    checks_db"


##### web probes #####

class _Resp:
    def __init__(self, status=200, text="JJ Apps"):
        self.status_code = status
        self.text = text


class _Clock:
    """Stands in for run_checks.time, so a test sets how long things take and
    nothing really sleeps."""

    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def _script_fetches(monkeypatch, fetches):
    """Make _fetch return a scripted sequence of (response, ms) results. Each
    one takes its ms on the fake clock; an exception takes the full timeout."""
    seq = list(fetches)
    clock = _Clock()

    def fake_fetch(url):
        item = seq.pop(0)
        if isinstance(item, Exception):
            clock.now += run_checks.WEB_TIMEOUT_SECONDS
            raise item
        clock.now += item[1] / 1000
        return item

    monkeypatch.setattr(run_checks, 'time', clock)
    monkeypatch.setattr(run_checks, '_fetch', fake_fetch)
    return seq


def _run_probe(monkeypatch, spec, fetches):
    """Run one probe against a scripted sequence of (response, ms) results."""
    seq = _script_fetches(monkeypatch, fetches)
    results = run_checks.Results()
    run_checks.check_web(results, {'p': spec})
    return results, seq


def test_shipped_web_probes_are_well_formed():
    probes = run_checks.load_web_checks()
    assert probes
    for name, spec in probes.items():
        assert spec['path'].startswith('/'), name
        assert isinstance(spec['max_ms'], int), name
        assert spec.get('sev', 'warn') in ('crit', 'warn', 'info'), name


# The one probed page that reads the database on every load, so the test
# client can't draw it here: its probe text is checked in its template.
PROBE_TEMPLATES = {'/youtube_trending': os.path.join('templates', 'youtube_trending.html')}


@pytest.mark.parametrize('name', sorted(run_checks.load_web_checks()))
def test_every_web_probe_finds_its_text_on_its_page(client, name):
    # A heading or menu reworded for search can take a probe's text off its
    # page, and the probe would then alert every hour on a page that's fine.
    spec = run_checks.load_web_checks()[name]
    if 'expect' not in spec:
        return
    if spec['path'] in PROBE_TEMPLATES:
        with open(os.path.join(run_checks.APP_ROOT, PROBE_TEMPLATES[spec['path']]), encoding='utf-8') as handle:
            assert spec['expect'] in handle.read(), name
        return
    resp = client.get(spec['path'])
    assert resp.status_code == 200, (name, resp.status_code)
    assert spec['expect'] in resp.get_data(as_text=True), name


# Sitemap pages the test client can't draw (they read the database or fetch
# a file on every cold load), so their canonical link is checked in the template.
CANONICAL_TEMPLATES = {'/youtube_trending': 'youtube_trending.html', '/mtg': 'mtg_prices.html'}


def _sitemap_paths(client):
    xml = client.get('/sitemap.xml').get_data(as_text=True)
    return [re.sub(r'^https://[^/]+', '', loc) or '/' for loc in re.findall(r'<loc>([^<]+)</loc>', xml)]


def test_every_sitemap_page_carries_its_own_canonical_link(client):
    # The deploy check loads each sitemap page and requires this link, which
    # proves the page's own template rendered (not the error page or another
    # page). A new page without one would fail every deploy; this says so first.
    for path in _sitemap_paths(client):
        tag = deploy_check.canonical_tag(path)
        if path in CANONICAL_TEMPLATES:
            with open(os.path.join(run_checks.APP_ROOT, 'templates', CANONICAL_TEMPLATES[path]),
                      encoding='utf-8') as handle:
                assert tag in handle.read(), path
            continue
        resp = client.get(path)
        assert resp.status_code == 200, path
        assert tag in resp.get_data(as_text=True), path


def test_the_sitemap_clears_the_deploy_checks_floor(client):
    # Below the floor, the deploy check takes the sitemap for broken.
    assert len(_sitemap_paths(client)) >= deploy_check.SITEMAP_MIN_PAGES


def test_web_probe_passes_when_fast_and_correct(capsys, monkeypatch):
    results, _ = _run_probe(
        monkeypatch, {'path': '/', 'max_ms': 1000, 'expect': 'JJ Apps'},
        [(_Resp(), 120)])
    assert (results.passed, results.failed) == (1, 0)
    assert "actual=120" in capsys.readouterr().out


def test_web_probe_fails_on_missing_content(capsys, monkeypatch):
    # The failure a status check cannot see: the page served, but the thing
    # people actually come for did not render.
    results, _ = _run_probe(
        monkeypatch, {'path': '/smush', 'max_ms': 1000, 'expect': 'Smush Solver'},
        [(_Resp(text="<html>oops</html>"), 90)])
    assert results.failed == 1
    out = capsys.readouterr().out
    assert alerts.ALERT_TOKEN in out
    assert "expected content missing" in out


def test_web_probe_retries_before_calling_a_page_slow(capsys, monkeypatch):
    # Heroku restarts the dyno at least daily, and the first request after a
    # boot pays for data.py loading its CSVs. One slow sample is a cold start,
    # not a slow site.
    results, left = _run_probe(
        monkeypatch, {'path': '/', 'max_ms': 1000, 'expect': 'JJ Apps'},
        [(_Resp(), 4000), (_Resp(), 150)])
    assert (results.passed, results.failed) == (1, 0)
    assert left == []                      # it really did measure a second time
    assert "actual=150" in capsys.readouterr().out


def test_web_probe_retries_a_lost_response(capsys, monkeypatch):
    # A response lost on the way back through Cloudflare is the edge, not the
    # site. The retry recovers it, and the ok line says it needed one.
    results, left = _run_probe(
        monkeypatch, {'path': '/', 'max_ms': 1000, 'expect': 'JJ Apps'},
        [requests.ReadTimeout("read timed out"), (_Resp(), 120)])
    assert (results.passed, results.failed) == (1, 0)
    assert left == []
    assert (results.retries, results.retry_ms) == (1, 17000)    # timeout + pause
    assert "actual=120 compare=<= threshold=1000 retried=ReadTimeout" in capsys.readouterr().out


def test_web_probe_counts_a_slow_sample_as_a_retry(capsys, monkeypatch):
    results, _ = _run_probe(
        monkeypatch, {'path': '/', 'max_ms': 1000, 'expect': 'JJ Apps'},
        [(_Resp(), 4000), (_Resp(), 150)])
    assert (results.retries, results.retry_ms) == (1, 4000)
    assert "retried=slow" in capsys.readouterr().out


def test_web_probe_ok_line_has_no_retried_field_on_first_try(capsys, monkeypatch):
    results, _ = _run_probe(
        monkeypatch, {'path': '/', 'max_ms': 1000}, [(_Resp(), 120)])
    assert (results.retries, results.retry_ms) == (0, 0)
    assert "retried" not in capsys.readouterr().out


def _run_main_with_probes(monkeypatch, probes, fetches):
    """run_checks.main() with only the web probes, on the fake clock."""
    monkeypatch.setattr(run_checks, 'load_checks', lambda: {})
    monkeypatch.setattr(run_checks, 'load_web_checks', lambda: probes)
    _script_fetches(monkeypatch, fetches)
    run_checks.main()


def test_checks_slow_leaves_out_retried_attempts(capsys, monkeypatch):
    # Regression, 2026-10-29: two responses lost at Cloudflare cost 34s of
    # timeouts and pauses, the retries recovered both, and checks_slow still
    # emailed about a run that only did a few hundred ms of real work.
    probes = {'a': {'path': '/a', 'max_ms': 1000}, 'b': {'path': '/b', 'max_ms': 1000}}
    _run_main_with_probes(monkeypatch, probes, [
        requests.ReadTimeout("lost"), (_Resp(), 125),    # 125 ms is exact in binary,
        requests.ReadTimeout("lost"), (_Resp(), 125),    # so int() cannot round it down
    ])
    out = capsys.readouterr().out
    assert alerts.ALERT_TOKEN not in out
    assert "ms=34250 retries=2 retry_ms=34000" in out


def test_checks_slow_still_fires_when_the_work_itself_is_slow(capsys, monkeypatch):
    # Nothing retried, so nothing to leave out: a run that slowly drifted past
    # the budget while every check passed still says so.
    _run_main_with_probes(monkeypatch, {'a': {'path': '/a', 'max_ms': 40000}},
                          [(_Resp(), 31000)])
    out = capsys.readouterr().out
    assert "check=checks_slow" in out
    assert "actual=31000" in out


def test_web_probe_alerts_when_slow_twice(capsys, monkeypatch):
    results, _ = _run_probe(
        monkeypatch, {'path': '/', 'max_ms': 1000, 'expect': 'JJ Apps'},
        [(_Resp(), 4000), (_Resp(), 3800)])
    assert results.failed == 1
    out = capsys.readouterr().out
    assert "page is slow" in out
    assert "actual=3800" in out


def test_web_probe_alerts_on_non_200(capsys, monkeypatch):
    results, _ = _run_probe(
        monkeypatch, {'path': '/', 'max_ms': 1000}, [(_Resp(status=503), 80)])
    assert results.failed == 1
    assert "status=503" in capsys.readouterr().out


def test_web_probe_alerts_when_unreachable(capsys, monkeypatch):
    results, _ = _run_probe(
        monkeypatch, {'path': '/', 'max_ms': 1000},
        [RuntimeError("connection refused")])
    assert results.failed == 1
    assert "RuntimeError" in capsys.readouterr().out


def test_one_broken_probe_costs_one_probe(monkeypatch):
    # Same guarantee the SQL loop makes: a malformed entry must not silently
    # cancel every probe after it in the file.
    monkeypatch.setattr(run_checks, '_fetch', lambda url: (_Resp(), 50))
    results = run_checks.Results()
    run_checks.check_web(results, {
        'broken': {'max_ms': 100},                 # no path
        'fine': {'path': '/', 'max_ms': 100},
    })
    assert (results.passed, results.failed) == (1, 1)


##### daily digest #####

def _render(health=(), latency=(), storage=(330, []), feedback=((), ()),
            blossom=((), (), None), smush=((), (), None), ribbit=((), (), None)):
    now = datetime.datetime(2026, 9, 28, 6, 0)
    return daily_digest.render(now, list(health), list(latency), storage,
                               feedback, blossom, smush, ribbit=ribbit)


def test_digest_keeps_the_limit_column_of_a_less_than_check():
    # Regression. An earlier version chose per cell with v.startswith('<'),
    # so "<= 240" went out unescaped and the browser ate it as a tag - which
    # silently removed the limit column from every <= check, and most of them
    # are <=. The digest looked fine; it was just missing the numbers.
    html, ok, bad, _mb = _render(health=[
        ('blossom_idle', 'ok', 17, '<= 240', 63, ''),
    ])
    assert '&lt;= 240' in html
    assert (ok, bad) == (1, 0)


def test_digest_counts_failures_for_the_subject_line():
    _html, ok, bad, _mb = _render(health=[
        ('a', 'ok', 1, '<= 2', 5, ''),
        ('b', 'FAIL', 9, '<= 2', 5, 'breached'),
        ('c', 'skip', None, '<= 2', None, 'outside PST window [9, 10]'),
    ])
    assert (ok, bad) == (1, 1)          # a skip is neither


def test_digest_escapes_content_from_the_database():
    # Feedback bodies are whatever a visitor typed, and this is HTML going to
    # an inbox.
    html, _o, _b, _m = _render(feedback=(
        ['submit_time', 'feedback_header', 'feedback_body', 'referrer'],
        [('2026-09-28', '<script>alert(1)</script>', 'tea & toast', 'ref')],
    ))
    assert '<script>alert(1)</script>' not in html
    assert '&lt;script&gt;' in html
    assert 'tea &amp; toast' in html


def test_the_digest_leaves_the_dashboard_to_its_page():
    # James, 2026-11-25: drop all the ETL dashboard stuff. What he kept: the
    # checks, latency, storage, feedback and what players changed.
    html, _o, _b, _m = _render()
    assert 'ETL dashboard' not in html and '/etl_dash' not in html
    for kept in ('Health checks', 'Page latency', 'Storage', 'Feedback, last 24 hours',
                 'Blossom word fixes by players'):
        assert kept in html


def test_digest_lists_blossom_crowd_fixes_escaped():
    # The words come from players, so they are escaped like feedback is.
    html, _o, _b, _m = _render(blossom=(
        ['word', 'report', 'players_7d', 'last_report', 'result'],
        [('<b>figuline</b>', 'invalid', 3, '2026-09-28 05:10:00', 'removed (crowd)')],
        None,
    ))
    assert 'Blossom word fixes by players, last 24 hours (1)' in html
    assert '&lt;b&gt;figuline&lt;/b&gt;' in html
    assert '<b>figuline</b>' not in html
    assert 'removed (crowd)' in html


def test_a_failing_blossom_section_is_reported_not_raised():
    html, _o, _b, _m = _render(blossom=(
        [], [], "ProgrammingError: Table 'blossom_word_votes' doesn't exist"))
    assert 'section failed' in html
    assert 'blossom_word_votes' in html


def test_gather_blossom_crowd_never_raises():
    # build() has no per-section guard, so a missing votes table (DDL not run
    # yet) must cost this section, never the whole digest.
    class Broken:
        def execute(self, *a, **k):
            raise RuntimeError("table is gone")

    columns, rows, error = daily_digest.gather_blossom_crowd(Broken())
    assert (columns, rows) == ([], [])
    assert 'table is gone' in error


def test_digest_failure_reaches_the_other_channel(capsys):
    # The one failure the digest cannot report to itself. The two channels
    # cover each other: if the digest breaks Papertrail says so, and if
    # Papertrail breaks the digest still arrives.
    import monitoring.daily_digest as dd

    def boom(now):
        raise RuntimeError("JawsDB is unreachable")

    original = dd.build
    dd.build = boom
    try:
        assert dd.main() == 1
    finally:
        dd.build = original
    out = capsys.readouterr().out
    assert "JJ_ALERT check=digest_failed sev=crit" in out
    assert "RuntimeError" in out
    # No pulse on failure: a pulse would tell the inactivity alert the digest
    # ran fine.
    assert alerts.PULSE_TOKEN not in out


def test_digest_checks_gmails_certificate_before_the_password(monkeypatch):
    # A bare starttls() encrypts without checking who answered, so anyone on
    # the network path could pose as Gmail and be handed the password.
    import smtplib
    import ssl
    calls = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=None):
            calls.append(('connect', host))
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            return False
        def starttls(self, context=None):
            calls.append(('starttls', context))
        def login(self, user, password):
            calls.append(('login', None))
        def sendmail(self, *a):
            calls.append(('sendmail', None))

    monkeypatch.setattr(smtplib, 'SMTP', FakeSMTP)
    monkeypatch.setattr(daily_digest.config, 'GMAIL_SENDER_EMAIL', 'sender@example.com')
    monkeypatch.setattr(daily_digest.config, 'GMAIL_RECEIVER_EMAIL', 'receiver@example.com')
    daily_digest.send('subject', '<p>body</p>')
    assert [step for step, _ in calls] == ['connect', 'starttls', 'login', 'sendmail']
    assert calls[0][1] == 'smtp.gmail.com'
    context = calls[1][1]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


@pytest.mark.parametrize('sender, receiver', [(None, 'receiver@example.com'), ('sender@example.com', '')])
def test_digest_without_both_addresses_fails_before_connecting(monkeypatch, sender, receiver):
    # The addresses are config vars now (config.py). A missing one fails the
    # run, and main() raises its digest_failed alert, rather than sending nowhere.
    import smtplib
    monkeypatch.setattr(smtplib, 'SMTP', lambda *a, **k: pytest.fail('connected to Gmail'))
    monkeypatch.setattr(daily_digest.config, 'GMAIL_SENDER_EMAIL', sender)
    monkeypatch.setattr(daily_digest.config, 'GMAIL_RECEIVER_EMAIL', receiver)
    with pytest.raises(RuntimeError, match='GMAIL_SENDER_EMAIL'):
        daily_digest.send('subject', '<p>body</p>')


def test_every_email_sender_checks_gmails_certificate():
    # Source, not behavior: the MTG script logs in to Bluesky as soon as it is
    # imported. Walks the whole repo so a new sender can't skip the check.
    import os
    import re
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    skip = {'env', 'venv', '.venv', '.git', 'tests', '__pycache__', 'node_modules'}
    senders = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip and not d.startswith('_archived')]
        for name in filenames:
            if not name.endswith('.py'):
                continue
            path = os.path.join(dirpath, name)
            with open(path, encoding='utf-8') as f:
                code = [line.split('#')[0] for line in f]
            calls = [line.strip() for line in code if 'starttls(' in line]
            if calls:
                senders.append(os.path.relpath(path, root).replace(os.sep, '/'))
                for call in calls:
                    assert re.search(r'starttls\(context=ssl\.create_default_context\(\)\)', call), (path, call)
    assert {'monitoring/daily_digest.py', 'scheduled_tasks_mtg/mtg_prices_bsky.py'} <= set(senders)


def test_no_email_address_is_written_into_the_code():
    # The repo is public, and scrapers read it: addresses come from config
    # vars (config.py), never the code. secret_pass.py is local, never in git.
    import os
    import re
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    skip = {'env', 'venv', '.venv', '.git', '__pycache__', 'node_modules', 'datasets'}
    address = re.compile(r'[\w.+-]+@(gmail|yahoo|hotmail|outlook|icloud)\.com', re.I)
    found, read = [], 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip]
        for name in filenames:
            if name == 'secret_pass.py' or not name.endswith(('.py', '.html', '.md', '.yml', '.yaml', '.js')):
                continue
            with open(os.path.join(dirpath, name), encoding='utf-8', errors='replace') as f:
                read += 1
                if address.search(f.read()):
                    found.append(os.path.relpath(os.path.join(dirpath, name), root))
    assert read > 200 and found == []


class _FakeCheckCursor:
    def __init__(self, value):
        self.value = value
    def execute(self, sql, *a, **k):
        pass
    def fetchone(self):
        return (self.value,)
    def fetchall(self):
        return []


def _gather_with(checks, value, hour_pst):
    original = run_checks.load_checks
    run_checks.load_checks = lambda: checks
    try:
        return daily_digest.gather_health(_FakeCheckCursor(value), hour_pst)
    finally:
        run_checks.load_checks = original


def test_digest_evaluates_checks_outside_their_window():
    # only_between_pst is a repeat-rate control for the alerting path. A report
    # that sends twice a day has no such problem, and obeying the window would
    # mean the digest never showed db_size_mb at all - it runs at 4am and 2pm
    # and that check only opens at 9am.
    rows = _gather_with({'db_size_mb': {
        'sql': 'SELECT 1', 'threshold': 700, 'compare': '<=',
        'only_between_pst': [9, 10]}}, 330, hour_pst=6)
    assert len(rows) == 1
    name, status, value = rows[0][0], rows[0][1], rows[0][2]
    assert (name, status, value) == ('db_size_mb', 'ok', 330)


def test_a_breach_outside_its_window_does_not_raise_an_alarm():
    # Some windows mean "do not email so often", others mean "the answer is
    # meaningless yet" - the ETL checks read a legitimate 0 before the midnight
    # job lands. Nothing in the spec distinguishes them, so show the number
    # without letting it drive the subject line.
    rows = _gather_with({'youtube_trending_today': {
        'sql': 'SELECT 1', 'threshold': 45, 'compare': '>=',
        'only_between_pst': [2, 23]}}, 0, hour_pst=1)
    status, value, note = rows[0][1], rows[0][2], rows[0][5]
    assert status == 'info'
    assert value == 0
    assert 'outside its alerting window' in note

    _html, ok, bad, _mb = _render(health=rows)
    assert (ok, bad) == (0, 0)


def test_a_breach_inside_its_window_does_raise_an_alarm():
    rows = _gather_with({'youtube_trending_today': {
        'sql': 'SELECT 1', 'threshold': 45, 'compare': '>=',
        'only_between_pst': [2, 23]}}, 0, hour_pst=6)
    assert rows[0][1] == 'FAIL'
    _html, ok, bad, _mb = _render(health=rows)
    assert (ok, bad) == (0, 1)


def test_digest_lists_smush_crowd_fixes_separately():
    html, _o, _b, _m = _render(smush=(
        ['word', 'report', 'players_7d', 'last_report', 'result'],
        [('<i>zarf</i>', 'missing', 2, '2026-09-28 05:10:00', 'added (crowd)')],
        None,
    ))
    assert 'Blossom word fixes by players, last 24 hours (0)' in html
    assert 'Smush word fixes by players, last 24 hours (1)' in html
    assert '/smush_admin' in html
    assert '&lt;i&gt;zarf&lt;/i&gt;' in html


def test_a_failing_smush_section_is_reported_not_raised():
    html, _o, _b, _m = _render(smush=(
        [], [], "ProgrammingError: Table 'smush_word_votes' doesn't exist"))
    assert 'section failed' in html
    assert 'smush_word_votes' in html


def test_gather_smush_crowd_reads_only_smush_tables():
    seen = []

    class Recording:
        description = [('word',)]

        def execute(self, sql, *a, **k):
            seen.append(sql)

        def fetchall(self):
            return []

    _cols, _rows, error = daily_digest.gather_smush_crowd(Recording())
    assert error is None
    [sql] = seen
    assert 'smush_word_votes' in sql and 'smush_invalid_words' in sql
    assert 'blossom_' not in sql


def test_digest_lists_ribbit_crowd_fixes_separately():
    html, _o, _b, _m = _render(ribbit=(
        ['word', 'report', 'players_7d', 'last_report', 'result'],
        [('<b>gorf</b>', 'missing', 2, '2026-10-17 05:10:00', 'added (crowd)')],
        None,
    ))
    assert 'Smush word fixes by players, last 24 hours (0)' in html
    assert 'Ribbit word fixes by players, last 24 hours (1)' in html
    assert '/ribbit_admin' in html
    assert '&lt;b&gt;gorf&lt;/b&gt;' in html


def test_gather_ribbit_crowd_reads_only_ribbit_tables():
    seen = []

    class Recording:
        description = [('word',)]

        def execute(self, sql, *a, **k):
            seen.append(sql)

        def fetchall(self):
            return []

    _cols, _rows, error = daily_digest.gather_ribbit_crowd(Recording())
    assert error is None
    [sql] = seen
    assert 'ribbit_word_votes' in sql and 'ribbit_invalid_words' in sql
    assert 'smush_' not in sql and 'blossom_' not in sql


def test_gather_chainle_crowd_reads_only_chainle_tables():
    seen = []

    class Recording:
        description = [('word',)]

        def execute(self, sql, *a, **k):
            seen.append(sql)

        def fetchall(self):
            return []

    _cols, _rows, error = daily_digest.gather_chainle_crowd(Recording())
    assert error is None
    [sql] = seen
    assert 'chainle_word_votes' in sql and 'chainle_invalid_words' in sql
    assert 'smush_' not in sql and 'ribbit_' not in sql


def test_the_digest_covers_every_crowd_game():
    from monitoring.crowd_report import CROWD_GAMES
    html, _o, _b, _m = _render()
    for admin in ('/blossom_admin', '/smush_admin', '/ribbit_admin', '/chainle_admin',
                  '/guess_the_phrase_admin', '/typeshift_admin', '/wordiply_admin', '/cube_clear_admin',
                  '/semantle_admin', '/contexto_admin', '/weaver_admin', '/spelltower_admin', '/bongo_admin'):
        assert admin in html
    assert len(CROWD_GAMES) == 13


def test_digest_vote_window_matches_the_app():
    # The digest can't import crowd.py, so it repeats the number.
    import crowd
    assert daily_digest.CROWD_WINDOW_DAYS == crowd.CROWD_WINDOW_DAYS
