"""monitoring/deploy_check.py: the check the Deploy workflow runs after the push.

No network: every request goes through deploy_check._get or heroku_get, which
these tests script, and a fake clock stands in for waiting.
"""

import pytest
import requests

from monitoring import deploy_check, run_checks


class _Resp:
    def __init__(self, status_code=200, text='', payload=None):
        self.status_code = status_code
        self.text = text
        self._payload = payload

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


def _script_pages(monkeypatch, answers):
    """_get answers each page URL from a per-URL list; an exception is raised."""
    calls = []

    def fake_get(url, headers, timeout):
        calls.append(url)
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


def test_pages_pass_with_200_and_marker(monkeypatch, clock):
    _script_pages(monkeypatch, {
        'https://x/': [_Resp(text='JJ Apps home')],
        'https://x/smush': [_Resp(text='Smush Solver')],
    })
    failures = deploy_check.check_pages('https://x', {
        'home': {'path': '/', 'expect': 'JJ Apps'},
        'smush': {'path': '/smush', 'expect': 'Smush Solver'},
    })
    assert failures == []


def test_page_missing_its_marker_fails(monkeypatch, clock):
    _script_pages(monkeypatch, {'https://x/smush': [_Resp(text='oops'), _Resp(text='oops')]})
    failures = deploy_check.check_pages('https://x', {'smush': {'path': '/smush', 'expect': 'Smush Solver'}})
    assert failures == ["/smush: marker 'Smush Solver' missing"]


def test_page_answering_non_200_fails(monkeypatch, clock):
    _script_pages(monkeypatch, {'https://x/': [_Resp(503), _Resp(500)]})
    failures = deploy_check.check_pages('https://x', {'home': {'path': '/', 'expect': 'JJ Apps'}})
    assert failures == ['/: status 500']


def test_a_lost_response_is_retried_once(monkeypatch, clock):
    calls = _script_pages(monkeypatch, {
        'https://x/': [requests.ConnectionError('lost'), _Resp(text='JJ Apps')],
    })
    failures = deploy_check.check_pages('https://x', {'home': {'path': '/', 'expect': 'JJ Apps'}})
    assert failures == []
    assert len(calls) == 2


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


def test_main_fails_and_names_the_rollback_when_a_page_breaks(monkeypatch, clock, capsys):
    _release_on(monkeypatch, SHA)
    monkeypatch.setenv('SITE_URL', 'https://x/')
    monkeypatch.setattr(deploy_check, 'load_probes', lambda: {'smush': {'path': '/smush', 'expect': 'Smush Solver'}})
    _script_pages(monkeypatch, {
        'https://x/': [_Resp(text='JJ Apps')],
        'https://x/smush': [_Resp(text='oops'), _Resp(text='oops')],
    })
    assert deploy_check.main() == 1
    out = capsys.readouterr().out
    assert "::error::deploy_check: /smush: marker 'Smush Solver' missing" in out
    assert 'heroku releases:rollback -a some-app' in out


def test_main_skips_pages_with_a_warning_when_site_url_is_unset(monkeypatch, capsys):
    waited = []
    _release_on(monkeypatch, SHA, waited)
    monkeypatch.delenv('SITE_URL', raising=False)
    assert deploy_check.main() == 0
    assert waited == [42]
    assert '::warning::SITE_URL is not set' in capsys.readouterr().out
