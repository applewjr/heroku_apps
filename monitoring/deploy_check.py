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
2. Load every page in datasets/health_web.yaml (the hourly probe's list) and
   require a 200 with the page's marker on it. Latency is left to the hourly
   probe: the first requests after a boot are slow by design.

It only reports. By the time it fails, the release is already live.

Reads HEROKU_API_KEY, HEROKU_APP, SITE_URL and GITHUB_SHA (set by Actions on
every step) from the environment. Imports
only requests and yaml, so the deploy job installs two packages, not the app.
"""

import os
import sys
import time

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


def _get(url, headers, timeout):
    """Every network call goes through here, so tests can script the answers."""
    return requests.get(url, headers=headers, timeout=timeout)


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


def check_page(url, expect):
    """(problem, ms): problem is None when the page answers 200 with `expect`.

    One retry for any failure: right after a boot the router can still turn a
    request away, and a single lost response is not a broken page.
    """
    problem, ms = None, 0
    for attempt in range(2):
        if attempt:
            time.sleep(PAGE_RETRY_SECONDS)
        started = time.monotonic()
        try:
            response = _get(url, {'User-Agent': USER_AGENT}, PAGE_TIMEOUT_SECONDS)
        except requests.RequestException as e:
            problem = type(e).__name__
            continue
        finally:
            ms = int((time.monotonic() - started) * 1000)
        if response.status_code != 200:
            problem = 'status %d' % response.status_code
        elif expect and expect not in response.text:
            problem = 'marker %r missing' % expect
        else:
            return None, ms
    return problem, ms


def wait_for_site(base, timeout=BOOT_WAIT_SECONDS):
    """None once the home page answers 200, else what went wrong."""
    deadline = time.monotonic() + timeout
    while True:
        problem, _ = check_page(base + '/', None)
        if problem is None:
            return None
        if time.monotonic() >= deadline:
            return 'home page not answering after %ds (%s)' % (timeout, problem)
        time.sleep(POLL_SECONDS)


def check_pages(base, probes):
    """Checks each probe's page; returns a list of failure lines."""
    failures = []
    for name, spec in probes.items():
        problem, ms = check_page(base + spec['path'], spec.get('expect'))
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
        problem = wait_for_site(base)
        if problem:
            failures.append(problem)
        else:
            failures += check_pages(base, load_probes())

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
