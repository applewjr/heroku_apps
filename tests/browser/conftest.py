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
  than the screen.

Never point this at staging or prod: page scripts log boards and votes, and
staging shares prod's database.
"""

import json
import os
import sys
import threading
import time
from urllib.parse import urlsplit

import pytest
from werkzeug.serving import make_server

# tests/, so the page lists in test_routes.py can be imported from here.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from playwright.sync_api import Error as PlaywrightError
    from playwright.sync_api import sync_playwright
except ImportError:          # not installed: the tests skip (or fail in CI)
    sync_playwright = None

IN_CI = bool(os.environ.get('CI'))

# Belt and braces with the route() block below: Chrome can't resolve any host
# but this machine's, so nothing reaches Google even if a request slipped by.
HOST_RULES = '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1'

PHONE = {'width': 360, 'height': 740}
DESKTOP = {'width': 1280, 'height': 800}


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

        self._server = make_server('127.0.0.1', 0, wsgi, threaded=True)
        self.url = 'http://127.0.0.1:%d' % self._server.server_port
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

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


def _launch(playwright):
    """The installed Chrome; failing that, Playwright's own Chromium (CI
    fetches it only when the runner image has no Chrome)."""
    try:
        return playwright.chromium.launch(channel='chrome', args=[HOST_RULES])
    except PlaywrightError as chrome_error:
        try:
            return playwright.chromium.launch(args=[HOST_RULES])
        except PlaywrightError:
            raise chrome_error from None


@pytest.fixture(scope='session')
def browser():
    if sync_playwright is None:
        message = 'playwright is not installed: pip install -r requirements-dev.txt'
        if IN_CI:
            pytest.fail(message)
        pytest.skip(message)
    with sync_playwright() as playwright:
        chrome = _launch(playwright)
        yield chrome
        chrome.close()


class Visit:
    """One fresh browser context and page, and what went wrong on it."""

    def __init__(self, browser, base, size, phone):
        self.base = base
        self.problems = []
        self.context = browser.new_context(
            viewport=size, is_mobile=phone, has_touch=phone, base_url=base,
            service_workers='block')
        self.context.route('**/*', self._only_local)
        self.page = self.context.new_page()
        self.page.set_default_timeout(10_000)
        self._pending = set()
        self._last_activity = time.monotonic()
        self.page.on('pageerror', self._error)
        self.page.on('console', self._console)
        self.page.on('request', self._started)
        self.page.on('requestfinished', self._finished)
        self.page.on('response', self._response)
        self.page.on('requestfailed', self._failed)

    def _local(self, url):
        return url.startswith(self.base)

    def _error(self, error):
        where = (error.stack or '').split('\n')[1:2]
        self.problems.append('JS error: %s %s' % (error.message, where[0].strip() if where else ''))

    def _only_local(self, route):
        if self._local(route.request.url) or urlsplit(route.request.url).scheme in ('data', 'blob'):
            route.continue_()
        else:
            route.abort()

    def _console(self, message):
        if message.type != 'error':
            return
        # A blocked Google script logs a load failure under its own URL.
        where = (message.location or {}).get('url', '')
        if where and not self._local(where):
            return
        self.problems.append('console error: %s' % message.text)

    def _response(self, response):
        if self._local(response.url) and response.status >= 400:
            self.problems.append('%d from %s %s' % (response.status, response.request.method,
                                                    response.url[len(self.base):]))

    def _started(self, request):
        self._pending.add(request)
        self._last_activity = time.monotonic()

    def _finished(self, request):
        self._pending.discard(request)
        self._last_activity = time.monotonic()

    def _failed(self, request):
        self._finished(request)
        # ERR_ABORTED is the page cancelling its own request, for one when a
        # form submit leaves the page while a keepalive log is in flight (it
        # still reaches the server); not a failure.
        if self._local(request.url) and request.failure != 'net::ERR_ABORTED':
            self.problems.append('request failed: %s %s (%s)' % (request.method, request.url[len(self.base):],
                                                                request.failure))

    def open(self, path):
        """Load a page and wait until it has finished its first fetches."""
        response = self.page.goto(path, wait_until='load')
        assert response is not None and response.status == 200, \
            '%s answered %s' % (path, response and response.status)
        self.settle()

    def settle(self, quiet=0.5, timeout=15):
        """Until no request has started or ended for `quiet` seconds, timed
        from the last request event, so a fetch that starts and ends between
        two polls still counts, or from this call if that's later: a request
        the page has just made may not have reached us as an event yet.
        (Playwright's own 'networkidle' only waits for the first load.)"""
        started = time.monotonic()
        deadline = started + timeout
        while True:
            now = time.monotonic()
            if not self._pending and now - max(self._last_activity, started) >= quiet:
                return
            if now > deadline:
                raise AssertionError('requests still open after %ds: %s' % (
                    timeout, [r.url for r in self._pending]))
            self.page.wait_for_timeout(50)   # lets the page's events arrive

    def overflow(self):
        """How far the page is wider than the screen, and the widest
        elements that stick out (empty when it fits). Measured against the
        layout width: a phone zooms out to fit a page that's too wide, which
        widens innerWidth along with it."""
        return self.page.evaluate("""() => {
            const width = document.documentElement.clientWidth;
            const over = document.documentElement.scrollWidth - width;
            if (over <= 0) return [0, []];
            const out = [];
            for (const el of document.querySelectorAll('body *')) {
                const right = el.getBoundingClientRect().right;
                if (right > width + 1) {
                    const name = el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') +
                        (el.classList.length ? '.' + [...el.classList].join('.') : '');
                    out.push([Math.round(right), name]);
                }
            }
            out.sort((a, b) => b[0] - a[0]);
            return [over, out.slice(0, 5)];
        }""")

    def assert_clean(self, fits=False):
        if fits:
            over, widest = self.overflow()
            if over > 0:
                self.problems.append('page is %dpx wider than the screen; widest: %s' % (over, widest))
        assert not self.problems, '\n'.join(self.problems)

    def close(self):
        self.context.close()


@pytest.fixture
def visit(browser, live_server):
    """visit(phone=True) -> a Visit on a fresh context. Every page the test
    opens is closed afterwards, once the server has finished its requests."""
    opened = []
    live_server.accepting = True

    def open_visit(phone=True):
        v = Visit(browser, live_server.url, PHONE if phone else DESKTOP, phone)
        opened.append(v)
        return v

    yield open_visit
    for v in opened:
        v.close()
    live_server.wait_idle()
    live_server.accepting = False
    live_server.wait_idle()
