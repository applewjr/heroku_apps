"""Weaver's page, solves, today's boards, word reports and /weaver_admin
(routes/weaver.py).

Nothing here reaches a real database: secret_pass points at the production
JawsDB. Most tests swap the module's table functions for an in-memory
stand-in (MemoryBoards), as tests/test_cube_clear_boards.py does. Each
simulated player is a different X-Forwarded-For, which is what
helpers.client_ip reads. The boards are made up, never a real puzzle's.
"""

import json
import re
from datetime import date, datetime, timedelta, timezone

import markupsafe
import pytest

from functions import weaver as wv
from test_blossom import _admin_headers

DAY = date(2026, 12, 23)
# Made-up boards: none is a Weaver puzzle.
WORDS, OTHER_WORDS, THIRD_WORDS = ('cold', 'warm'), ('head', 'tail'), ('fish', 'bird')
BOARD, OTHER, THIRD = (wv.board_key(*w) for w in (WORDS, OTHER_WORDS, THIRD_WORDS))


class MemoryBoards:
    """Stands in for weaver_boards: the writers write here and the readers
    read back, rows in routes.weaver._COLUMNS order."""

    def __init__(self):
        self.rows = {}
        self.clock = datetime(2026, 12, 23, 6, 0)

    def tick(self):
        self.clock += timedelta(minutes=1)
        return self.clock

    def store(self, day, voter, prefix, board, source):
        import routes.weaver as rt
        others = {b for (b, v, d) in self.rows if v == voter and d == day and b != board}
        if len(others) >= rt.BOARDS_PER_PLAYER_PER_DAY:
            return
        self.rows[(board, voter, day)] = (board, source, voter, day, self.tick(), prefix)

    def approve(self, day, board):
        replaced = [k for k in self.rows if k[1] == 'admin' and k[2] == day and k[0] != board]
        for k in replaced:
            del self.rows[k]
        self.rows[(board, 'admin', day)] = (board, 'admin', 'admin', day, self.tick(), None)
        return len(replaced)

    def _drop(self, keep):
        gone = [k for k in self.rows if not keep(k)]
        for k in gone:
            del self.rows[k]
        return len(gone)

    def unapprove(self, board, day):
        return self._drop(lambda k: not (k[0] == board and k[1] == 'admin' and k[2] == day))

    def remove(self, board, day):
        return self._drop(lambda k: not (k[0] == board and k[2] == day))

    def logged_between(self, first, last):
        boards = {k[0] for k in self.rows if first <= k[2] <= last}
        return [row for k, row in self.rows.items() if k[0] in boards]


@pytest.fixture
def boards(monkeypatch):
    """The in-memory table, today's boards live, Weaver's day fixed at noon."""
    import routes.weaver as rt
    memory = MemoryBoards()
    monkeypatch.setattr(rt, 'store_board', memory.store)
    monkeypatch.setattr(rt, 'store_approval', memory.approve)
    monkeypatch.setattr(rt, 'remove_approval', memory.unapprove)
    monkeypatch.setattr(rt, 'remove_board', memory.remove)
    monkeypatch.setattr(rt, 'rows_logged_between', memory.logged_between)
    monkeypatch.setattr(rt, 'WEAVER_BOARDS_LIVE', True)
    _at(monkeypatch, 12)
    # Every read is fresh: the memo has a test of its own.
    monkeypatch.setattr(rt._boards, 'fresh', 0)
    return memory


def _at(monkeypatch, hour, day=DAY):
    import routes.weaver as rt
    when = datetime(day.year, day.month, day.day, hour, 0, tzinfo=rt.GAME_TZ)
    monkeypatch.setattr(rt, '_game_now', lambda: when)


def _player(n):
    return {'X-Forwarded-For': f'198.51.100.{n}' if isinstance(n, int) else n}


def _log(client, player, words=WORDS, source='typed', day=DAY, current=None):
    body = {'action': 'log_board', 'start': words[0], 'end': words[1], 'source': source, 'day': day.isoformat()}
    if current:
        body['current'] = current
    resp = client.post('/weaver', headers=_player(player), json=body)
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _reply(client, player=99):
    return client.post('/weaver', headers=_player(player), json={'action': 'todays_boards'}).get_json()


def _todays(client, player=99):
    return _reply(client, player)['boards']


def _served(words=WORDS, approved=False):
    return {'board': wv.board_key(*words), 'start': words[0], 'end': words[1], 'approved': approved}


def _approve(client, auth, board=BOARD, day=DAY):
    return client.post('/weaver_admin/approve_typed_board', headers=auth,
                       data={'board': board, 'played_on': day.isoformat()})


# --- Weaver's day -----------------------------------------------------------------------

@pytest.mark.parametrize('utc, day', [
    (datetime(2026, 12, 23, 4, 59, 59), date(2026, 12, 22)),
    (datetime(2026, 12, 23, 5, 0), date(2026, 12, 23)),
    # Summer: still 05:00 UTC, no daylight saving shift.
    (datetime(2026, 7, 1, 4, 59), date(2026, 6, 30)),
    (datetime(2026, 7, 1, 5, 0), date(2026, 7, 1)),
])
def test_the_new_puzzle_comes_at_five_utc_all_year(utc, day):
    import routes.weaver as rt
    when = utc.replace(tzinfo=timezone.utc)
    assert when.astimezone(rt.GAME_TZ).date() == day
    # The game's own count: whole days since the epoch, five hours late.
    epoch_days = int((when.timestamp() - 5 * 3600) // 86400)
    assert date(1970, 1, 1) + timedelta(days=epoch_days) == day


def test_the_reply_numbers_today_and_yesterday(client, boards):
    reply = _reply(client)
    assert reply['day'] == '2026-12-23' and reply['number'] == 1771
    assert reply['yesterday_day'] == '2026-12-22' and reply['yesterday_number'] == 1770


def test_the_page_names_todays_puzzle(client, boards):
    html = client.get('/weaver').get_data(as_text=True)
    assert 'Today is Weaver #1771, Wednesday, December 23.' in html


# --- solves -------------------------------------------------------------------------

def test_a_solve_is_the_fewest_moves_ladder(client):
    reply = client.post('/weaver', json={'start': 'COLD', 'end': 'warm'}).get_json()
    assert reply['status'] == 'ok' and reply['moves'] == 4
    assert reply['ladder'][0] == 'cold' and reply['ladder'][-1] == 'warm'
    assert all(wv.one_apart(a, b) for a, b in zip(reply['ladder'], reply['ladder'][1:]))


def test_a_solve_from_the_word_youre_on(client):
    full = client.post('/weaver', json={'start': 'cold', 'end': 'warm'}).get_json()
    partway = client.post('/weaver', json={'start': 'cold', 'end': 'warm', 'current': full['ladder'][2]}).get_json()
    assert partway['ladder'] == full['ladder'][2:] and partway['moves'] == 2


def test_a_hidden_word_is_left_out(client):
    full = client.post('/weaver', json={'start': 'cold', 'end': 'warm'}).get_json()
    hidden = full['ladder'][1:-1]
    again = client.post('/weaver', json={'start': 'cold', 'end': 'warm', 'exclude': hidden}).get_json()
    assert again['status'] in ('ok', 'no_ladder') and not set(hidden) & set(again['ladder'])


@pytest.mark.parametrize('body, why', [
    ({'end': 'warm'}, 'start'),
    ({'start': 'cold', 'end': 'sleet'}, 'same length'),
    ({'start': 'cold', 'end': 'warm', 'current': 'sleet'}, 'as long as'),
    ({'start': 'cold', 'end': 'warm', 'exclude': 'cord'}, 'exclude'),
    ({'start': 'cold', 'end': 'warm', 'exclude': ['c0rd']}, 'exclude'),
    ({'start': 'cold', 'end': 'warm', 'exclude': ['cord'] * 51}, 'exclude'),
])
def test_bad_requests_are_400s(client, body, why):
    resp = client.post('/weaver', json=body)
    assert resp.status_code == 400 and why in resp.get_json()['error']


def test_a_solve_is_worked_out_once(client, monkeypatch):
    import routes.weaver as rt
    calls = []
    real = wv.solve
    monkeypatch.setattr(rt.wv, 'solve', lambda *a, **k: calls.append(1) or real(*a, **k))
    first = client.post('/weaver', json={'start': 'cold', 'end': 'warm'}).get_json()
    second = client.post('/weaver', json={'start': 'COLD', 'end': 'WARM', 'current': 'cold'}).get_json()
    assert first == second and len(calls) == 1


def test_without_the_word_file_the_solver_says_so(client, monkeypatch):
    import routes.weaver as rt
    monkeypatch.setattr(rt, 'get_lexicon', lambda: None)
    resp = client.post('/weaver', json={'start': 'cold', 'end': 'warm'})
    assert resp.status_code == 503 and 'unavailable' in resp.get_json()['error']


def test_the_page_renders_with_its_marker(client):
    html = client.get('/weaver').get_data(as_text=True)
    assert 'id="wv-data-ok"' in html and 'id="wv-current"' in html
    assert '/weaver_admin' not in html and 'weaverApproveState_v1' not in html
    assert 'wv-paste-board' not in html


def test_the_faq_matches_its_json_ld(client):
    # Every question and answer in the JSON-LD is in the section players
    # see: the scripts come out first, so the JSON-LD can't match itself.
    html = client.get('/weaver').get_data(as_text=True)
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    faq = next(d for d in map(json.loads, blocks) if d.get('@type') == 'FAQPage')
    assert len(faq['mainEntity']) >= 6
    page = re.sub(r'<script.*?</script>', ' ', html, flags=re.S)
    visible = ' '.join(markupsafe.Markup(re.sub(r'<[^>]+>', ' ', page)).unescape().split())
    for q in faq['mainEntity']:
        assert ' '.join(q['name'].split()) in visible, q['name']
        assert ' '.join(q['acceptedAnswer']['text'].split()) in visible, q['name']


# --- today's boards -------------------------------------------------------------------

def test_two_players_with_the_same_board_serve_it(client, boards):
    _log(client, 1)
    assert _todays(client) == []
    _log(client, 2)
    assert _todays(client) == [_served()]


def test_players_on_one_network_count_once(client, boards):
    _log(client, '2001:db8:1:1::1')
    _log(client, '2001:db8:1:2::1')
    assert _todays(client) == []
    _log(client, 3)
    assert _todays(client) == [_served()]


def test_the_word_youre_on_is_never_logged(client, boards):
    _log(client, 1, current='cord')
    _log(client, 2, current='card')
    assert {k[0] for k in boards.rows} == {BOARD}
    assert 'cord' not in repr(boards.rows) and 'card' not in repr(boards.rows)
    assert _todays(client) == [_served()]


def test_a_board_with_no_ladder_is_never_logged(client, boards):
    _log(client, 1, words=('cold', 'zzzz'))
    _log(client, 2, words=('cold', 'zzzz'))
    assert boards.rows == {}


def test_an_offered_board_edited_back_does_not_vote(client, boards):
    _log(client, 1)
    _log(client, 2)
    assert _todays(client) == [_served()]
    _log(client, 3, source='edited')
    assert len(boards.rows) == 2


def test_one_player_logs_at_most_ten_boards_a_day(client, boards):
    for end in ('warm', 'word', 'worm', 'ward', 'card', 'cart', 'dart', 'mart', 'part', 'wart', 'wore', 'sore'):
        _log(client, 1, words=('cold', end))
    assert len(boards.rows) == 10


def test_a_board_counts_for_the_day_it_was_started_today_or_yesterday(client, boards):
    _log(client, 1, day=DAY - timedelta(days=1))
    _log(client, 2, day=DAY - timedelta(days=5))
    assert sorted(k[2] for k in boards.rows) == [DAY - timedelta(days=1), DAY]


def test_yesterdays_board_is_offered_for_the_first_hours(client, boards, monkeypatch):
    import routes.weaver as rt
    _log(client, 1, day=DAY - timedelta(days=1))
    _log(client, 2, day=DAY - timedelta(days=1))
    _at(monkeypatch, rt.YESTERDAY_HOURS - 1)
    reply = _reply(client)
    assert reply['boards'] == [] and reply['yesterday'] == [_served()]
    _at(monkeypatch, rt.YESTERDAY_HOURS)
    assert _reply(client)['yesterday'] == []


def test_the_dark_launch_logs_but_offers_nothing(client, boards, monkeypatch):
    import routes.weaver as rt
    monkeypatch.setattr(rt, 'WEAVER_BOARDS_LIVE', False)
    _log(client, 1)
    _log(client, 2)
    assert len(boards.rows) == 2 and _todays(client) == []
    html = client.get('/weaver').get_data(as_text=True)
    assert 'id="wv-shared"' not in html


def test_approval_first_and_at_most_two_boards_a_day(client, boards, monkeypatch):
    for words in (OTHER_WORDS, THIRD_WORDS):
        _log(client, 1, words=words)
        _log(client, 2, words=words)
    resp = _approve(client, _admin_headers(monkeypatch))
    assert 'success=' in resp.headers['Location']
    served = _todays(client)
    assert served[0] == _served(approved=True) and len(served) == 2


def test_a_past_board_is_not_served_again(client, boards, monkeypatch):
    _log(client, 1, day=DAY - timedelta(days=1))
    _log(client, 2, day=DAY - timedelta(days=1))
    _log(client, 3)
    _log(client, 4)
    assert _todays(client) == []
    _approve(client, _admin_headers(monkeypatch))
    assert _todays(client) == [_served(approved=True)]


def test_a_damaged_stored_board_is_never_offered(client, boards, monkeypatch):
    bad = '<b>:warm'
    for voter in ('a' * 32, 'b' * 32):
        boards.rows[(bad, voter, DAY)] = (bad, 'typed', voter, DAY, boards.tick(), voter)
    assert _todays(client) == []
    html = client.get('/weaver_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'not a board' in html and '<B>:WARM' not in html


def test_todays_boards_are_read_once_a_minute(client, boards, monkeypatch):
    import routes.weaver as rt
    monkeypatch.setattr(rt._boards, 'fresh', 60)
    reads = []
    real = boards.logged_between
    monkeypatch.setattr(rt, 'rows_logged_between', lambda a, b: reads.append(1) or real(a, b))
    _todays(client)
    _todays(client)
    assert len(reads) == 1


def test_the_page_arrives_with_the_boards_its_last_lookup_found(client, boards):
    _log(client, 1)
    _log(client, 2)
    assert BOARD not in client.get('/weaver').get_data(as_text=True)
    _todays(client)
    assert BOARD in client.get('/weaver').get_data(as_text=True)


# --- word reports -------------------------------------------------------------------------

@pytest.fixture
def votes(monkeypatch):
    import routes.weaver as rt
    calls = []
    monkeypatch.setattr(rt.WEAVER_CROWD, 'record_vote', lambda *a, **k: calls.append(('vote',) + a) or False)
    monkeypatch.setattr(rt.WEAVER_CROWD, 'retract_vote', lambda *a, **k: calls.append(('retract',) + a))
    return calls


def _middle_word(client):
    return client.post('/weaver', json={'start': 'cold', 'end': 'warm'}).get_json()['ladder'][1]


def _vote(client, action, word, mode='solve', current=None):
    body = {'action': action, 'word': word, 'start': 'cold', 'end': 'warm', 'mode': mode}
    if current:
        body['current'] = current
    return client.post('/weaver', json=body)


def test_a_refused_ladder_word_is_a_vote(client, votes):
    word = _middle_word(client)
    assert _vote(client, 'reject', word.upper(), mode='help').get_json() == {'status': 'success'}
    assert votes == [('vote', word, 'invalid', BOARD, 'help')]


@pytest.mark.parametrize('word, current', [
    ('cold', None), ('warm', None), ('card', 'card'), ('sleet', None), ('zzzz', None)])
def test_a_word_the_ladder_could_not_show_is_no_vote(client, votes, word, current):
    resp = _vote(client, 'reject', word, current=current)
    assert resp.status_code == 200 and votes == []


def test_a_bad_word_is_a_400(client, votes):
    assert _vote(client, 'reject', 'c0rd').status_code == 400 and votes == []


def test_taking_a_cross_back(client, votes):
    _vote(client, 'restore', 'cord', mode='nonsense')
    assert votes == [('retract', 'cord', 'invalid', BOARD, None)]


def test_a_word_list_change_makes_the_solver_solve_again(client):
    import routes.weaver as rt
    client.post('/weaver', json={'start': 'cold', 'end': 'warm'})
    assert len(rt._solves) == 1
    rt._forget_words()
    assert len(rt._solves) == 0


# --- admin ----------------------------------------------------------------------------------

def test_admin_pages_need_the_password(client, boards):
    for path in ('/weaver_admin', '/weaver_admin/board'):
        assert client.get(path).status_code == 401


def test_approving_serves_at_once_and_one_a_day(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    resp = _approve(client, auth)
    assert 'success=' in resp.headers['Location'] and 'fewest+4+moves' in resp.headers['Location']
    assert _todays(client) == [_served(approved=True)]
    resp = _approve(client, auth, board=OTHER)
    assert 'in+place+of+your+earlier+board' in resp.headers['Location']
    assert _todays(client) == [_served(words=OTHER_WORDS, approved=True)]


@pytest.mark.parametrize('change', [{'board': 'JUNK'}, {'board': 'cold>warm'}, {'board': 'cold:sleet'},
                                    {'played_on': 'soon'}])
def test_a_bad_approval_changes_nothing(client, boards, monkeypatch, change):
    data = dict({'board': BOARD, 'played_on': DAY.isoformat()}, **change)
    resp = client.post('/weaver_admin/approve_typed_board', headers=_admin_headers(monkeypatch), data=data)
    assert 'error=' in resp.headers['Location'] and boards.rows == {}


def test_undo_is_for_one_day_and_remove_takes_everything_that_day(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    _approve(client, auth, day=DAY + timedelta(days=1))
    _log(client, 1)
    resp = client.post('/weaver_admin/unapprove_board', headers=auth,
                       data={'board': BOARD, 'played_on': DAY.isoformat()})
    assert 'success=' in resp.headers['Location']
    assert {(k[1] == 'admin', k[2]) for k in boards.rows} == {(True, DAY + timedelta(days=1)), (False, DAY)}
    resp = client.post('/weaver_admin/unapprove_board', headers=auth,
                       data={'board': BOARD, 'played_on': DAY.isoformat()})
    assert 'not+approved' in resp.headers['Location']
    resp = client.post('/weaver_admin/remove_board', headers=auth, data={'board': BOARD, 'played_on': DAY.isoformat()})
    assert 'Removed+1+entry' in resp.headers['Location']


def test_the_admin_page_shows_each_day_and_the_fewest_moves(client, boards, monkeypatch):
    _log(client, 1)
    _log(client, 2, words=OTHER_WORDS)
    _log(client, 3, words=OTHER_WORDS)
    html = client.get('/weaver_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'needs 1 more player' in html and 'Served' in html
    assert '<strong>4 moves</strong>' in html and 'COLD CORD' in html
    assert '/weaver_admin/board?board=cold%3Awarm' in html and 'Game day (05:00 UTC rollover)' in html


def test_the_board_entry_page_opens_a_board_and_never_logs(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    html = client.get('/weaver_admin/board?board=COLD:WARM&day=2026-12-22', headers=auth).get_data(as_text=True)
    assert 'const PRELOAD = ["cold", "warm"]' in html and 'value="2026-12-22"' in html
    assert 'weaverApproveState_v1' in html and 'wv-paste-board' in html
    html = client.get('/weaver_admin/board?board=JUNK', headers=auth).get_data(as_text=True)
    assert 'Not a board' in html and 'const PRELOAD = null' in html
    assert client.post('/weaver_admin/board', headers=auth, json={'start': 'cold', 'end': 'warm'}).get_json()['ladder']
    resp = client.post('/weaver_admin/board', headers=auth,
                       json={'action': 'log_board', 'start': 'cold', 'end': 'warm', 'source': 'typed'})
    assert resp.status_code == 400 and boards.rows == {}


def test_the_board_entry_page_offers_boards_in_the_dark(client, boards, monkeypatch):
    import routes.weaver as rt
    monkeypatch.setattr(rt, 'WEAVER_BOARDS_LIVE', False)
    _log(client, 1)
    _log(client, 2)
    reply = client.post('/weaver_admin/board', headers=_admin_headers(monkeypatch),
                        json={'action': 'todays_boards'}).get_json()
    assert reply['boards'] == [_served()]


ADMIN_POSTS = ('/weaver_admin/board', '/weaver_admin/approve_typed_board', '/weaver_admin/unapprove_board',
               '/weaver_admin/remove_board', '/weaver_admin/add_word', '/weaver_admin/remove_word')


@pytest.mark.parametrize('path', ADMIN_POSTS)
@pytest.mark.parametrize('sent', [{'Sec-Fetch-Site': 'cross-site'}, {'Origin': 'https://evil.example'}])
def test_another_sites_post_is_refused_password_and_all(client, boards, monkeypatch, path, sent):
    resp = client.post(path, headers=dict(_admin_headers(monkeypatch), **sent),
                       data={'board': BOARD, 'played_on': DAY.isoformat()})
    assert resp.status_code == 403 and boards.rows == {}


def test_a_database_error_is_said_on_the_admin_page(client, monkeypatch):
    auth = _admin_headers(monkeypatch)      # no table: conftest's cursor fails
    html = client.get('/weaver_admin', headers=auth).get_data(as_text=True)
    assert 'weaver_boards.sql' in html and 'weaver_crowd.sql' in html
    for path, data in (('approve_typed_board', {'board': BOARD, 'played_on': DAY.isoformat()}),
                       ('unapprove_board', {'board': BOARD, 'played_on': DAY.isoformat()}),
                       ('remove_board', {'board': BOARD, 'played_on': DAY.isoformat()})):
        resp = client.post('/weaver_admin/' + path, headers=auth, data=data)
        assert 'Database+error' in resp.headers['Location'], path
