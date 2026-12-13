"""Checks a release right after the Deploy workflow pushes it to Heroku.

Run by .github/workflows/deploy.yml, straight after the push:

    python -m monitoring.deploy_check

Two steps. If either fails, the deploy run goes red and GitHub emails you.

1. Confirm Heroku's latest release runs this run's commit, then wait until
   every web dyno is up on it. A push that changes nothing (Heroku already had
   the commit, say before a rollback) makes no new release, and the latest
   one would be some other commit. Right after `git push` returns, the old
   dyno can still be answering, so a page check on its own could pass on the
   old code. A web dyno that crashes on the new release fails the check at once.
2. Load every page in the deployed site's own /sitemap.xml, the hourly probe's
   pages (datasets/health_web.yaml) and EXTRA_PAGES below. Each must answer
   200 itself (a redirect fails), with the right content type. An HTML page
   must be whole (its </html> is there), a sitemap page must carry its own
   canonical link, which proves its own template rendered and not the error
   page or another page, and a page with a probe marker must show it.
   Latency is left to the hourly probe: the first requests after a boot are
   slow by design.

The sitemap is read live, so a page added to it is checked on the next
deploy with no other edit; a sitemap that can't be read, or lists fewer than
SITEMAP_MIN_PAGES, fails the check rather than quietly checking less.

It only reports. By the time it fails, the release is already live. Output
names paths only, never the site's address: the run logs of a public repo
are public, and staging's address stays out of them.

Reads HEROKU_API_KEY, HEROKU_APP, SITE_URL and GITHUB_SHA (set by Actions on
every step) from the environment. Imports
only requests and yaml, so the deploy job installs two packages, not the app.
"""

import os
import sys
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urlsplit

import requests
import yaml

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_CHECKS_PATH = os.path.join(APP_ROOT, 'datasets', 'health_web.yaml')

# Same as run_checks.PROBE_USER_AGENT (a test keeps them equal). The dashboard
# views leave this user agent out, so deploy checks never count as visitors.
USER_AGENT = 'jj-healthcheck'

HEROKU_API = 'https://api.heroku.com'
RELEASE_WAIT_SECONDS = 300   # new dynos up on the new release
BOOT_WAIT_SECONDS = 120      # then the home page answering
POLL_SECONDS = 10
PAGE_TIMEOUT_SECONDS = 30    # a first hit after boot loads the word data
PAGE_RETRY_SECONDS = 5

# Every page names its address on the real site in its canonical link,
# whichever host served it.
SITE = 'https://www.jamesapplewhite.com'
# The sitemap lists 28 pages (2026-12-13); fewer than this means it broke.
SITEMAP_MIN_PAGES = 20
HTML = 'text/html'

# Pages the sitemap leaves out that a deploy checks too: path, and the start
# of the content type it must answer with (none: any). Each path is a real
# route or a file in static/ (tests/test_routes.py checks). {utc_day} is
# today's date in UTC, always a day some player is on. A GET of each writes
# nothing: /doghorse/puzzle logs no row for this user agent
# (tests/test_doghorse.py), and it is the one call here that reads the
# database, so a broken read shows up in the deploy run.
EXTRA_PAGES = [
    {'path': '/fixer', 'type': HTML},
    {'path': '/dogs', 'type': HTML},
    {'path': '/blossom_feedback', 'type': HTML},
    {'path': '/feedback_received', 'type': HTML},
    {'path': '/sitemap.xml', 'type': 'application/xml'},
    {'path': '/robots.txt', 'type': 'text/plain'},
    {'path': '/ads.txt', 'type': 'text/plain'},
    {'path': '/static/favicon.ico', 'type': 'image/'},
    {'path': '/static/fonts/inter-v20-latin.woff2'},
    {'path': '/doghorse/puzzle?day={utc_day}', 'type': 'application/json'},
]


def _get(url, headers, timeout, allow_redirects=True):
    """Every network call goes through here, so tests can script the answers."""
    return requests.get(url, headers=headers, timeout=timeout, allow_redirects=allow_redirects)


def heroku_get(path, api_key, extra_headers=None):
    headers = {
        'Accept': 'application/vnd.heroku+json; version=3',
        'Authorization': 'Bearer ' + api_key,
    }
    headers.update(extra_headers or {})
    response = _get(HEROKU_API + path, headers, 30)
    # The error message names the URL, never the key.
    response.raise_for_status()
    return response.json()


def latest_release(app, api_key):
    releases = heroku_get('/apps/%s/releases' % app, api_key,
                          {'Range': 'version ..; order=desc, max=1'})
    return releases[0]


def release_commit(app, api_key, release):
    """The git commit a release runs: its slug (the build) records it. A
    config-only release reuses the slug, so it keeps the same commit."""
    slug = release.get('slug')
    if not slug:
        return None
    return heroku_get('/apps/%s/slugs/%s' % (app, slug['id']), api_key).get('commit')


def wait_for_release(app, api_key, version, timeout=RELEASE_WAIT_SECONDS):
    """None once every web dyno runs `version` and is up, else what went wrong."""
    deadline = time.monotonic() + timeout
    while True:
        dynos = [d for d in heroku_get('/apps/%s/dynos' % app, api_key)
                 if d.get('type') == 'web']
        new = [d for d in dynos if d['release']['version'] == version]
        crashed = [d['name'] for d in new if d['state'] == 'crashed']
        if crashed:
            return '%s crashed on release v%s' % (', '.join(crashed), version)
        if dynos and len(new) == len(dynos) and all(d['state'] == 'up' for d in new):
            print('release v%s: %d web dyno(s) up' % (version, len(new)))
            return None
        if time.monotonic() >= deadline:
            seen = ', '.join('%s v%s %s' % (d['name'], d['release']['version'], d['state'])
                             for d in dynos) or 'no web dynos'
            return 'release v%s not up after %ds (%s)' % (version, timeout, seen)
        time.sleep(POLL_SECONDS)


def canonical_tag(path):
    return '<link rel="canonical" href="%s%s">' % (SITE, path)


def page_problem(response, spec):
    """None when a response is what `spec` asks for, else what's wrong."""
    if response.status_code != 200:
        problem = 'status %d' % response.status_code
        if response.headers.get('Location'):
            # The path only: an absolute Location would name the host.
            problem += ' to %s' % (urlsplit(response.headers['Location']).path or '/')
        return problem
    kind = spec.get('type')
    got = response.headers.get('Content-Type', '')
    if kind and not got.startswith(kind):
        return 'content type %r, not %s' % (got, kind)
    if kind == HTML and '</html>' not in response.text:
        return 'page cut short (no </html>)'
    if spec.get('canonical') and canonical_tag(spec['path']) not in response.text:
        return 'not its own page (no canonical link to %s)' % spec['path']
    if spec.get('expect') and spec['expect'] not in response.text:
        return 'marker %r missing' % spec['expect']
    return None


def check_page(url, spec):
    """(problem, ms): problem is None when the page is what `spec` asks for.

    One retry for any failure: right after a boot the router can still turn a
    request away, and a single lost response is not a broken page.
    """
    problem, ms = None, 0
    for attempt in range(2):
        if attempt:
            time.sleep(PAGE_RETRY_SECONDS)
        started = time.monotonic()
        try:
            response = _get(url, {'User-Agent': USER_AGENT}, PAGE_TIMEOUT_SECONDS, allow_redirects=False)
        except requests.RequestException as e:
            problem = type(e).__name__
            continue
        finally:
            ms = int((time.monotonic() - started) * 1000)
        problem = page_problem(response, spec)
        if problem is None:
            return None, ms
    return problem, ms


def _origin(url):
    parts = urlsplit(url or '')
    return '%s://%s' % (parts.scheme, parts.netloc) if parts.scheme and parts.netloc else None


def _same_app(base, landed):
    """True when SITE_URL's redirect is one the app makes itself (app.py):
    http to https, or the bare domain to www. Any other host may be another
    app, whose pages say nothing about this release."""
    old, new = urlsplit(base), urlsplit(landed)
    return (new.scheme in (old.scheme, 'https') and new.port == old.port
            and new.hostname in (old.hostname, 'www.%s' % old.hostname))


def wait_for_site(base, timeout=BOOT_WAIT_SECONDS):
    """(problem, base): problem is None once the home page answers 200. base
    is where it answered: SITE_URL, or the address the app itself redirects
    SITE_URL to, so the page checks, which refuse a redirect, ask the site
    itself. A redirect to any other host is a problem: it may be another app."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            response = _get(base + '/', {'User-Agent': USER_AGENT}, PAGE_TIMEOUT_SECONDS)
            problem = None if response.status_code == 200 else 'status %d' % response.status_code
        except requests.RequestException as e:
            problem = type(e).__name__
        if problem is None:
            landed = _origin(getattr(response, 'url', None)) or base
            if landed == base:
                return None, base
            if not _same_app(base, landed):
                return ('SITE_URL redirects to another host, which may be another app, so the '
                        'pages were not checked. Set SITE_URL to the address this app answers on.'), base
            print('::warning::SITE_URL redirects, so the pages were checked where it lands. '
                  'Set SITE_URL to that address to skip the hop.')
            return None, landed
        if time.monotonic() >= deadline:
            return 'home page not answering after %ds (%s)' % (timeout, problem), base
        time.sleep(POLL_SECONDS)


def _local_name(tag):
    """A tag without its namespace: '{http://www.sitemaps.org/...}loc' is loc."""
    return tag.rsplit('}', 1)[-1]


def sitemap_paths(base):
    """(paths, problem): the paths the deployed /sitemap.xml lists. A sitemap
    that isn't whole XML gives no paths and a problem; main still checks the
    probes' pages and the extras."""
    problem, paths = None, []
    for attempt in range(2):
        if attempt:
            time.sleep(PAGE_RETRY_SECONDS)
        try:
            response = _get(base + '/sitemap.xml', {'User-Agent': USER_AGENT}, PAGE_TIMEOUT_SECONDS,
                            allow_redirects=False)
        except requests.RequestException as e:
            problem = 'sitemap: %s' % type(e).__name__
            continue
        if response.status_code != 200:
            problem = 'sitemap: status %d' % response.status_code
            continue
        # A real XML parse, so a sitemap cut short (no closing </urlset>)
        # fails rather than passing with the pages that made it through.
        try:
            root = ET.fromstring(response.text)
        except ET.ParseError:
            problem = 'sitemap: not whole XML (cut short?)'
            continue
        if _local_name(root.tag) != 'urlset':
            problem = 'sitemap: no <urlset>'
            continue
        paths = []
        for loc in root.iter():
            if _local_name(loc.tag) != 'loc' or not (loc.text or '').strip():
                continue
            path = urlsplit(loc.text.strip()).path or '/'
            if path not in paths:
                paths.append(path)
        if len(paths) < SITEMAP_MIN_PAGES:
            return paths, ('sitemap lists %d pages, fewer than %d: is it broken?'
                           % (len(paths), SITEMAP_MIN_PAGES))
        return paths, None
    return paths, problem


def pages_to_check(sitemap, probes, extras=None, today=None):
    """Every page spec, each path once: the sitemap's pages (HTML, own
    canonical), then the probes' pages and the extras (EXTRA_PAGES unless
    given). A probe's marker goes on its page wherever that page came from."""
    extras = EXTRA_PAGES if extras is None else extras
    day = (today or datetime.now(timezone.utc).date()).isoformat()
    markers = {spec['path']: spec['expect'] for spec in probes.values() if spec.get('expect')}
    pages, seen = [], set()

    def add(spec):
        if spec['path'] in seen:
            return
        seen.add(spec['path'])
        if spec['path'] in markers:
            spec['expect'] = markers[spec['path']]
        pages.append(spec)

    for path in sitemap:
        add({'path': path, 'type': HTML, 'canonical': True})
    for spec in probes.values():
        add({'path': spec['path'], 'type': HTML})
    for extra in extras:
        add(dict(extra, path=extra['path'].format(utc_day=day)))
    return pages


def check_pages(base, pages):
    """Checks each page spec; returns a list of failure lines."""
    failures = []
    for spec in pages:
        problem, ms = check_page(base + spec['path'], spec)
        if problem:
            failures.append('%s: %s' % (spec['path'], problem))
            print('FAIL %s  %s' % (spec['path'], problem))
        else:
            print('ok   %s  %d ms' % (spec['path'], ms))
    return failures


def load_probes(path=WEB_CHECKS_PATH):
    with open(path, 'r') as handle:
        return yaml.safe_load(handle) or {}


def main():
    api_key = os.environ.get('HEROKU_API_KEY', '')
    app = os.environ.get('HEROKU_APP', '')
    base = os.environ.get('SITE_URL', '').strip().rstrip('/')
    sha = os.environ.get('GITHUB_SHA', '')
    if not api_key or not app or not sha:
        print('::error::deploy_check needs HEROKU_API_KEY, HEROKU_APP and GITHUB_SHA')
        return 1

    failures = []
    running = sha
    try:
        release = latest_release(app, api_key)
        running = release_commit(app, api_key, release)
        if running != sha:
            problem = ('release v%s runs commit %s, not %s. The push made no new '
                       'release, most likely because Heroku already had this commit '
                       '(after a rollback?)' % (release['version'], (running or 'none')[:7], sha[:7]))
        else:
            problem = wait_for_release(app, api_key, release['version'])
    except requests.RequestException as e:
        problem = 'Heroku API: %s' % e
    if problem:
        failures.append(problem)
    elif not base:
        print('::warning::SITE_URL is not set for this environment, so pages '
              'were not checked. Add it as an environment secret under '
              'Settings -> Environments.')
    else:
        problem, base = wait_for_site(base)
        if problem:
            failures.append(problem)
        else:
            # A broken sitemap still leaves the probes' pages and the extras
            # to check.
            sitemap, problem = sitemap_paths(base)
            if problem:
                failures.append(problem)
                print('FAIL /sitemap.xml  %s' % problem)
            failures += check_pages(base, pages_to_check(sitemap, load_probes()))

    if not failures:
        print('deploy_check: all good')
        return 0
    for line in failures:
        print('::error::deploy_check: %s' % line)
    if running == sha:
        print('The release is already live. Look at `heroku logs --tail -a %s`; '
              'to go back, `heroku releases:rollback -a %s`.' % (app, app))
    return 1


if __name__ == '__main__':
    sys.exit(main())
