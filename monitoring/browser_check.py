"""Loads every page of the deployed staging app in headless Chrome.

Run by .github/workflows/deploy.yml, on staging deploys only, after
deploy_check:

    python -m monitoring.browser_check

CI's browser tests (tests/browser) load the same pages against a local copy
of the app with the database down, so code that only runs on real data never
runs in a browser there: the today's-board offers and hints, DogHorse's
puzzle. Here it does. Each page is loaded on a phone and a desktop screen,
and fails on a JavaScript error, a console error from the page, a request to
the site that failed or answered 400 or more, or a page wider than the
screen. Nothing is clicked or typed.

Staging shares prod's database, so a page may send the site only what reads:
GETs, a page's plain solve to its own address (with first_solve taken out,
so it logs no use; not a Semantle solve with scores or a Contexto solve
with positions, which can log today's answer), and the read-only actions in READ_ONLY_ACTIONS (today's boards).
Anything else is blocked before it leaves Chrome and fails the run,
so a page that starts writing on load is looked at, not sent. What the loads
do write is one app_visits row each, which the dashboard views and site_idle
leave out for a headless user agent (checked before the first load) and for
staging's address.

Every other host is blocked too (Google Analytics: staging shares prod's
GA4 id). Output names paths only, never the site's address: the run logs of a
public repo are public.

tests/browser uses the Visit class below against its local server, so the
checks are the same in both places.

Reads SITE_URL. Imports requests, yaml (through deploy_check) and playwright,
which the deploy job installs; nothing else of the app.
"""

import json
import os
import sys
import time
from urllib.parse import urlsplit

from monitoring import deploy_check

PHONE = {'width': 360, 'height': 740}
DESKTOP = {'width': 1280, 'height': 800}
SCREENS = (('phone', PHONE, True), ('desktop', DESKTOP, False))

LOCAL_TIMEOUT_MS = 10_000
LIVE_TIMEOUT_MS = 30_000

# Actions a page sends on load that only read (verified per template,
# 2026-12-13): today's boards, rounds, starter and word.
READ_ONLY_ACTIONS = frozenset({
    'todays_board', 'todays_boards', 'shared_board', 'todays_rounds', 'todays_starter', 'todays_word',
})


def host_rules(host):
    """Chrome resolves no host but `host`, so nothing reaches Google even if a
    request slipped past the route block."""
    return '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE %s' % host


def launch(playwright, host='127.0.0.1'):
    """The installed Chrome; failing that, Playwright's own Chromium (CI
    fetches it only when the runner image has no Chrome)."""
    from playwright.sync_api import Error as PlaywrightError

    args = [host_rules(host)]
    try:
        return playwright.chromium.launch(channel='chrome', args=args)
    except PlaywrightError as chrome_error:
        try:
            return playwright.chromium.launch(args=args)
        except PlaywrightError:
            raise chrome_error from None


def live_request(page_path, method, path, body):
    """What a page on the live site may send: (True, body) lets it through,
    with its body replaced when body isn't None; (False, why) blocks it."""
    if method in ('GET', 'HEAD'):
        return True, None
    what = '%s %s' % (method, path)
    if method != 'POST' or path != page_path:
        return False, what
    try:
        data = json.loads(body or '')
    except ValueError:
        return False, '%s, not a JSON solve' % what
    if not isinstance(data, dict):
        return False, '%s, not a JSON solve' % what
    action = data.get('action')
    if action is not None:
        if action in READ_ONLY_ACTIONS:
            return True, None
        return False, '%s action=%s' % (what, str(action)[:40])
    # Semantle's solve logs today's answer when its scores leave one word,
    # and Contexto's when a row is at position 1. A fresh page has no scores
    # or positions to send, so one that does is blocked.
    rows = data.get('rows')
    field = {'/semantle': 'score', '/contexto': 'position'}.get(path)
    if field and isinstance(rows, list) and any(
            isinstance(row, dict) and row.get(field) not in (None, '') for row in rows):
        return False, '%s with %ss (can log an answer)' % (what, field)
    if 'first_solve' in data:
        data.pop('first_solve')
        return True, json.dumps(data)
    return True, None


class Visit:
    """One fresh browser context and page, and what went wrong on it.

    live=True is for a deployed site: what the page sends goes through
    live_request, and navigator.sendBeacon does nothing.
    """

    def __init__(self, browser, base, size, phone, live=False):
        self.base = base
        self.live = live
        self.path = None
        self.problems = []
        self._blocked = set()
        self.context = browser.new_context(
            viewport=size, is_mobile=phone, has_touch=phone, base_url=base,
            service_workers='block')
        if live:
            # Belt and braces: whether Chrome routes a beacon through the
            # block below is not something to find out on prod's database.
            self.context.add_init_script('navigator.sendBeacon = () => true;')
        self.context.route('**/*', self._route)
        self.page = self.context.new_page()
        self.page.set_default_timeout(LIVE_TIMEOUT_MS if live else LOCAL_TIMEOUT_MS)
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

    def _note(self, problem):
        # Paths only: the site's address stays out of every report.
        self.problems.append(problem.replace(self.base, ''))

    def _error(self, error):
        where = (error.stack or '').split('\n')[1:2]
        self._note('JS error: %s %s' % (error.message, where[0].strip() if where else ''))

    def _route(self, route):
        request = route.request
        if urlsplit(request.url).scheme in ('data', 'blob'):
            route.continue_()
            return
        if not self._local(request.url):
            route.abort()
            return
        if not self.live:
            route.continue_()
            return
        try:
            body = request.post_data
        except Exception:       # a body that isn't text: blocked below as not JSON
            body = None
        allowed, detail = live_request(self.path, request.method, urlsplit(request.url).path, body)
        if not allowed:
            self._blocked.add(request)
            self._note('page sent a write, blocked: %s' % detail)
            route.abort()
        elif detail is not None:
            route.continue_(post_data=detail)
        else:
            route.continue_()

    def _console(self, message):
        if message.type != 'error':
            return
        # A blocked Google script logs a load failure under its own URL.
        where = (message.location or {}).get('url', '')
        if where and not self._local(where):
            return
        self._note('console error: %s' % message.text)

    def _response(self, response):
        if self._local(response.url) and response.status >= 400:
            self._note('%d from %s %s' % (response.status, response.request.method,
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
        # still reaches the server); not a failure. A request blocked above
        # is reported there already.
        if (self._local(request.url) and request.failure != 'net::ERR_ABORTED'
                and request not in self._blocked):
            self._note('request failed: %s %s (%s)' % (request.method, request.url[len(self.base):],
                                                      request.failure))

    def open(self, path):
        """Load a page and wait until it has finished its first fetches."""
        self.path = urlsplit(path).path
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
        deadline = started + (timeout * 2 if self.live else timeout)
        while True:
            now = time.monotonic()
            if not self._pending and now - max(self._last_activity, started) >= quiet:
                return
            if now > deadline:
                raise AssertionError('requests still open after %ds: %s' % (
                    deadline - started, [r.url[len(self.base):] for r in self._pending]))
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
                self._note('page is %dpx wider than the screen; widest: %s' % (over, widest))
        assert not self.problems, '\n'.join(self.problems)

    def close(self):
        self.context.close()


def user_agent(browser):
    context = browser.new_context()
    try:
        return context.new_page().evaluate('navigator.userAgent')
    finally:
        context.close()


def check_site(browser, base, paths):
    """Loads each path on each screen; returns a list of failure lines."""
    from playwright.sync_api import Error as PlaywrightError

    def first_line(error):
        return (str(error).splitlines() or [type(error).__name__])[0]

    failures = []
    for path in paths:
        for screen, size, phone in SCREENS:
            started = time.monotonic()
            visit = Visit(browser, base, size, phone, live=True)
            opened = False
            try:
                visit.open(path)
                opened = True
                visit.assert_clean(fits=True)
            except AssertionError as e:
                if not opened:      # assert_clean's own error is the problems list
                    visit._note(first_line(e))
            except PlaywrightError as e:
                visit._note(first_line(e))
            finally:
                visit.close()
            problems = visit.problems
            label = '%s (%s)' % (path, screen)
            if problems:
                failures += ['%s: %s' % (label, problem) for problem in problems]
                print('FAIL %s  %s' % (label, problems[0]))
            else:
                print('ok   %s  %d ms' % (label, int((time.monotonic() - started) * 1000)))
    return failures


def pages(base):
    """(paths, problem): the deployed sitemap's pages, then the HTML pages
    the sitemap leaves out (deploy_check.EXTRA_PAGES)."""
    paths, problem = deploy_check.sitemap_paths(base)
    if problem:
        return paths, problem
    for extra in deploy_check.EXTRA_PAGES:
        if extra.get('type') == deploy_check.HTML and extra['path'] not in paths:
            paths.append(extra['path'])
    return paths, None


def main():
    base = os.environ.get('SITE_URL', '').strip().rstrip('/')
    if not base:
        print('::warning::SITE_URL is not set for this environment, so no page was loaded.')
        return 0
    problem, base = deploy_check.wait_for_site(base)
    if not problem:
        paths, problem = pages(base)
    if problem:
        print('::error::browser_check: %s' % problem)
        return 1

    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = launch(playwright, urlsplit(base).hostname)
        try:
            # The dashboard views and site_idle leave a visit out for its
            # user agent, and only a headless one says what it is.
            if 'headless' not in user_agent(browser).lower():
                print('::error::browser_check: Chrome\'s user agent does not say headless, so its page '
                      'loads would count as visitors. No page was loaded.')
                return 1
            failures = check_site(browser, base, paths)
        finally:
            browser.close()

    if not failures:
        print('browser_check: %d pages clean on a phone and a desktop' % len(paths))
        return 0
    for line in failures:
        print('::error::browser_check: %s' % line)
    return 1


if __name__ == '__main__':
    sys.exit(main())
