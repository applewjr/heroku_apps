"""Checks a release right after the Deploy workflow pushes it to Heroku.

Run by .github/workflows/deploy.yml, straight after the push:

    python -m monitoring.deploy_check

and again as the deploy job's last step, after every other check has run:

    python -m monitoring.deploy_check logs

Three steps, then the log scan. If any fails, the deploy run goes red and
GitHub emails you.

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
3. Staging deploys only: one made-up solve per solver (ENGINE_PROBES), each
   of which must answer. Never on prod, to keep the data the solves load
   off prod's dyno.

The log scan (`logs`) reads the release's own log lines, from its start to
the end of the deploy run, so it covers what the checks above and the
staging browser check (monitoring/browser_check.py) made the app do. Pages
fail safe: a broken database read still renders, and the only sign is a
JJ_ALERT line. The scan fails the run on one of those (warn or crit), a
Python traceback, a memory or boot error (R10, R14, R15) or a router
timeout or crash (H10, H12, H13), from a web dyno.

The sitemap is read live, so a page added to it is checked on the next
deploy with no other edit; a sitemap that can't be read, or lists fewer than
SITEMAP_MIN_PAGES, fails the check rather than quietly checking less.

It only reports. By the time it fails, the release is already live. Output
names paths only, never the site's address: the run logs of a public repo
are public, and staging's address stays out of them.

Reads HEROKU_API_KEY, HEROKU_APP, SITE_URL, GITHUB_SHA (set by Actions on
every step) and DEPLOY_ENVIRONMENT (staging or prod) from the environment.
Imports only requests and yaml, so the deploy job installs two packages, not
the app.
"""

import os
import re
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

# One made-up solve per solver, on staging deploys only. CI already solves on
# every solver with the same code and data files; these prove the dyno: its
# 512 MB, the arrays mapped from its own disk (functions/mapped.py), and
# Firsts' data, which no page GET loads. Never on prod and never hourly: the
# data a solve loads (Guess The Phrase's list, Firsts') would sit in prod's
# memory, where the app otherwise frees it or never loads it.
#
# A probe writes nothing (tests/test_deploy_check.py runs each one and
# checks): no body has first_solve, the only thing that logs a solve, or an
# action (board logs and votes). Blossom has none, because every Blossom
# solve writes a row. Semantle's one scored row leaves dozens of words, never
# the single word that would log today's answer, and Smush's body leaves out
# ice_cold, which can start a 110 MB table build.
#
# `answer` is where the reply holds its answer: a key of the JSON (dots go
# deeper, a number picks from a list), which must not be empty and, with
# `contains`, must hold that text. For an HTML reply, `text` instead. Not a
# given word, so a crowd correction on the shared database can't fail a
# good engine.
ENGINE_PROBES = [
    # Their errors come back as a 200 with 'No words found', so the pick.
    {'path': '/wordle', 'json': {'wordle_data': []}, 'answer': 'final_out1', 'contains': 'Pick'},
    {'path': '/antiwordle', 'json': {'wordle_data': []}, 'answer': 'final_out1', 'contains': 'Pick'},
    {'path': '/quordle', 'json': {'quordle_data': [], 'mode': 'quordle'},
     'answer': 'final_out_all_1', 'contains': 'Pick'},
    {'path': '/any_word', 'json': {'starts_with': 'pre', 'ends_with': 'tion', 'contains': '', 'pattern': '',
                                   'contains_letters': 'a', 'excludes_letters': 'z', 'sort_order': 'Max-Min',
                                   'min_length': '1', 'max_length': '100'},
     'answer': 'results'},
    {'path': '/fixer', 'form': {'must_be_present': 'LMNRS'}, 'text': 'class="result-word"'},
    {'path': '/smush', 'json': {'center': 'l', 'spicy': 'g', 'first_word': False,
                                'outer_uses': {'m': 3, 'g': 2, 'u': 1, 'o': 1, 'a': 1, 'e': 1, 'c': 3, 'f': 4}},
     'answer': 'results'},
    {'path': '/ribbit', 'json': {'nodes': [{'id': i, 'letter': ch} for i, ch in enumerate('frogleapstinkydu')],
                                 'edges': [[0, 1], [1, 2], [2, 3], [4, 5], [5, 6], [6, 7], [0, 4], [8, 9],
                                           [9, 10], [10, 11], [12, 13], [13, 14], [14, 15], [3, 7], [8, 12],
                                           [11, 15]]},
     'answer': 'results'},
    {'path': '/wordiply', 'json': {'search_string': 'ab'}, 'answer': 'results'},
    # Blanks only: any three-word phrase.
    {'path': '/guess_the_phrase', 'json': {'board': '??? ?? ???', 'tried': '', 'category': 'phrase'},
     'answer': 'phrases'},
    {'path': '/chainle', 'json': {'clues': ['snow', 'basket'], 'kind': 'bridge'}, 'answer': 'suggestions'},
    {'path': '/circuits', 'json': {'cells': ['SNOW', '?', 'ROOM'] + [''] * 12, 'arrows': [[0, 1], [1, 2]]},
     'answer': 'boxes'},
    {'path': '/typeshift', 'json': {'columns': ['scb', 'trl', 'oai', 'nm', 'ep']}, 'answer': 'words'},
    {'path': '/4x3', 'json': {'tiles': ['BAT', 'CLUB', 'RACKET', 'OWL', 'MOTH', 'BLINK', 'WINK', 'SUPER',
                                        'SPIDER']},
     'answer': 'groups'},
    # One tile out of place in each of the first two rows: a short search.
    {'path': '/4x6', 'json': {'board': 'OYYYYOOOKKKKPPPPBBBBGGGG'}, 'answer': 'steps'},
    {'path': '/firsts', 'json': {'tiles': list('CATSDOGEMUPIGRATBEE'), 'green': [True] + [False] * 18,
                                 'clues': [['A pet', '3']] + [['', '']] * 9},
     'answer': 'clues.0.items'},
    {'path': '/cube_clear', 'json': {'board': ['......'] * 5 + ['cat...']}, 'answer': 'plan.route'},
    # A made-up board: CAT on the bottom row, nothing above it.
    {'path': '/spelltower', 'json': {'board': ['.........'] * 12 + ['CAT......']}, 'answer': 'plan.route'},
    # A made-up tray: three letters, a x2 square and a bonus line.
    {'path': '/bongo', 'json': {'board': {'tiles': {'A': [1, 5], 'C': [1, 30], 'T': [1, 10]},
                                          'grid': ['11111', '12111', '11111', '11111', '11111'],
                                          'line': [2, 2, 2, 2, -1]}},
     'answer': 'plan.points'},
    {'path': '/semantle', 'json': {'rows': [{'word': 'house', 'score': '5.00'}]}, 'answer': 'left'},
    # A made-up guess far from #1: words to try, nothing logged.
    {'path': '/contexto', 'json': {'rows': [{'word': 'house', 'position': '1234'}]}, 'answer': 'try'},
    # A made-up board: four groups of four.
    {'path': '/connections', 'json': {'tiles': ['APPLE', 'PEAR', 'PLUM', 'GRAPE', 'DOG', 'CAT', 'HORSE', 'COW',
                                                'OAK', 'PINE', 'ELM', 'BIRCH', 'PIANO', 'GUITAR', 'VIOLIN',
                                                'DRUM']},
     'answer': 'groups'},
    # A made-up board: WOODLAND down the left side, a tree on each row.
    {'path': '/strands', 'json': {'letters': 'WMAPLEOBIRCHOCEDARDASPENLLARCHAALDERNROWANDHAZEL', 'theme': 'Trees'},
     'answer': 'answer'},
    # A made-up board two swaps from SMILE AWARD FIELD across, STAFF IMAGE
    # ENDED down.
    {'path': '/waffle', 'json': {'letters': 'SWILETMNAMARDIGEFFELD', 'colors': 'gxgggggggxgggxgggxggg'},
     'answer': 'grids'},
    # Lewis Carroll's own ladder, not a Weaver puzzle: a solve, nothing logged.
    {'path': '/weaver', 'json': {'start': 'cold', 'end': 'warm'}, 'answer': 'ladder'},
]
ENGINE_TIMEOUT_SECONDS = 30

# The log scan (python -m monitoring.deploy_check logs).
LOG_LINES = 1500                 # the most one log session gives
LOG_SETTLE_SECONDS = 10          # for the checks' own last lines to arrive
LOG_READ_TIMEOUT_SECONDS = 30
LOG_MAX_REPORTED = 20
LOG_ALERT_SEVS = ('warn', 'crit')
# Alerts that fire on prod whatever the release: a feedback form at its
# hourly or daily cap (bots), and a script error in a player's own browser
# (js_error, often an extension or in-app browser), which emails anyway.
LOG_IGNORE_ALERTS = {'feedback_flood', 'blossom_feedback_flood', 'js_error'}
# Router: app crashed, request timeout, connection closed with no response.
ROUTER_ERRORS = ('H10', 'H12', 'H13')
# Dyno: boot timeout, memory over quota, memory far over. Not R12 (exit
# timeout), which a normal restart can give (monitoring/README.md).
DYNO_ERRORS = ('R10', 'R14', 'R15')

_LOG_LINE = re.compile(r'^(\S+) (app|heroku)\[([^\]]+)\]: ?(.*)$')
_FIELD = re.compile(r'(\w+)=("[^"]*"|\S*)')
_DYNO_ERROR = re.compile(r'Error (R\d+) \(([^)]*)\)')
# The line a traceback ends on: an exception's (dotted) name, then its message.
_EXCEPTION = re.compile(r'^(?:[A-Za-z_]\w*\.)*([A-Za-z_]\w*(?:Error|Exception|Exit|Interrupt|Warning|Timeout))(?::|$)')


def _get(url, headers, timeout, allow_redirects=True):
    """Every network call goes through here or _post, so tests can script the
    answers."""
    return requests.get(url, headers=headers, timeout=timeout, allow_redirects=allow_redirects)


def _post(url, headers, timeout, json=None, data=None):
    """Never follows a redirect: requests would send a redirected POST on as
    a GET, which logs a visit (and on /smush starts a table build)."""
    return requests.post(url, headers=headers, timeout=timeout, json=json, data=data, allow_redirects=False)


def _heroku_headers(api_key, extra_headers=None):
    headers = {
        'Accept': 'application/vnd.heroku+json; version=3',
        'Authorization': 'Bearer ' + api_key,
    }
    headers.update(extra_headers or {})
    return headers


def heroku_get(path, api_key, extra_headers=None):
    response = _get(HEROKU_API + path, _heroku_headers(api_key, extra_headers), 30)
    # The error message names the URL, never the key.
    response.raise_for_status()
    return response.json()


def heroku_post(path, api_key, body):
    response = _post(HEROKU_API + path, _heroku_headers(api_key), 30, json=body)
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


def _status_problem(response):
    """None for a 200, else the status (and a redirect's path)."""
    if response.status_code == 200:
        return None
    problem = 'status %d' % response.status_code
    if response.headers.get('Location'):
        # The path only: an absolute Location would name the host.
        problem += ' to %s' % (urlsplit(response.headers['Location']).path or '/')
    return problem


def page_problem(response, spec):
    """None when a response is what `spec` asks for, else what's wrong."""
    problem = _status_problem(response)
    if problem:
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


def _dig(data, key):
    """data['a']['b'][0] for key 'a.b.0'; None where the path runs out."""
    for part in key.split('.'):
        if isinstance(data, dict):
            data = data.get(part)
        elif isinstance(data, list) and part.isdigit() and int(part) < len(data):
            data = data[int(part)]
        else:
            return None
    return data


def engine_problem(response, probe):
    """None when a solve's reply holds its answer (see ENGINE_PROBES), else
    what's wrong."""
    problem = _status_problem(response)
    if problem:
        return problem
    got = response.headers.get('Content-Type', '')
    if 'text' in probe:
        if not got.startswith(HTML):
            return 'content type %r, not %s' % (got, HTML)
        return None if probe['text'] in response.text else 'no answer (%r missing)' % probe['text']
    if not got.startswith('application/json'):
        return 'content type %r, not application/json' % got
    try:
        value = _dig(response.json(), probe['answer'])
    except ValueError:
        return 'reply is not JSON'
    if not value:
        return 'no answer (%s is empty)' % probe['answer']
    if probe.get('contains') and probe['contains'] not in str(value):
        return 'no answer (%s has no %r)' % (probe['answer'], probe['contains'])
    return None


def _checked(send, judge):
    """(problem, ms): problem is None when judge(send()) finds nothing wrong.

    One retry for any failure: right after a boot the router can still turn a
    request away, and a single lost response is not a broken page.
    """
    problem, ms = None, 0
    for attempt in range(2):
        if attempt:
            time.sleep(PAGE_RETRY_SECONDS)
        started = time.monotonic()
        try:
            response = send()
        except requests.RequestException as e:
            problem = type(e).__name__
            continue
        finally:
            ms = int((time.monotonic() - started) * 1000)
        problem = judge(response)
        if problem is None:
            return None, ms
    return problem, ms


def check_page(url, spec):
    """(problem, ms): problem is None when the page is what `spec` asks for."""
    return _checked(
        lambda: _get(url, {'User-Agent': USER_AGENT}, PAGE_TIMEOUT_SECONDS, allow_redirects=False),
        lambda response: page_problem(response, spec))


def check_engine(url, probe):
    """(problem, ms): problem is None when the solve answers (ENGINE_PROBES).
    A probe writes nothing, so its retry doesn't either."""
    return _checked(
        lambda: _post(url, {'User-Agent': USER_AGENT}, ENGINE_TIMEOUT_SECONDS,
                      json=probe.get('json'), data=probe.get('form')),
        lambda response: engine_problem(response, probe))


def check_engines(base, probes=None):
    """Runs each engine probe (ENGINE_PROBES unless given); returns a list of
    failure lines."""
    failures = []
    for probe in ENGINE_PROBES if probes is None else probes:
        label = 'POST %s' % probe['path']
        problem, ms = check_engine(base + probe['path'], probe)
        if problem:
            failures.append('%s: %s' % (label, problem))
            print('FAIL %s  %s' % (label, problem))
        else:
            print('ok   %s  %d ms' % (label, ms))
    return failures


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


def read_logs(app, api_key):
    """(text, problem): the app's last LOG_LINES log lines, oldest first.

    A log session only issues a URL to read them from; it changes nothing.
    That URL carries a token, so neither it nor an error naming it is ever
    printed: a problem is the error's type alone.
    """
    problem = None
    for attempt in range(2):
        if attempt:
            time.sleep(PAGE_RETRY_SECONDS)
        try:
            session = heroku_post('/apps/%s/log-sessions' % app, api_key, {'lines': LOG_LINES, 'tail': False})
            response = _get(session['logplex_url'], {'User-Agent': USER_AGENT}, LOG_READ_TIMEOUT_SECONDS)
        except (requests.RequestException, KeyError, TypeError, ValueError) as e:
            problem = 'log read: %s' % type(e).__name__
            continue
        if response.status_code != 200:
            problem = 'log read: status %d' % response.status_code
            continue
        return response.text, None
    return '', problem


def _fields(message):
    """A log line's key=value pairs, quotes taken off."""
    return {key: value.strip('"') for key, value in _FIELD.findall(message)}


def scan_logs(text, since):
    """(findings, oldest, scanned): one line per problem in the web dynos'
    log lines stamped at or after `since`, the oldest line's time (None with
    no lines) and how many lines were from `since` on.

    A finding names only what the code or Heroku wrote: an alert's check,
    severity and exception type, a traceback's exception type, a dyno error,
    or a router code with its method and path. Never a visitor's address,
    the query string, or an alert's message, which can hold what someone
    typed: the run logs of a public repo are public.
    """
    findings, oldest, scanned = [], None, 0
    waiting = {}    # dyno: index of its traceback's finding, until the exception line
    for raw in text.splitlines():
        match = _LOG_LINE.match(raw)
        if not match:
            continue
        stamp, source, dyno, message = match.groups()
        try:
            when = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        if oldest is None or when < oldest:
            oldest = when
        if when < since:
            continue
        scanned += 1
        at = '%s %s' % (when.strftime('%H:%M:%S'), dyno)
        if source == 'app' and dyno.startswith('web.'):
            if dyno in waiting and message.strip() and not message[:1].isspace():
                index = waiting.pop(dyno)
                ending = _EXCEPTION.match(message)
                if ending:
                    findings[index] += ' (%s)' % ending.group(1)
                    continue
            if message.startswith('Traceback (most recent call last)'):
                waiting[dyno] = len(findings)
                findings.append('%s: Traceback' % at)
            elif message.startswith('JJ_ALERT '):
                fields = _fields(message)
                if fields.get('sev') in LOG_ALERT_SEVS and fields.get('check') not in LOG_IGNORE_ALERTS:
                    finding = '%s: JJ_ALERT check=%s sev=%s' % (at, fields.get('check'), fields['sev'])
                    if fields.get('exc'):
                        finding += ' exc=%s' % fields['exc']
                    findings.append(finding)
        elif source == 'heroku' and dyno.startswith('web.'):
            error = _DYNO_ERROR.search(message)
            if error and error.group(1) in DYNO_ERRORS:
                findings.append('%s: Error %s (%s)' % (at, error.group(1), error.group(2)))
        elif source == 'heroku' and dyno == 'router':
            fields = _fields(message)
            if fields.get('at') == 'error' and fields.get('code') in ROUTER_ERRORS:
                path = urlsplit(fields.get('path', '')).path or '?'
                findings.append('%s: %s %s, %s %s' % (at, fields['code'], fields.get('desc', ''),
                                                      fields.get('method', ''), path))
    return findings, oldest, scanned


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
            if os.environ.get('DEPLOY_ENVIRONMENT') == 'staging':
                failures += check_engines(base)
            else:
                print('engine probes: staging deploys only')

    if not failures:
        print('deploy_check: all good')
        return 0
    for line in failures:
        print('::error::deploy_check: %s' % line)
    if running == sha:
        print('The release is already live. Look at `heroku logs --tail -a %s`; '
              'to go back, `heroku releases:rollback -a %s`.' % (app, app))
    return 1


def logs_main():
    """The log scan: the deploy job's last step, run even when a step before
    it failed, since the logs often say why."""
    api_key = os.environ.get('HEROKU_API_KEY', '')
    app = os.environ.get('HEROKU_APP', '')
    sha = os.environ.get('GITHUB_SHA', '')
    if not api_key or not app or not sha:
        print('::error::deploy_check logs needs HEROKU_API_KEY, HEROKU_APP and GITHUB_SHA')
        return 1
    try:
        release = latest_release(app, api_key)
        running = release_commit(app, api_key, release)
    except requests.RequestException as e:
        print('::error::deploy_check logs: Heroku API: %s' % e)
        return 1
    if running != sha:
        # Its logs belong to some other commit, so nothing was checked.
        print('::error::deploy_check logs: release v%s runs commit %s, not %s, so its logs were not '
              'checked' % (release['version'], (running or 'none')[:7], sha[:7]))
        return 1

    since = datetime.fromisoformat(release['created_at'])
    time.sleep(LOG_SETTLE_SECONDS)
    text, problem = read_logs(app, api_key)
    if problem:
        print('::error::deploy_check logs: %s, so release v%s\'s logs were not checked'
              % (problem, release['version']))
        return 1
    findings, oldest, scanned = scan_logs(text, since)
    if not scanned:
        # The checks' own requests leave router lines, so no line since the
        # release means the read went wrong: fail rather than pass having
        # checked nothing.
        print('::error::deploy_check logs: no log line since release v%s started, so nothing was checked'
              % release['version'])
        return 1
    if oldest > since:
        print('::warning::The last %d log lines reach back only to %s, after release v%s started '
              '(%s), so its first lines were not checked.' % (LOG_LINES, oldest.strftime('%H:%M:%S'),
                                                             release['version'], since.strftime('%H:%M:%S')))
    if not findings:
        print('log scan: %d lines since release v%s, nothing wrong' % (scanned, release['version']))
        return 0
    for line in findings[:LOG_MAX_REPORTED]:
        print('::error::deploy_check logs: %s' % line)
    if len(findings) > LOG_MAX_REPORTED:
        print('::error::deploy_check logs: and %d more' % (len(findings) - LOG_MAX_REPORTED))
    print('Times are UTC. The whole lines: `heroku logs -n %d -a %s`.' % (LOG_LINES, app))
    return 1


if __name__ == '__main__':
    if sys.argv[1:] == ['logs']:
        sys.exit(logs_main())
    if sys.argv[1:]:
        sys.exit('usage: python -m monitoring.deploy_check [logs]')
    sys.exit(main())
