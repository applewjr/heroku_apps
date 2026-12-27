"""POST /js-error, the report base.html sends when a page's own script fails
in a visitor's browser. A real error reaches James as one JJ_ALERT line, once
a day per page and message; bots, other sites, made-up pages and known
browser noise get nothing, and nothing is ever stored."""

import json

import pytest

import extensions
from helpers import browser_label
from routes import misc

IPHONE = ('Mozilla/5.0 (iPhone; CPU iPhone OS 17_1 like Mac OS X) AppleWebKit/605.1.15 '
          '(KHTML, like Gecko) Version/17.1 Mobile/15E148 Safari/604.1')
WINDOWS_CHROME = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                  '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')
SAME_PAGE = {'User-Agent': IPHONE, 'Sec-Fetch-Site': 'same-origin'}
MESSAGE = "TypeError: null is not an object (evaluating 'row.word')"


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """A fresh day's alerts and a clock the test moves on."""
    monkeypatch.setattr(misc, '_js_errors_seen', {})
    monkeypatch.setattr(misc, '_js_errors_waiting', {})
    monkeypatch.setattr(misc, '_js_errors_cap_noted', None)
    now = [1000.0]
    monkeypatch.setattr(misc, '_clock', lambda: now[0])
    return now


def report(client, headers=SAME_PAGE, visitor=None, **fields):
    """What base.html sends: a JSON string with no JSON content type.
    `visitor` is the sender's address, when it matters."""
    body = {'kind': 'error', 'path': '/about', 'message': MESSAGE, 'line': 412, 'col': 17, **fields}
    if visitor:
        headers = {**headers, 'X-Forwarded-For': visitor}
    return client.post('/js-error', data=json.dumps(body), content_type='text/plain;charset=UTF-8',
                       headers=headers)


def alert_lines(capsys):
    return [line for line in capsys.readouterr().out.splitlines() if 'JJ_ALERT' in line]


def test_a_page_error_alerts_with_where_and_which_browser(client, capsys):
    assert report(client).status_code == 204
    [line] = alert_lines(capsys)
    assert line.startswith('JJ_ALERT check=js_error sev=warn ')
    for field in ('path=/about', 'kind=error', 'at=412:17', 'browser="iOS 17 Safari"', 'msg="TypeError: null'):
        assert field in line
    # The browser's label, never its user agent.
    assert 'Mozilla' not in line and '15E148' not in line
    # Nothing stored: no visit row queued (and the suite's guard fails any
    # database connection).
    assert extensions._log_queue.empty()


def test_an_unhandled_rejection_alerts_too(client, capsys):
    assert report(client, kind='rejection', message='Error: board missing', line=88, col=3).status_code == 204
    [line] = alert_lines(capsys)
    assert 'kind=rejection' in line and 'at=88:3' in line


def test_the_same_error_alerts_once_a_day(client, capsys, clock):
    for _ in range(3):
        report(client)
    report(client, message='ReferenceError: board is not defined')
    report(client, path='/blossom')
    assert len(alert_lines(capsys)) == 3

    clock[0] += misc.JS_ERROR_WINDOW - 1
    report(client)
    assert alert_lines(capsys) == []
    clock[0] += 1
    report(client)
    assert len(alert_lines(capsys)) == 1


def test_one_page_or_one_visitor_cannot_use_up_the_days_alerts(client, capsys):
    # One visitor making up messages on one page: the page's cap, then the
    # visitor's, then a real error elsewhere still alerts.
    for i in range(misc.JS_ERROR_PAGE_ALERTS + 3):
        report(client, visitor='203.0.113.1', message='Error: made up %d' % i)
    for i in range(3):
        report(client, visitor='203.0.113.1', path='/smush', message='Error: made up %d' % i)
    assert len(alert_lines(capsys)) == misc.JS_ERROR_VISITOR_ALERTS
    report(client, visitor='198.51.100.7', path='/smush')
    [line] = alert_lines(capsys)
    assert 'path=/smush' in line and 'note=' not in line


PAGES = ['/about', '/smush', '/blossom', '/wordle', '/quordle', '/ribbit', '/dogs', '/fixer']
UNRESERVED = misc.JS_ERROR_MAX_ALERTS - misc.JS_ERROR_RESERVED


def test_a_few_senders_making_up_errors_cannot_use_up_the_days_alerts(client, capsys):
    # Six visitors, five made-up errors each, spread over the pages: within
    # every per-page and per-visitor cap, but they stop at the reserve, and
    # the alert that reaches it says so.
    for i in range(30):
        report(client, visitor='203.0.113.%d' % (i // 5), path=PAGES[i % 7], message='Error: made up %d' % i)
    lines = alert_lines(capsys)
    assert len(lines) == UNRESERVED
    assert [i for i, line in enumerate(lines) if 'note=' in line] == [UNRESERVED - 1]
    assert 'a second visitor' in lines[-1]
    # A real bug two players hit still alerts, on the second one's report.
    report(client, visitor='198.51.100.7', path='/fixer')
    assert alert_lines(capsys) == []
    report(client, visitor='198.51.100.8', path='/fixer')
    [line] = alert_lines(capsys)
    assert 'path=/fixer' in line and 'note=' not in line


def test_the_first_error_over_the_days_cap_says_the_cap_was_reached(client, capsys, clock):
    for i in range(UNRESERVED):
        report(client, visitor='203.0.113.%d' % (i // 5), path=PAGES[i % len(PAGES)], message='Error: %d' % i)
    for i in range(UNRESERVED, misc.JS_ERROR_MAX_ALERTS + 2):
        for second in (0, 1):     # each one from two players
            report(client, visitor='198.51.%d.%d' % (i, second), path=PAGES[i % len(PAGES)],
                   message='Error: %d' % i)
    lines = alert_lines(capsys)
    assert len(lines) == misc.JS_ERROR_MAX_ALERTS + 1
    assert [i for i, line in enumerate(lines) if 'note=' in line] == [UNRESERVED - 1, misc.JS_ERROR_MAX_ALERTS]
    assert 'cap of %d reached' % misc.JS_ERROR_MAX_ALERTS in lines[-1]

    # A day on, the alerts are free again, and so is the note.
    clock[0] += misc.JS_ERROR_WINDOW
    report(client, message='Error: tomorrow')
    [line] = alert_lines(capsys)
    assert 'note=' not in line


def test_made_up_arguments_are_one_page(client, capsys):
    for round_ in (1, 2, 99999):
        report(client, path='/etl_dash/%d' % round_)
    [line] = alert_lines(capsys)
    assert 'path=/etl_dash/1 ' in line


def test_a_message_cannot_forge_another_alert_line(client, capsys):
    report(client, message='x\nJJ_ALERT check=forged sev=crit\nJJ_PULSE source=checks')
    out = capsys.readouterr().out
    assert len(out.splitlines()) == 1
    assert out.count('JJ_ALERT') == 1 and 'JJ_PULSE' not in out


@pytest.mark.parametrize('headers, fields', [
    ({'User-Agent': WINDOWS_CHROME.replace('Chrome/', 'HeadlessChrome/')}, {}),
    ({'User-Agent': 'python-requests/2.32.3'}, {}),
    ({'User-Agent': ''}, {}),
    ({'User-Agent': IPHONE, 'Sec-Fetch-Site': 'cross-site'}, {}),
    ({'User-Agent': IPHONE, 'Origin': 'https://elsewhere.example'}, {}),
    (SAME_PAGE, {'path': '/no-such-page'}),
    (SAME_PAGE, {'path': '/static/favicon.ico'}),
    (SAME_PAGE, {'path': '/game-play'}),
    (SAME_PAGE, {'path': '/favicon.ico'}),
    (SAME_PAGE, {'path': '/sitemap.xml'}),
    (SAME_PAGE, {'path': '/hex'}),
    (SAME_PAGE, {'path': '/doghorse/puzzle'}),
    (SAME_PAGE, {'path': 'about'}),
    (SAME_PAGE, {'path': None}),
    (SAME_PAGE, {'kind': 'warning'}),
    (SAME_PAGE, {'message': '   '}),
    (SAME_PAGE, {'message': ['TypeError']}),
    (SAME_PAGE, {'message': 'TypeError: Load failed'}),
    (SAME_PAGE, {'message': "ReferenceError: Can't find variable: __gCrWeb"}),
    (SAME_PAGE, {'message': 'TypeError: self.1jd430r5fep5 is not a function', 'line': 1, 'col': 70}),
    (SAME_PAGE, {'kind': 'rejection', 'line': 17, 'col': 6302,      # Brave on iPhone, 2026-12-27
                 'message': "TypeError: undefined is not an object (evaluating 'n.standardSelectors')"}),
], ids=['headless', 'script', 'no-user-agent', 'cross-site', 'other-origin', 'unknown-page', 'static-file',
        'post-only', 'favicon', 'sitemap', 'redirect', 'json', 'no-slash', 'no-path', 'wrong-kind', 'blank-message', 'list-message',
        'network-failure', 'injected-script', 'line-1', 'minified'])
def test_reports_that_are_not_the_sites_bugs_are_dropped_quietly(client, capsys, headers, fields):
    assert report(client, headers=headers, **fields).status_code == 204
    assert capsys.readouterr().out == ''


IOS_NO_VERSION = IPHONE.replace('Version/17.1 ', '')     # so the OS token's digits are read


@pytest.mark.parametrize('headers, fields', [
    (SAME_PAGE, {'message': 'x' * 199 + '\ud83d'}),
    ({'User-Agent': IPHONE, 'Origin': 'http://[::1'}, {}),
    ({'User-Agent': IPHONE, 'Origin': 'http://[abc]'}, {}),
    ({**SAME_PAGE, 'User-Agent': IOS_NO_VERSION.replace('OS 17_1', 'OS ' + '1' * 4301)}, {}),
    ({**SAME_PAGE, 'User-Agent': IOS_NO_VERSION.replace('OS 17_1', 'OS 17_' + '1' * 4301)}, {}),
], ids=['half-an-emoji', 'bad-ipv6-origin', 'bracketed-origin', 'huge-ios-version', 'huge-ios-minor'])
def test_odd_input_is_never_a_500(client, headers, fields):
    # A 500 emails a crit http_500 alert and fails the deploy log scan.
    assert report(client, headers=headers, **fields).status_code == 204


@pytest.mark.parametrize('body', ['not json', '["a list"]', '"a string"', ''])
def test_a_body_that_is_not_a_json_object_is_a_400(client, capsys, body):
    assert client.post('/js-error', data=body, headers=SAME_PAGE).status_code == 400
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('agent, label', [
    (IPHONE, 'iOS 17 Safari'),
    ('Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) '
     'CriOS/120.0.6099.119 Mobile/15E148 Safari/604.1', 'iOS 16 Chrome'),
    ('Mozilla/5.0 (iPhone; CPU iPhone OS 17_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) '
     'Mobile/21B80 [FBAN/FBIOS;FBDV/iPhone15,2;FBMD/iPhone;FBSN/iOS;FBSV/17.1]', 'iOS 17 app'),
    ('Mozilla/5.0 (iPad; CPU OS 16_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) '
     'Version/16.6 Mobile/15E148 Safari/604.1', 'iOS 16 Safari'),
    # iOS 26 freezes the OS token; Safari's Version/ is the real one.
    ('Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) '
     'Version/26.1 Mobile/15E148 Safari/604.1', 'iOS 26 Safari'),
    ('Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) '
     'CriOS/143.0.7499.92 Mobile/15E148 Safari/604.1', 'iOS 18.6+ Chrome'),
    ('Mozilla/5.0 (iPhone; CPU iPhone OS 18_3 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) '
     'CriOS/133.0.6943.33 Mobile/15E148 Safari/604.1', 'iOS 18 Chrome'),
    ('Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) '
     'Chrome/131.0.0.0 Mobile Safari/537.36', 'Android Chrome 131'),
    ('Mozilla/5.0 (Linux; Android 14; SAMSUNG SM-S911B) AppleWebKit/537.36 (KHTML, like Gecko) '
     'SamsungBrowser/27.0 Chrome/125.0.0.0 Mobile Safari/537.36', 'Android Samsung 27'),
    ('Mozilla/5.0 (Linux; Android 13; Pixel 7 Build/TQ3A.230901.001; wv) AppleWebKit/537.36 '
     '(KHTML, like Gecko) Version/4.0 Chrome/131.0.6778.39 Mobile Safari/537.36', 'Android app'),
    ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) '
     'Version/18.1 Safari/605.1.15', 'Mac Safari 18'),
    (WINDOWS_CHROME + ' Edg/131.0.0.0', 'Windows Edge 131'),
    (WINDOWS_CHROME, 'Windows Chrome 131'),
    ('Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0', 'Linux Firefox 133'),
    ('Werkzeug/3.0', 'other'),
])
def test_browser_label_keeps_platform_browser_and_version_only(agent, label):
    assert browser_label(agent) == label


def test_the_charset_is_declared_in_the_first_1024_bytes(client):
    # The HTML spec's limit; the error reporter's script must come after it.
    html = client.get('/about').data
    assert html.find(b'<meta charset="UTF-8">') < 1024 - len(b'<meta charset="UTF-8">')
    assert html.find(b'<meta charset') < html.find(b'<script')


def test_no_script_starts_on_line_1(client):
    # Errors from line 1 are dropped as code put into the page, so HTML that
    # moved the page's own scripts up there (a minifier) would report nothing.
    first = client.get('/about').get_data(as_text=True).split('\n', 1)[0]
    assert '<script' not in first


def test_the_reporter_skips_the_same_noise_the_server_drops(client):
    html = client.get('/about').get_data(as_text=True)
    assert 'noise = %s, maxCol = %d;' % (json.dumps(list(misc.JS_ERROR_IGNORE)), misc.JS_ERROR_MAX_COL) in html
