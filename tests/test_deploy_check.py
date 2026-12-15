"""monitoring/deploy_check.py: the check the Deploy workflow runs after the push.

No network: every request goes through deploy_check._get or heroku_get, which
these tests script, and a fake clock stands in for waiting.
"""

import contextlib
import json
import re
import sys
from datetime import datetime

import pytest
import requests

from monitoring import deploy_check, run_checks


HTML_TYPE = 'text/html; charset=utf-8'


class _Resp:
    def __init__(self, status_code=200, text='', payload=None, headers=None, url=None):
        self.status_code = status_code
        self.text = text
        self._payload = payload
        self.headers = {'Content-Type': HTML_TYPE} if headers is None else headers
        self.url = url

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError('%d for url' % self.status_code)


class _Clock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def clock(monkeypatch):
    fake = _Clock()
    monkeypatch.setattr(deploy_check, 'time', fake)
    return fake


def _page(path, body=''):
    """A whole page for `path`: its canonical link, `body`, then </html>."""
    return '<html><head>%s</head><body>%s</body></html>' % (deploy_check.canonical_tag(path), body)


def _script_pages(monkeypatch, answers, redirects=None):
    """_get answers each page URL from a per-URL list; an exception is raised.
    `redirects`, if given, records each call's allow_redirects."""
    calls = []

    def fake_get(url, headers, timeout, allow_redirects=True):
        calls.append(url)
        if redirects is not None:
            redirects[url] = allow_redirects
        item = answers[url].pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(deploy_check, '_get', fake_get)
    return calls


def _dyno(version, state, name='web.1'):
    return {'name': name, 'type': 'web', 'state': state, 'release': {'version': version}}


def _script_dynos(monkeypatch, polls):
    """heroku_get('/apps/x/dynos') returns the next list from `polls`."""
    seq = list(polls)
    monkeypatch.setattr(deploy_check, 'heroku_get', lambda path, key, extra=None: seq.pop(0))
    return seq


def test_user_agent_matches_the_hourly_probe():
    # The dashboard views exclude this user agent; a different one would count
    # every deploy check as real visitors.
    assert deploy_check.USER_AGENT == run_checks.PROBE_USER_AGENT


HTML = deploy_check.HTML


def test_pages_pass_with_200_canonical_and_marker(monkeypatch, clock):
    redirects = {}
    _script_pages(monkeypatch, {
        'https://x/': [_Resp(text=_page('/', 'home'))],
        'https://x/smush': [_Resp(text=_page('/smush', 'Smush Solver'))],
    }, redirects)
    failures = deploy_check.check_pages('https://x', [
        {'path': '/', 'type': HTML, 'canonical': True},
        {'path': '/smush', 'type': HTML, 'canonical': True, 'expect': 'Smush Solver'},
    ])
    assert failures == []
    # A page must answer itself: a redirect isn't followed to something else.
    assert set(redirects.values()) == {False}


def test_page_missing_its_marker_fails(monkeypatch, clock):
    _script_pages(monkeypatch, {'https://x/smush': [_Resp(text=_page('/smush', 'oops'))] * 2})
    failures = deploy_check.check_pages('https://x', [{'path': '/smush', 'type': HTML, 'expect': 'Smush Solver'}])
    assert failures == ["/smush: marker 'Smush Solver' missing"]


def test_page_answering_non_200_fails(monkeypatch, clock):
    _script_pages(monkeypatch, {'https://x/': [_Resp(503), _Resp(500)]})
    failures = deploy_check.check_pages('https://x', [{'path': '/', 'type': HTML}])
    assert failures == ['/: status 500']


def test_a_redirect_fails_and_names_only_its_path(monkeypatch, clock, capsys):
    # Run logs are public: the redirect's host, which can be staging's
    # address, never shows.
    moved = _Resp(301, headers={'Location': 'https://some-host.example/smush/'})
    _script_pages(monkeypatch, {'https://x/smush': [moved, moved]})
    failures = deploy_check.check_pages('https://x', [{'path': '/smush', 'type': HTML}])
    assert failures == ['/smush: status 301 to /smush/']
    assert 'some-host' not in capsys.readouterr().out


def test_the_wrong_content_type_fails(monkeypatch, clock):
    text = _Resp(text='User-agent: *', headers={'Content-Type': HTML_TYPE})
    _script_pages(monkeypatch, {'https://x/robots.txt': [text, text]})
    failures = deploy_check.check_pages('https://x', [{'path': '/robots.txt', 'type': 'text/plain'}])
    assert failures == ["/robots.txt: content type 'text/html; charset=utf-8', not text/plain"]


def test_a_page_cut_short_fails(monkeypatch, clock):
    half = _Resp(text=_page('/ribbit')[:-7])
    _script_pages(monkeypatch, {'https://x/ribbit': [half, half]})
    failures = deploy_check.check_pages('https://x', [{'path': '/ribbit', 'type': HTML, 'canonical': True}])
    assert failures == ['/ribbit: page cut short (no </html>)']


def test_a_sitemap_page_showing_another_template_fails(monkeypatch, clock):
    # A 200 with the wrong page in it: the error page, or another page's
    # template, has no canonical link to this path.
    wrong = _Resp(text=_page('/wordle'))
    _script_pages(monkeypatch, {'https://x/quordle': [wrong, wrong]})
    failures = deploy_check.check_pages('https://x', [{'path': '/quordle', 'type': HTML, 'canonical': True}])
    assert failures == ['/quordle: not its own page (no canonical link to /quordle)']


def test_a_lost_response_is_retried_once(monkeypatch, clock):
    calls = _script_pages(monkeypatch, {
        'https://x/': [requests.ConnectionError('lost'), _Resp(text=_page('/'))],
    })
    failures = deploy_check.check_pages('https://x', [{'path': '/', 'type': HTML, 'canonical': True}])
    assert failures == []
    assert len(calls) == 2


def _sitemap(*paths):
    return _Resp(text='<urlset>%s</urlset>' % ''.join(
        '<url><loc>https://www.jamesapplewhite.com%s</loc></url>' % p for p in paths),
        headers={'Content-Type': 'application/xml'})


def test_the_sitemap_gives_its_paths(monkeypatch, clock):
    monkeypatch.setattr(deploy_check, 'SITEMAP_MIN_PAGES', 2)
    _script_pages(monkeypatch, {'https://x/sitemap.xml': [_sitemap('/', '/smush', '/smush')]})
    assert deploy_check.sitemap_paths('https://x') == (['/', '/smush'], None)


def test_the_sitemap_as_the_app_writes_it_gives_its_paths(client, monkeypatch, clock):
    # The real sitemap, namespace and all, through the XML parser.
    monkeypatch.setattr(deploy_check, '_get', lambda url, headers, timeout, allow_redirects=True:
                        _Resp(text=client.get('/sitemap.xml').get_data(as_text=True)))
    paths, problem = deploy_check.sitemap_paths('https://x')
    assert problem is None
    assert '/' in paths and '/smush' in paths


def test_a_sitemap_cut_short_gives_no_pages(monkeypatch, clock):
    # Enough <loc>s to clear the floor, but no closing </urlset>: a response
    # that broke off part way, not a sitemap to trust.
    monkeypatch.setattr(deploy_check, 'SITEMAP_MIN_PAGES', 2)
    whole = _sitemap('/', '/smush', '/ribbit').text
    calls = _script_pages(monkeypatch, {'https://x/sitemap.xml': [
        _Resp(text=whole[:-len('</urlset>')])] * 2})
    assert deploy_check.sitemap_paths('https://x') == ([], 'sitemap: not whole XML (cut short?)')
    assert len(calls) == 2   # retried once


def test_xml_that_is_not_a_sitemap_gives_no_pages(monkeypatch, clock):
    monkeypatch.setattr(deploy_check, 'SITEMAP_MIN_PAGES', 1)
    _script_pages(monkeypatch, {'https://x/sitemap.xml': [
        _Resp(text='<html><loc>https://x/smush</loc></html>')] * 2})
    assert deploy_check.sitemap_paths('https://x') == ([], 'sitemap: no <urlset>')


def test_a_shrunken_sitemap_fails(monkeypatch, clock):
    # A sitemap that broke mustn't quietly shrink what a deploy checks.
    monkeypatch.setattr(deploy_check, 'SITEMAP_MIN_PAGES', 3)
    _script_pages(monkeypatch, {'https://x/sitemap.xml': [_sitemap('/', '/smush')]})
    paths, problem = deploy_check.sitemap_paths('https://x')
    assert paths == ['/', '/smush']
    assert problem == 'sitemap lists 2 pages, fewer than 3: is it broken?'


def test_the_pages_are_the_sitemap_the_probes_and_the_extras(monkeypatch):
    probes = {'home': {'path': '/', 'expect': 'hero'},
              'gtp': {'path': '/guess_the_phrase', 'expect': 'bank-ok'},
              'yt': {'path': '/youtube_trending'}}
    extras = [{'path': '/robots.txt', 'type': 'text/plain'}, {'path': '/puzzle?day={utc_day}'},
              {'path': '/'}]
    pages = deploy_check.pages_to_check(['/', '/guess_the_phrase'], probes, extras,
                                        today=deploy_check.datetime(2026, 12, 13).date())
    assert pages == [
        {'path': '/', 'type': HTML, 'canonical': True, 'expect': 'hero'},
        {'path': '/guess_the_phrase', 'type': HTML, 'canonical': True, 'expect': 'bank-ok'},
        {'path': '/youtube_trending', 'type': HTML},
        {'path': '/robots.txt', 'type': 'text/plain'},
        {'path': '/puzzle?day=2026-12-13'},
    ]


def test_the_shipped_extras_are_well_formed():
    for extra in deploy_check.EXTRA_PAGES:
        assert extra['path'].startswith('/'), extra
        assert set(extra) <= {'path', 'type'}, extra
        extra['path'].format(utc_day='2026-12-13')


class _ClientResp:
    """A test-client response as requests would hand it over."""
    def __init__(self, resp, url):
        self.status_code = resp.status_code
        self.headers = resp.headers
        self.text = resp.get_data().decode('utf-8', 'replace')   # the font and icon too
        self.url = url

    def json(self):
        return json.loads(self.text)


def test_every_page_the_deploy_check_loads_passes_it_on_this_code(client, monkeypatch, clock):
    # The deploy check's own rules, against the app as built here: a page that
    # would turn every deploy red (no canonical link, a redirect, the wrong
    # type, a marker gone) fails here first. Pages the test client can't
    # draw (tests/test_routes.py NOT_SMOKED) are left out.
    from test_routes import NOT_SMOKED

    def fake_get(url, headers, timeout, allow_redirects=True):
        resp = client.get(url[len('https://x'):], headers=headers, follow_redirects=allow_redirects)
        return _ClientResp(resp, url)

    monkeypatch.setattr(deploy_check, '_get', fake_get)
    sitemap, problem = deploy_check.sitemap_paths('https://x')
    assert problem is None
    pages = [spec for spec in deploy_check.pages_to_check(sitemap, deploy_check.load_probes())
             if spec['path'].split('?')[0] not in NOT_SMOKED]
    assert len(pages) > len(sitemap)
    assert deploy_check.check_pages('https://x', pages) == []


def test_a_site_url_that_redirects_is_followed_once_without_naming_it(monkeypatch, clock, capsys):
    # The app's own hops (app.py): http to https, the bare domain to www.
    _script_pages(monkeypatch, {'http://some-host.example/': [
        _Resp(text='home', url='https://www.some-host.example/')]})
    assert deploy_check.wait_for_site('http://some-host.example') == (None, 'https://www.some-host.example')
    out = capsys.readouterr().out
    assert '::warning::SITE_URL redirects' in out
    assert 'some-host' not in out


def test_a_site_url_that_redirects_to_another_host_fails_at_once(monkeypatch, clock, capsys):
    # Say staging's SITE_URL forwarded to prod: prod answering proves nothing
    # about the release just pushed to staging.
    calls = _script_pages(monkeypatch, {'https://staging.some-host.example/': [
        _Resp(text='home', url='https://www.some-host.example/')]})
    problem, base = deploy_check.wait_for_site('https://staging.some-host.example')
    assert problem.startswith('SITE_URL redirects to another host')
    assert 'some-host' not in problem
    assert base == 'https://staging.some-host.example'
    assert len(calls) == 1 and clock.now == 0   # did not keep polling


def test_release_wait_passes_once_new_dynos_are_up(monkeypatch, clock):
    left = _script_dynos(monkeypatch, [
        [_dyno(41, 'up')],          # old release still serving
        [_dyno(42, 'starting')],
        [_dyno(42, 'up')],
    ])
    assert deploy_check.wait_for_release('app', 'key', 42) is None
    assert left == []


def test_release_wait_fails_at_once_on_a_crash(monkeypatch, clock):
    left = _script_dynos(monkeypatch, [[_dyno(42, 'crashed')], [_dyno(42, 'up')]])
    problem = deploy_check.wait_for_release('app', 'key', 42)
    assert problem == 'web.1 crashed on release v42'
    assert len(left) == 1  # did not keep polling
    assert clock.now == 0


def test_release_wait_times_out_on_the_old_release(monkeypatch, clock):
    monkeypatch.setattr(deploy_check, 'heroku_get', lambda path, key, extra=None: [_dyno(41, 'up')])
    problem = deploy_check.wait_for_release('app', 'key', 42, timeout=60)
    assert problem == 'release v42 not up after 60s (web.1 v41 up)'


SHA = 'a' * 40


def _release_on(monkeypatch, commit, waited=None):
    """Heroku's latest release is v42, running `commit`; dynos come up fine."""
    monkeypatch.setenv('HEROKU_API_KEY', 'k')
    monkeypatch.setenv('HEROKU_APP', 'some-app')
    monkeypatch.setenv('GITHUB_SHA', SHA)
    monkeypatch.setattr(deploy_check, 'latest_release',
                        lambda app, key: {'version': 42, 'slug': {'id': 's1'}})
    monkeypatch.setattr(deploy_check, 'release_commit', lambda app, key, release: commit)
    monkeypatch.setattr(deploy_check, 'wait_for_release',
                        lambda app, key, v: (waited.append(v) if waited is not None else None))


def test_release_commit_reads_the_slug(monkeypatch):
    asked = []
    monkeypatch.setattr(deploy_check, 'heroku_get',
                        lambda path, key, extra=None: asked.append(path) or {'commit': SHA})
    assert deploy_check.release_commit('app', 'k', {'slug': {'id': 's1'}}) == SHA
    assert asked == ['/apps/app/slugs/s1']
    assert deploy_check.release_commit('app', 'k', {'slug': None}) is None


def test_main_fails_when_the_latest_release_runs_another_commit(monkeypatch, capsys):
    # A push that changed nothing (say after a rollback) makes no new release,
    # so the latest one runs an older commit and must not be checked as ours.
    waited = []
    _release_on(monkeypatch, 'b' * 40, waited)
    monkeypatch.setenv('SITE_URL', 'https://x/')
    assert deploy_check.main() == 1
    out = capsys.readouterr().out
    assert 'release v42 runs commit bbbbbbb, not aaaaaaa' in out
    assert waited == []
    assert 'already live' not in out


def _site(monkeypatch, sitemap, pages):
    """SITE_URL https://x/ with this sitemap, these pages, no extras."""
    monkeypatch.setenv('SITE_URL', 'https://x/')
    monkeypatch.setattr(deploy_check, 'SITEMAP_MIN_PAGES', 1)
    monkeypatch.setattr(deploy_check, 'EXTRA_PAGES', [])
    answers = {'https://x/': [_Resp(text=_page('/'))], 'https://x/sitemap.xml': sitemap}
    answers.update(pages)
    return _script_pages(monkeypatch, answers)


def test_main_checks_every_sitemap_page(monkeypatch, clock, capsys):
    # /ribbit has no probe: the sitemap alone puts it in the check.
    _release_on(monkeypatch, SHA)
    monkeypatch.setattr(deploy_check, 'load_probes', lambda: {'smush': {'path': '/smush', 'expect': 'Smush Solver'}})
    calls = _site(monkeypatch, [_sitemap('/', '/smush', '/ribbit')], {
        'https://x/': [_Resp(text=_page('/'))] * 2,     # the boot wait, then the page check
        'https://x/smush': [_Resp(text=_page('/smush', 'Smush Solver'))],
        'https://x/ribbit': [_Resp(text=_page('/ribbit'))],
    })
    assert deploy_check.main() == 0
    assert 'deploy_check: all good' in capsys.readouterr().out
    assert calls == ['https://x/', 'https://x/sitemap.xml', 'https://x/', 'https://x/smush', 'https://x/ribbit']


def test_main_fails_and_names_the_rollback_when_a_page_breaks(monkeypatch, clock, capsys):
    _release_on(monkeypatch, SHA)
    monkeypatch.setattr(deploy_check, 'load_probes', lambda: {'smush': {'path': '/smush', 'expect': 'Smush Solver'}})
    _site(monkeypatch, [_sitemap('/smush')], {
        'https://x/smush': [_Resp(text=_page('/smush', 'oops'))] * 2,
    })
    assert deploy_check.main() == 1
    out = capsys.readouterr().out
    assert "::error::deploy_check: /smush: marker 'Smush Solver' missing" in out
    assert 'heroku releases:rollback -a some-app' in out


def test_main_still_checks_the_probes_when_the_sitemap_is_broken(monkeypatch, clock, capsys):
    _release_on(monkeypatch, SHA)
    monkeypatch.setattr(deploy_check, 'load_probes', lambda: {'smush': {'path': '/smush', 'expect': 'Smush Solver'}})
    calls = _site(monkeypatch, [_Resp(500)] * 2, {
        'https://x/smush': [_Resp(text=_page('/smush', 'Smush Solver'))],
    })
    assert deploy_check.main() == 1
    out = capsys.readouterr().out
    assert '::error::deploy_check: sitemap: status 500' in out
    assert 'ok   /smush' in out
    assert calls.count('https://x/smush') == 1


def test_main_skips_pages_with_a_warning_when_site_url_is_unset(monkeypatch, capsys):
    waited = []
    _release_on(monkeypatch, SHA, waited)
    monkeypatch.delenv('SITE_URL', raising=False)
    assert deploy_check.main() == 0
    assert waited == [42]
    assert '::warning::SITE_URL is not set' in capsys.readouterr().out


# --- engine probes (staging deploys only) -----------------------------------

def _json_resp(payload, status=200):
    return _Resp(status, text=json.dumps(payload), payload=payload, headers={'Content-Type': 'application/json'})


def test_an_engine_probe_needs_its_answer():
    deep = {'path': '/firsts', 'json': {}, 'answer': 'clues.0.items'}
    assert deploy_check.engine_problem(_json_resp({'clues': [{'items': ['CAT']}]}), deep) is None
    assert deploy_check.engine_problem(_json_resp({'clues': [{'items': []}]}), deep) == \
        'no answer (clues.0.items is empty)'
    assert deploy_check.engine_problem(_json_resp({'clues': []}), deep) == 'no answer (clues.0.items is empty)'
    assert deploy_check.engine_problem(_json_resp({'error': 'no data'}, 503), deep) == 'status 503'
    # Wordle's errors come back as a 200 too.
    pick = {'path': '/wordle', 'json': {}, 'answer': 'final_out1', 'contains': 'Pick'}
    assert deploy_check.engine_problem(_json_resp({'final_out1': 'No words found'}), pick) == \
        "no answer (final_out1 has no 'Pick')"
    page = {'path': '/fixer', 'form': {}, 'text': 'class="result-word"'}
    assert deploy_check.engine_problem(_Resp(text='<div class="result-word">x</div>'), page) is None
    assert deploy_check.engine_problem(_Resp(text='<p>none</p>'), page) == \
        'no answer (\'class="result-word"\' missing)'
    assert deploy_check.engine_problem(_Resp(text='{}', headers={'Content-Type': 'text/plain'}), deep) == \
        "content type 'text/plain', not application/json"


@pytest.mark.parametrize('environment, posted', [('staging', True), ('prod', False), (None, False)])
def test_engine_probes_run_on_staging_deploys_only(monkeypatch, clock, capsys, environment, posted):
    # Never on prod: a solve loads data the app otherwise frees or never loads.
    _release_on(monkeypatch, SHA)
    if environment:
        monkeypatch.setenv('DEPLOY_ENVIRONMENT', environment)
    else:
        monkeypatch.delenv('DEPLOY_ENVIRONMENT', raising=False)
    monkeypatch.setattr(deploy_check, 'load_probes', lambda: {})
    monkeypatch.setattr(deploy_check, 'ENGINE_PROBES', [{'path': '/chainle', 'json': {'clues': ['a']},
                                                         'answer': 'suggestions'}])
    _site(monkeypatch, [_sitemap('/chainle')], {'https://x/chainle': [_Resp(text=_page('/chainle'))]})
    posts = []

    def fake_post(url, headers, timeout, json=None, data=None):
        posts.append((url, json, headers['User-Agent']))
        return _json_resp({'suggestions': [{'word': 'BLANKET'}]})

    monkeypatch.setattr(deploy_check, '_post', fake_post)
    assert deploy_check.main() == 0
    assert posts == ([('https://x/chainle', {'clues': ['a']}, 'jj-healthcheck')] if posted else [])
    out = capsys.readouterr().out
    assert ('ok   POST /chainle' in out) == posted


_WRITE = re.compile(r'^\s*(INSERT|UPDATE|DELETE|REPLACE)\b', re.I)


class _RecordingCursor:
    """A cursor that answers every read with nothing and keeps every
    statement, so a solve that would write when a row is missing shows it."""
    rowcount = 0
    lastrowid = None
    description = None

    def __init__(self, seen):
        self.seen = seen

    def execute(self, sql, params=None):
        self.seen.append(sql)

    def executemany(self, sql, rows):
        self.seen.append(sql)

    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def fetchmany(self, size=None):
        return []

    def close(self):
        pass

    def __iter__(self):
        return iter(())


class _RecordingConn:
    def __init__(self, seen):
        self.seen = seen

    def cursor(self, *args, **kwargs):
        return _RecordingCursor(self.seen)

    def commit(self):
        self.seen.append('COMMIT')

    def rollback(self):
        pass

    def close(self):
        pass


@pytest.fixture
def recorded_sql(flask_app, monkeypatch):
    """Every statement the app sends, from every module that opens a cursor."""
    import extensions

    seen = []

    @contextlib.contextmanager
    def recording(*args, **kwargs):
        conn = _RecordingConn(seen)
        yield conn, conn.cursor()

    for name, module in list(sys.modules.items()):
        if (name.startswith('routes.') or name in ('crowd', 'extensions', 'helpers')) \
                and hasattr(module, 'db_cursor'):
            monkeypatch.setattr(module, 'db_cursor', recording)
    monkeypatch.setattr(extensions, 'get_db_connection', lambda *args, **kwargs: _RecordingConn(seen))
    return seen


def _writes(client, recorded_sql, capsys, probe):
    """(reply, what the probe wrote or tried to): statements that write, rows
    queued for the write-behind drain, and write alerts. The last catch a
    write that gave up on the recorder's empty reads (Semantle's waits on a
    lock first)."""
    import extensions

    headers = {'User-Agent': deploy_check.USER_AGENT}
    if 'form' in probe:
        resp = client.post(probe['path'], data=probe['form'], headers=headers)
    else:
        resp = client.post(probe['path'], json=probe['json'], headers=headers)
    wrote = [sql for sql in recorded_sql if sql == 'COMMIT' or _WRITE.match(sql)]
    wrote += ['queued: %s' % (sql,) for sql, _params in list(extensions._log_queue.queue)]
    wrote += re.findall(r'check=\S*(?:log|write)\S*_failed', capsys.readouterr().out)
    return resp, wrote


@pytest.mark.parametrize('probe', deploy_check.ENGINE_PROBES, ids=lambda probe: probe['path'])
def test_every_engine_probe_answers_and_writes_nothing_on_this_code(client, recorded_sql, capsys, probe):
    # Staging shares prod's database, so a probe must leave no row behind.
    # And its expectation must hold on this code and these data files, or
    # every staging deploy would go red.
    resp, wrote = _writes(client, recorded_sql, capsys, probe)
    assert deploy_check.engine_problem(_ClientResp(resp, probe['path']), probe) is None, \
        resp.get_data(as_text=True)[:300]
    assert wrote == []


@pytest.mark.parametrize('probe', [
    {'path': '/wordiply', 'json': {'search_string': 'ab', 'first_solve': True}},     # logs a use
    {'path': '/semantle', 'json': {'rows': [{'word': 'house', 'score': '100.00'}]}},  # pins the answer
], ids=['first_solve', 'semantle_answer'])
def test_the_write_check_sees_a_solve_that_writes(client, recorded_sql, capsys, probe):
    # So a green probe test means the probes write nothing, not that the
    # check is deaf.
    _resp, wrote = _writes(client, recorded_sql, capsys, probe)
    assert wrote


# --- the log scan (python -m monitoring.deploy_check logs) --------------------

RELEASE_AT = '2026-12-13T18:00:00Z'


def _at(second, rest):
    return '2026-12-13T18:00:%02d.000000+00:00 %s' % (second, rest)


LOG = '\n'.join([
    '2026-12-13T17:59:59.000000+00:00 app[web.1]: JJ_ALERT check=before_the_release sev=crit',
    _at(1, 'app[web.1]: JJ_ALERT check=chainle_board_read_failed sev=warn exc=ProgrammingError '
           'msg="1054 (42S22): Unknown column \'secret_text\'"'),
    _at(2, 'app[web.1]: JJ_ALERT check=feedback_new sev=info msg="hello there"'),
    _at(2, 'app[web.1]: JJ_ALERT check=feedback_flood sev=warn referrer=x'),
    _at(2, 'app[web.1]: JJ_ALERT check=js_error sev=warn path=/about kind=error at=1:1 '
           'browser="iOS 17 Safari" msg="TypeError: x"'),
    _at(3, 'app[scheduler.4321]: JJ_ALERT check=youtube_trending_today sev=crit'),
    _at(4, 'app[web.1]: 2026-12-13 18:00:04,000 ERROR: Exception on /smush [POST]'),
    _at(4, 'app[web.1]: Traceback (most recent call last):'),
    _at(4, 'app[web.1]:   File "/app/routes/smush.py", line 1, in solve'),
    _at(4, "app[web.1]: KeyError: 'typed by someone'"),
    _at(5, 'heroku[web.1]: Process running mem=600M(117.2%)'),
    _at(5, 'heroku[web.1]: Error R14 (Memory quota exceeded)'),
    _at(6, 'heroku[web.1]: Error R12 (Exit timeout)'),
    _at(7, 'heroku[router]: at=error code=H12 desc="Request timeout" method=POST path="/circuits?q=private" '
           'host=staging.example request_id=abc fwd="203.0.113.9" dyno=web.1 connect=0ms service=30000ms '
           'status=503 bytes=0 protocol=https'),
    _at(8, 'heroku[router]: at=info method=GET path="/" host=staging.example fwd="203.0.113.9" dyno=web.1 '
           'status=200 bytes=10 protocol=https'),
]) + '\n'


def test_the_log_scan_finds_what_went_wrong_since_the_release():
    since = datetime.fromisoformat(RELEASE_AT)
    findings, oldest, scanned = deploy_check.scan_logs(LOG, since)
    assert findings == [
        '18:00:01 web.1: JJ_ALERT check=chainle_board_read_failed sev=warn exc=ProgrammingError',
        '18:00:04 web.1: Traceback (KeyError)',
        '18:00:05 web.1: Error R14 (Memory quota exceeded)',
        '18:00:07 router: H12 Request timeout, POST /circuits',
    ]
    assert oldest < since and scanned == 14
    # Run logs are public: nothing a visitor typed or sent from shows.
    for private in ('secret_text', 'typed by someone', '203.0.113.9', 'staging.example', 'private'):
        assert private not in '\n'.join(findings)


def test_a_traceback_with_no_exception_line_after_it_still_counts():
    # Another thread's line can land before the exception's: it is read as
    # itself, and the traceback stays reported.
    log = '\n'.join([
        _at(1, 'app[web.1]: Traceback (most recent call last):'),
        _at(1, 'app[web.1]:   File "/app/x.py", line 1, in y'),
        _at(2, 'app[web.1]: JJ_ALERT check=gtp_board_read_failed sev=warn exc=OperationalError'),
    ])
    findings, _, _ = deploy_check.scan_logs(log, datetime.fromisoformat(RELEASE_AT))
    assert findings == ['18:00:01 web.1: Traceback',
                        '18:00:02 web.1: JJ_ALERT check=gtp_board_read_failed sev=warn exc=OperationalError']


SESSION_URL = 'https://logs.example/sessions/abc?srv=1&sig=SECRET-TOKEN'


def _logs_release(monkeypatch, commit=SHA):
    monkeypatch.setenv('HEROKU_API_KEY', 'k')
    monkeypatch.setenv('HEROKU_APP', 'some-app')
    monkeypatch.setenv('GITHUB_SHA', SHA)
    monkeypatch.setattr(deploy_check, 'latest_release',
                        lambda app, key: {'version': 42, 'slug': {'id': 's1'}, 'created_at': RELEASE_AT})
    monkeypatch.setattr(deploy_check, 'release_commit', lambda app, key, release: commit)


def _log_session(monkeypatch, answers):
    """heroku_post hands out SESSION_URL; reading it gives the next answer."""
    asked = []

    def fake_post(path, key, body):
        asked.append((path, body))
        return {'logplex_url': SESSION_URL}

    monkeypatch.setattr(deploy_check, 'heroku_post', fake_post)
    _script_pages(monkeypatch, {SESSION_URL: list(answers)})
    return asked


def test_the_log_scan_fails_on_what_it_finds_without_naming_the_session(monkeypatch, clock, capsys):
    _logs_release(monkeypatch)
    asked = _log_session(monkeypatch, [_Resp(text=LOG)])
    assert deploy_check.logs_main() == 1
    assert asked == [('/apps/some-app/log-sessions', {'lines': 1500, 'tail': False})]
    out = capsys.readouterr().out
    assert '::error::deploy_check logs: 18:00:05 web.1: Error R14 (Memory quota exceeded)' in out
    assert 'SECRET-TOKEN' not in out and 'logs.example' not in out
    assert clock.now >= deploy_check.LOG_SETTLE_SECONDS


def test_a_clean_log_passes(monkeypatch, clock, capsys):
    _logs_release(monkeypatch)
    _log_session(monkeypatch, [_Resp(text=_at(1, 'heroku[router]: at=info method=GET path="/" status=200'))])
    assert deploy_check.logs_main() == 0
    assert 'nothing wrong' in capsys.readouterr().out


def test_a_log_that_cant_be_read_fails_without_naming_the_session(monkeypatch, clock, capsys):
    # Checked nothing is not the same as found nothing.
    _logs_release(monkeypatch)
    lost = requests.ConnectionError('Max retries exceeded with url: ' + SESSION_URL)
    _log_session(monkeypatch, [lost, lost])
    assert deploy_check.logs_main() == 1
    out = capsys.readouterr().out
    assert '::error::deploy_check logs: log read: ConnectionError' in out
    assert 'SECRET-TOKEN' not in out


@pytest.mark.parametrize('text', [
    '',
    # Lines, but none since the release: its own were never read.
    '2026-12-13T17:59:59.000000+00:00 heroku[router]: at=info method=GET path="/" status=200\n',
], ids=['empty', 'only_older_lines'])
def test_a_log_with_nothing_since_the_release_fails(monkeypatch, clock, capsys, text):
    _logs_release(monkeypatch)
    _log_session(monkeypatch, [_Resp(text=text)])
    assert deploy_check.logs_main() == 1
    assert 'no log line since release v42 started' in capsys.readouterr().out


def test_the_log_scan_fails_on_a_release_of_another_commit(monkeypatch, clock, capsys):
    # Those logs belong to some other commit: reading them would check nothing.
    _logs_release(monkeypatch, commit='b' * 40)
    monkeypatch.setattr(deploy_check, 'heroku_post', lambda *args: pytest.fail('read the logs'))
    assert deploy_check.logs_main() == 1
    assert 'release v42 runs commit bbbbbbb, not aaaaaaa' in capsys.readouterr().out
