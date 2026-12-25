"""The browser checks: the site's pages in a real Chrome, against a local copy
of the app.

    pytest tests/browser --no-cov

A plain `pytest` leaves this folder out (see pytest_ignore_collect in the root
conftest.py): it runs only when named, as CI's `browser` job does. It needs
the playwright package (requirements-dev.txt), which drives the Chrome already
installed on the machine. Without the package the tests skip, except in CI,
where they fail.

How it works:
- The app runs in a thread of this pytest process (werkzeug's server on
  127.0.0.1), so the root conftest's guards apply to every request it
  handles: no database, mail or network, and the per-route DB fakes.
- Chrome may load only 127.0.0.1. Every other request (Google Analytics,
  AdSense) is aborted before it leaves, and its host never even resolves.
- Each test gets a fresh browser context, so nothing (a saved game in
  localStorage, a cookie) carries over from the test before.
- A test fails on a JavaScript error, a console error from the page, a local
  request that failed or answered 400 or more, and, where asked, a page wider
  than the screen. Those checks are monitoring/browser_check.py's Visit,
  which the staging deploy uses too.

Never point this at staging or prod: the journeys log boards and votes, and
staging shares prod's database. monitoring/browser_check.py is the staging
check: page loads only, with every write blocked.
"""

import json
import os
import sys
import threading
import time

import pytest
from werkzeug.serving import make_server

# tests/, so the page lists in support.py can be imported from here.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pulse_fakes  # noqa: E402
import pulse_page  # noqa: E402
from functions import pulse_store  # noqa: E402
from monitoring.browser_check import DESKTOP, PHONE, Visit, launch  # noqa: E402
from support import _admin_headers  # noqa: E402

try:
    from playwright.sync_api import sync_playwright
except ImportError:          # not installed: the tests skip (or fail in CI)
    sync_playwright = None

IN_CI = bool(os.environ.get('CI'))


class LiveServer:
    """The app on 127.0.0.1, on a free port, in a background thread."""

    def __init__(self, app):
        self._busy = 0
        self._lock = threading.Lock()
        # Only while a test has a page open: a request a closed page sent
        # late (a background log) must not reach the app between tests,
        # when the database fake is not in place.
        self.accepting = False

        def wsgi(environ, start_response):
            # Heroku's router sets this; without it Flask-SSLify redirects
            # every request to https.
            environ['HTTP_X_FORWARDED_PROTO'] = 'https'
            with self._lock:
                if not self.accepting:
                    start_response('503 Service Unavailable', [('Content-Type', 'text/plain')])
                    return [b'no test is open']
                self._busy += 1
            try:
                # Read the whole body here, so "busy" covers all the work, and
                # close the app's response as a WSGI server must (Flask runs
                # its on-close callbacks there), even when reading it fails.
                result = app(environ, start_response)
                try:
                    return [b''.join(result)]
                finally:
                    if hasattr(result, 'close'):
                        result.close()
            finally:
                with self._lock:
                    self._busy -= 1

        self._wsgi = wsgi
        self._listen(0)
        self.url = 'http://127.0.0.1:%d' % self._server.server_port

    def _listen(self, port):
        self._server = make_server('127.0.0.1', port, self._wsgi, threaded=True)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    def down(self):
        """No new connections, and a 503 on any the browser still holds."""
        self.accepting = False
        self._server.shutdown()
        self._server.server_close()

    def up(self):
        """Back again, at the same address."""
        self._listen(int(self.url.rsplit(':', 1)[1]))
        self.accepting = True

    def wait_idle(self, timeout=10):
        """Until no request is being handled, so a test's fakes are still in
        place for every request its page made."""
        deadline = time.monotonic() + timeout
        while self._busy and time.monotonic() < deadline:
            time.sleep(0.02)

    def stop(self):
        self._server.shutdown()


@pytest.fixture(autouse=True)
def database_down(monkeypatch):
    """Every database read fails as it does on Heroku in an outage (the pool
    raises), for every module at once. The root conftest fakes the reads a
    page makes while rendering; this also covers what page scripts fetch
    after load (today's boards on /ribbit and /chainle), which the test client
    never runs, and keeps any of it from reaching the connect guard."""
    import mysql.connector

    import extensions

    def down():
        raise mysql.connector.errors.PoolError('no database in browser tests')

    monkeypatch.setattr(extensions, 'get_db_connection', down)


# DogHorse's puzzle comes from the database, so the page would only show its
# "couldn't load" state. A made-up line, checked by the game's own rules.
DOGHORSE_LINE = 'dog | puppy rocket | cat moon | kitten leash planet | horse saddle comet | wolf barn bone galaxy'
_doghorse = {}


@pytest.fixture(autouse=True)
def doghorse_puzzle(monkeypatch):
    """/doghorse serves DOGHORSE_LINE every day; built on first use only."""
    import routes.doghorse as rt

    def puzzle_for(day):
        if 'value' not in _doghorse:
            from functions import doghorse as dh
            from routes import chainle, semantle
            _day, key, groups = dh.parse_line(DOGHORSE_LINE)
            checked = dh.check(key, groups, chainle.get_data(), semantle.get_data())
            _doghorse['value'] = rt._decode((None, DOGHORSE_LINE, json.dumps(checked['puzzle'])))
        return dict(_doghorse['value'], day=day, replay=False)

    monkeypatch.setattr(rt, 'puzzle_for', puzzle_for)


@pytest.fixture(scope='session')
def live_server(flask_app):
    server = LiveServer(flask_app)
    yield server
    server.stop()


@pytest.fixture(scope='session')
def browser():
    if sync_playwright is None:
        message = 'playwright is not installed: pip install -r requirements-dev.txt'
        if IN_CI:
            pytest.fail(message)
        pytest.skip(message)
    with sync_playwright() as playwright:
        chrome = launch(playwright)
        yield chrome
        chrome.close()


@pytest.fixture
def visit(browser, live_server):
    """visit(phone=True, live=False) -> a Visit on a fresh context (live: as
    monitoring/browser_check.py loads a deployed site). Every page the test
    opens is closed afterwards, once the server has finished its requests."""
    opened = []
    live_server.accepting = True

    def open_visit(phone=True, live=False):
        v = Visit(browser, live_server.url, PHONE if phone else DESKTOP, phone, live=live)
        opened.append(v)
        return v

    yield open_visit
    for v in opened:
        v.close()
    live_server.wait_idle()
    live_server.accepting = False
    live_server.wait_idle()


# ---- Pulse (test_pulse_page.py, test_pulse_repeats_page.py)

@pytest.fixture
def clock(monkeypatch):
    import routes.pulse as rt
    clock = pulse_page.Clock()
    monkeypatch.setattr(rt, 'time', clock)
    monkeypatch.setattr(rt, 'datetime', clock)
    # Cookies are dated by the real clock, months before this one.
    monkeypatch.setattr(rt, 'GUEST_SECONDS', 10 ** 10)
    return clock


@pytest.fixture
def pulse(browser, live_server, tmp_path, monkeypatch, clock):
    """pulse(size=PC, mine=True) -> a signed-in Window."""
    base = pulse_fakes.Lite(tmp_path)
    monkeypatch.setattr(pulse_store, 'db_cursor', base.cursor)
    pulse_page.STORE.forget()
    _admin_headers(monkeypatch)
    live_server.accepting = True
    opened = []

    def go(url=None, **how):
        opened.append(pulse_page.Window(browser, url or live_server.url, ahead=clock.ahead, **how))
        return opened[-1]

    yield go
    problems = [p for w in opened for p in w.problems]
    for w in opened:
        w.close()
    live_server.wait_idle()
    live_server.accepting = False
    live_server.wait_idle()
    assert problems == []
