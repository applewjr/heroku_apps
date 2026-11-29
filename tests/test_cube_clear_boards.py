"""Cube Clear's page, solves, today's boards, word reports and
/cube_clear_admin (routes/cube_clear.py).

Nothing here reaches a real database: secret_pass points at the production
JawsDB. Most tests swap the module's table functions for an in-memory
stand-in (MemoryBoards); the SQL itself is checked against test_blossom's
scripted fake. Each simulated player is a different X-Forwarded-For, which
is what helpers.client_ip reads. The boards are made up (seeded random
letters), never a real puzzle's.
"""

import json
import random
import re
from datetime import date, datetime, timedelta

import markupsafe
import pytest

from functions import cube_clear as cc
from test_blossom import _admin_headers, _ScriptedDB

DAY = date(2026, 11, 28)
LETTERS = 'EEEEEEEEEEEETTTTTTTTTAAAAAAAAOOOOOOOIIIIIIINNNNNNNSSSSSSRRRRRRHHHHHLLLLDDDDCCCUUUMMMFFPPGGWWYYBVK'


def _rows(seed):
    rng = random.Random(seed)
    return [''.join(rng.choice(LETTERS) for _ in range(6)) for _ in range(6)]


ROWS, OTHER_ROWS, THIRD_ROWS = _rows(1), _rows(2), _rows(3)
BOARD, OTHER, THIRD = ('/'.join(r) for r in (ROWS, OTHER_ROWS, THIRD_ROWS))
# A board from partway through a game: the top row cleared.
PARTWAY = ['......'] + ROWS[1:]


class MemoryBoards:
    """Stands in for cube_clear_boards: the writers write here and the
    readers read back, rows in routes.cube_clear._COLUMNS order."""

    def __init__(self):
        self.rows = {}
        self.clock = datetime(2026, 11, 28, 6, 0)

    def tick(self):
        self.clock += timedelta(minutes=1)
        return self.clock

    def store(self, day, voter, prefix, board, source):
        import routes.cube_clear as rt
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
    """The in-memory table, today's boards live, Puzzmo's day fixed at noon."""
    import routes.cube_clear as rt
    memory = MemoryBoards()
    monkeypatch.setattr(rt, 'store_board', memory.store)
    monkeypatch.setattr(rt, 'store_approval', memory.approve)
    monkeypatch.setattr(rt, 'remove_approval', memory.unapprove)
    monkeypatch.setattr(rt, 'remove_board', memory.remove)
    monkeypatch.setattr(rt, 'rows_logged_between', memory.logged_between)
    monkeypatch.setattr(rt, 'CUBE_CLEAR_BOARDS_LIVE', True)
    _at(monkeypatch, 12)
    # Every read is fresh: the memo has a test of its own.
    monkeypatch.setattr(rt, 'BOARDS_CACHE_SECONDS', 0)
    return memory


def _at(monkeypatch, hour, day=DAY):
    import routes.cube_clear as rt
    when = rt.GAME_TZ.localize(datetime(day.year, day.month, day.day, hour, 0))
    monkeypatch.setattr(rt, '_game_now', lambda: when)


def _player(n):
    return {'X-Forwarded-For': f'198.51.100.{n}' if isinstance(n, int) else n}


def _log(client, player, rows=ROWS, source='typed', day=DAY):
    body = {'action': 'log_board', 'board': rows, 'source': source, 'day': day.isoformat()}
    resp = client.post('/cube_clear', headers=_player(player), json=body)
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _reply(client, player=99):
    return client.post('/cube_clear', headers=_player(player), json={'action': 'todays_boards'}).get_json()


def _todays(client, player=99):
    return _reply(client, player)['boards']


def _served(rows=ROWS, approved=False):
    return {'rows': rows, 'approved': approved}


def _approve(client, auth, board=BOARD, day=DAY):
    return client.post('/cube_clear_admin/approve_typed_board', headers=auth,
                       data={'board': board, 'played_on': day.isoformat()})


def _lexicon():
    import routes.cube_clear as rt
    return rt.get_lexicon()


# --- solves -------------------------------------------------------------------------

def _replay(rows, reply):
    """Play the reply's route on the board: every word is in the list, every
    step's board is the engine's, and a full clear ends empty."""
    height, columns = cc.parse_board(rows)
    for step in reply['plan']['route']:
        word, columns = cc.play(height, columns, step['path'])
        assert word == step['word'] and word in _lexicon()
        assert cc.board_rows(height, columns) == step['after']
    return columns


def test_a_solve_is_a_route_that_works(client):
    reply = client.post('/cube_clear', json={'board': ROWS}).get_json()
    assert reply['board'] == [r.lower() for r in ROWS] and reply['played'] == []
    plan = reply['plan']
    assert plan['status'] in ('fewest', 'found', 'stuck') and plan['tiles'] == 36
    columns = _replay(ROWS, reply)
    if plan['status'] != 'stuck':
        assert cc.tiles_left(columns) == 0 and len(plan['route']) == plan['words']


def test_a_solve_after_played_words(client):
    first = client.post('/cube_clear', json={'board': ROWS}).get_json()['plan']['route'][0]
    reply = client.post('/cube_clear', json={'board': ROWS, 'played': [first['path']]}).get_json()
    assert reply['board'] == first['after']
    assert reply['played'] == [{'word': first['word'], 'listed': True}]
    _replay(first['after'], reply)


def test_a_word_of_the_players_own_need_not_be_listed(client):
    # The bottom row, left to right: almost surely not a word.
    path = [[5, 0], [5, 1], [5, 2]]
    word = ''.join(ROWS[5][:3]).lower()
    reply = client.post('/cube_clear', json={'board': ROWS, 'played': [path]}).get_json()
    assert reply['played'] == [{'word': word, 'listed': word in _lexicon()}]
    assert reply['board'][0] == '...' + ROWS[0][3:].lower()


def test_a_board_from_partway_through_a_game_is_solved(client):
    reply = client.post('/cube_clear', json={'board': PARTWAY}).get_json()
    assert reply['plan']['tiles'] == 30 and reply['board'][0] == '......'


@pytest.mark.parametrize('body, why', [
    ({'board': ROWS[:5]}, '6 rows'),
    ({'board': ['abcdef', 'ghi.kl'] + ROWS[2:]}, 'empty under a letter'),
    ({'board': ['abcde'] * 6}, '6 squares'),
    ({'board': ROWS, 'exclude': 'cat'}, 'exclude'),
    ({'board': ROWS, 'exclude': ['c4t']}, 'exclude'),
    ({'board': ROWS, 'played': 'x'}, 'played'),
    ({'board': ROWS, 'played': [[[5, 0], [5, 2], [5, 3]]]}, 'played word 1'),
    ({'board': ROWS, 'played': [[[5, 0], [5, 1], [9, 9]]]}, 'played word 1'),
])
def test_bad_requests_are_400s(client, body, why):
    resp = client.post('/cube_clear', json=body)
    assert resp.status_code == 400 and why in resp.get_json()['error']


def test_excluded_words_never_come_back(client):
    plan = client.post('/cube_clear', json={'board': ROWS}).get_json()['plan']
    words = [s['word'] for s in plan['route']]
    again = client.post('/cube_clear', json={'board': ROWS, 'exclude': words}).get_json()['plan']
    assert not set(words) & {s['word'] for s in again['route']}


def test_a_solve_is_worked_out_once(client, monkeypatch):
    import routes.cube_clear as rt
    calls = []
    real = cc.plan
    monkeypatch.setattr(rt.cc, 'plan', lambda *a, **k: calls.append(1) or real(*a, **k))
    first = client.post('/cube_clear', json={'board': ROWS}).get_json()
    second = client.post('/cube_clear', json={'board': ROWS, 'first_solve': True}).get_json()
    assert first == second and len(calls) == 1


def test_a_solve_while_another_runs_gets_a_quick_route(client, monkeypatch):
    import routes.cube_clear as rt
    monkeypatch.setattr(rt, 'WAIT_SECONDS', 0.05)
    assert rt._search_lock.acquire()
    try:
        reply = client.post('/cube_clear', json={'board': ROWS}).get_json()
    finally:
        rt._search_lock.release()
    assert reply['plan'].get('quick') is True
    # Not kept: the next request works it out properly.
    again = client.post('/cube_clear', json={'board': ROWS}).get_json()
    assert 'quick' not in again['plan']


def test_the_page_renders_with_its_marker_and_beta_tag(client):
    html = client.get('/cube_clear').get_data(as_text=True)
    assert 'id="cbc-data-ok"' in html and 'jj-beta-tag' in html
    assert html.count('class="cbc-tile blank"') == 36
    assert '/cube_clear_admin' not in html and 'cubeClearApproveState_v1' not in html


def test_the_faq_matches_its_json_ld(client):
    # Every question and answer in the JSON-LD is in the section players
    # see: the scripts come out first, so the JSON-LD can't match itself.
    html = client.get('/cube_clear').get_data(as_text=True)
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    faq = next(d for d in map(json.loads, blocks) if d.get('@type') == 'FAQPage')
    assert len(faq['mainEntity']) >= 8
    page = re.sub(r'<script.*?</script>', ' ', html, flags=re.S)
    visible = ' '.join(markupsafe.Markup(re.sub(r'<[^>]+>', ' ', page)).unescape().split())
    for q in faq['mainEntity']:
        assert ' '.join(q['name'].split()) in visible, q['name']
        assert ' '.join(q['acceptedAnswer']['text'].split()) in visible, q['name']


def test_no_em_dashes_on_the_page(client):
    html = client.get('/cube_clear').get_data(as_text=True)
    assert chr(0x2014) not in html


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


def test_a_board_from_partway_through_a_game_is_never_logged(client, boards):
    _log(client, 1, rows=PARTWAY)
    _log(client, 2, rows=PARTWAY)
    assert boards.rows == {} and _todays(client) == []


def test_an_offered_board_left_as_it_is_or_edited_back_does_not_vote(client, boards):
    _log(client, 1)
    _log(client, 2)
    assert _todays(client) == [_served()]
    # Loaded, changed and changed back: still the board on offer.
    _log(client, 3, source='edited')
    assert len(boards.rows) == 2


def test_one_player_logs_at_most_ten_boards_a_day(client, boards):
    for seed in range(20, 32):
        _log(client, 1, rows=_rows(seed))
    assert len(boards.rows) == 10


def test_a_board_counts_for_the_day_it_was_started_today_or_yesterday(client, boards):
    _log(client, 1, day=DAY - timedelta(days=1))
    _log(client, 2, day=DAY - timedelta(days=5))
    assert sorted(k[2] for k in boards.rows) == [DAY - timedelta(days=1), DAY]


def test_yesterdays_board_is_offered_for_the_first_hours(client, boards, monkeypatch):
    import routes.cube_clear as rt
    _log(client, 1, day=DAY - timedelta(days=1))
    _log(client, 2, day=DAY - timedelta(days=1))
    _at(monkeypatch, rt.YESTERDAY_HOURS - 1)
    reply = _reply(client)
    assert reply['boards'] == [] and reply['yesterday'] == [_served()]
    assert reply['yesterday_day'] == (DAY - timedelta(days=1)).isoformat()
    _at(monkeypatch, rt.YESTERDAY_HOURS)
    assert _reply(client)['yesterday'] == []


def test_the_dark_launch_logs_but_offers_nothing(client, boards, monkeypatch):
    import routes.cube_clear as rt
    monkeypatch.setattr(rt, 'CUBE_CLEAR_BOARDS_LIVE', False)
    _log(client, 1)
    _log(client, 2)
    assert len(boards.rows) == 2 and _todays(client) == []
    html = client.get('/cube_clear').get_data(as_text=True)
    assert 'id="cbc-shared"' not in html


def test_approval_first_and_at_most_two_boards_a_day(client, boards, monkeypatch):
    for rows in (OTHER_ROWS, THIRD_ROWS):
        _log(client, 1, rows=rows)
        _log(client, 2, rows=rows)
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
    bad = '<SCRIPT>/' + '/'.join(ROWS[1:])
    for voter in ('a' * 32, 'b' * 32):
        boards.rows[(bad, voter, DAY)] = (bad, 'typed', voter, DAY, boards.tick(), voter)
    assert _todays(client) == []
    html = client.get('/cube_clear_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'not a full board' in html and '<SCRIPT>' not in html


def test_todays_boards_are_read_once_a_minute(client, boards, monkeypatch):
    import routes.cube_clear as rt
    monkeypatch.setattr(rt, 'BOARDS_CACHE_SECONDS', 60)
    reads = []
    real = boards.logged_between
    monkeypatch.setattr(rt, 'rows_logged_between', lambda a, b: reads.append(1) or real(a, b))
    _todays(client)
    _todays(client)
    assert len(reads) == 1


def test_the_page_arrives_with_the_boards_its_last_lookup_found(client, boards):
    _log(client, 1)
    _log(client, 2)
    _todays(client)
    html = client.get('/cube_clear').get_data(as_text=True)
    assert json.dumps(ROWS) in html


# --- word reports -------------------------------------------------------------------------

@pytest.fixture
def votes(monkeypatch):
    import routes.cube_clear as rt
    calls = []
    monkeypatch.setattr(rt.CUBE_CLEAR_CROWD, 'record_vote', lambda *a, **k: calls.append(('vote',) + a) or False)
    monkeypatch.setattr(rt.CUBE_CLEAR_CROWD, 'retract_vote', lambda *a, **k: calls.append(('retract',) + a))
    return calls


def _first_word(client):
    return client.post('/cube_clear', json={'board': ROWS}).get_json()['plan']['route'][0]


def test_a_refused_word_on_the_board_is_a_vote(client, votes):
    step = _first_word(client)
    resp = client.post('/cube_clear', json={'action': 'reject', 'word': step['word'], 'board': ROWS, 'mode': 'help'})
    assert resp.get_json() == {'status': 'success'}
    tag = ':'.join(r.lower() for r in ROWS)
    assert votes == [('vote', step['word'], 'invalid', tag, 'help')]


@pytest.mark.parametrize('word', ['zzzzzz', 'quixotic'])
def test_a_word_the_board_could_not_show_is_no_vote(client, votes, word):
    resp = client.post('/cube_clear', json={'action': 'reject', 'word': word, 'board': ROWS})
    assert resp.status_code == 200 and votes == []


def test_taking_a_cross_back(client, votes):
    client.post('/cube_clear', json={'action': 'restore', 'word': 'test', 'board': ROWS})
    assert votes[0][:3] == ('retract', 'test', 'invalid')


def test_a_traced_word_missing_from_the_list(client, votes, monkeypatch):
    import routes.cube_clear as rt
    path = [[5, 0], [5, 1], [5, 2]]
    word = ROWS[5][:3].lower()
    monkeypatch.setattr(rt, 'get_lexicon', lambda: cc.Lexicon(()))
    reply = client.post('/cube_clear', json={'action': 'suggest_missing', 'board': ROWS, 'path': path}).get_json()
    assert reply == {'status': 'success', 'result': 'recorded', 'word': word}
    assert votes[0][:3] == ('vote', word, 'missing')
    monkeypatch.setattr(rt, 'get_lexicon', lambda: cc.Lexicon((word,)))
    reply = client.post('/cube_clear', json={'action': 'suggest_missing', 'board': ROWS, 'path': path}).get_json()
    assert reply['result'] == 'already_listed' and len(votes) == 1
    resp = client.post('/cube_clear', json={'action': 'suggest_missing', 'board': ROWS, 'path': [[5, 0], [5, 2], [5, 3]]})
    assert resp.status_code == 400 and len(votes) == 1


def test_a_word_list_change_makes_the_solver_plan_again(client, monkeypatch):
    import routes.cube_clear as rt
    client.post('/cube_clear', json={'board': ROWS})
    assert len(rt._plans) == 1
    rt._forget_words()
    assert len(rt._plans) == 0


# --- admin ----------------------------------------------------------------------------------

def test_admin_pages_need_the_password(client, boards):
    for path in ('/cube_clear_admin', '/cube_clear_admin/board'):
        assert client.get(path).status_code == 401


def test_approving_serves_at_once_works_out_the_route_and_one_a_day(client, boards, monkeypatch):
    import routes.cube_clear as rt
    auth = _admin_headers(monkeypatch)
    resp = _approve(client, auth)
    assert 'success=' in resp.headers['Location'] and 'Route' in resp.headers['Location']
    assert _todays(client) == [_served(approved=True)]
    assert rt.known_plan(*cc.parse_board(ROWS)) is not None
    resp = _approve(client, auth, board=OTHER)
    assert 'in+place+of+your+earlier+board' in resp.headers['Location']
    assert _todays(client) == [_served(rows=OTHER_ROWS, approved=True)]


def test_approval_works_an_unproven_plan_out_again(client, boards, monkeypatch):
    import routes.cube_clear as rt
    height, columns = cc.parse_board(ROWS)
    key = rt._plan_key(height, columns, [], frozenset())
    rt._remember(key, {'status': 'found', 'words': 99, 'route': [], 'others': [], 'tiles': 36, 'left': 0})
    _approve(client, _admin_headers(monkeypatch))
    assert rt._remembered(key)['words'] != 99
    # A proven one stays.
    proven = dict(rt._remembered(key), status='fewest', words=98)
    rt._remember(key, proven)
    _approve(client, _admin_headers(monkeypatch))
    assert rt._remembered(key)['words'] == 98


@pytest.mark.parametrize('change', [{'board': 'JUNK'}, {'board': '/'.join(PARTWAY)}, {'played_on': 'soon'}])
def test_a_bad_approval_changes_nothing(client, boards, monkeypatch, change):
    data = dict({'board': BOARD, 'played_on': DAY.isoformat()}, **change)
    resp = client.post('/cube_clear_admin/approve_typed_board', headers=_admin_headers(monkeypatch), data=data)
    assert 'error=' in resp.headers['Location'] and boards.rows == {}


def test_undo_is_for_one_day_and_remove_takes_everything_that_day(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    _approve(client, auth, day=DAY + timedelta(days=1))
    _log(client, 1)
    resp = client.post('/cube_clear_admin/unapprove_board', headers=auth,
                       data={'board': BOARD, 'played_on': DAY.isoformat()})
    assert 'success=' in resp.headers['Location']
    assert {(k[1] == 'admin', k[2]) for k in boards.rows} == {(True, DAY + timedelta(days=1)), (False, DAY)}
    resp = client.post('/cube_clear_admin/unapprove_board', headers=auth,
                       data={'board': BOARD, 'played_on': DAY.isoformat()})
    assert 'not+approved' in resp.headers['Location']
    resp = client.post('/cube_clear_admin/remove_board', headers=auth, data={'board': BOARD, 'played_on': DAY.isoformat()})
    assert 'Removed+1+entry' in resp.headers['Location']


def test_the_admin_page_shows_each_day_and_known_routes(client, boards, monkeypatch):
    _log(client, 1)
    _log(client, 2, rows=OTHER_ROWS)
    _log(client, 3, rows=OTHER_ROWS)
    client.post('/cube_clear', json={'board': OTHER_ROWS})
    html = client.get('/cube_clear_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'needs 1 more player' in html and 'Served' in html and 'not worked out yet' in html
    assert re.search(r'<strong>\d+ words</strong>|no full clear found', html)
    assert '/cube_clear_admin/board?board=' in html and 'Game day (America/Chicago)' in html


def test_the_board_entry_page_opens_a_board_and_never_logs(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    html = client.get(f'/cube_clear_admin/board?board={BOARD.lower()}&day=2026-11-27', headers=auth).get_data(as_text=True)
    assert f'const PRELOAD = {json.dumps(ROWS)}' in html and 'value="2026-11-27"' in html
    assert 'cubeClearApproveState_v1' in html
    html = client.get('/cube_clear_admin/board?board=JUNK', headers=auth).get_data(as_text=True)
    assert 'Not a board' in html and 'const PRELOAD = null' in html
    assert client.post('/cube_clear_admin/board', headers=auth, json={'board': ROWS}).get_json()['plan']
    resp = client.post('/cube_clear_admin/board', headers=auth, json={'action': 'log_board', 'board': ROWS, 'source': 'typed'})
    assert resp.status_code == 400 and boards.rows == {}


ADMIN_POSTS = ('/cube_clear_admin/board', '/cube_clear_admin/approve_typed_board', '/cube_clear_admin/unapprove_board',
               '/cube_clear_admin/remove_board', '/cube_clear_admin/add_word', '/cube_clear_admin/remove_word')


@pytest.mark.parametrize('path', ADMIN_POSTS)
@pytest.mark.parametrize('sent', [{'Sec-Fetch-Site': 'cross-site'}, {'Origin': 'https://evil.example'}])
def test_another_sites_post_is_refused_password_and_all(client, boards, monkeypatch, path, sent):
    resp = client.post(path, headers=dict(_admin_headers(monkeypatch), **sent),
                       data={'board': BOARD, 'played_on': DAY.isoformat()})
    assert resp.status_code == 403 and boards.rows == {}


def test_a_database_error_is_said_on_the_admin_page(client, monkeypatch):
    auth = _admin_headers(monkeypatch)      # no table: conftest's cursor fails
    html = client.get('/cube_clear_admin', headers=auth).get_data(as_text=True)
    assert 'cube_clear_boards.sql' in html and 'cube_clear_crowd.sql' in html
    for path, data in (('approve_typed_board', {'board': BOARD, 'played_on': DAY.isoformat()}),
                       ('unapprove_board', {'board': BOARD, 'played_on': DAY.isoformat()}),
                       ('remove_board', {'board': BOARD, 'played_on': DAY.isoformat()})):
        resp = client.post('/cube_clear_admin/' + path, headers=auth, data=data)
        assert 'Database+error' in resp.headers['Location'], path


# --- the SQL itself ---------------------------------------------------------------------

# A lock that's free, and a player with no boards yet.
FREE = {'GET_LOCK': (1,), 'RELEASE_LOCK': (1,), 'SELECT COUNT(*)': (0,)}


def test_the_writes_say_what_they_mean(monkeypatch):
    import routes.cube_clear as rt
    db = _ScriptedDB(answers=dict(FREE))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, 'p' * 32, BOARD, 'typed')
    assert [s.split('(')[0] for s, _ in db.executed] == [
        'SELECT GET_LOCK', 'SELECT COUNT', 'INSERT INTO cube_clear_boards ', 'SELECT RELEASE_LOCK']
    lock = 'cube_clear:' + 'v' * 32 + ':2026-11-28'
    assert db.executed[0][1] == (lock, rt.LOCK_SECONDS) and len(lock) <= 64
    [(sql, params)] = db.statements('INSERT INTO cube_clear_boards')
    assert 'AS new ON DUPLICATE KEY UPDATE source = new.source' in sql
    assert params[:5] == (DAY, 'v' * 32, 'p' * 32, BOARD, 'typed') and sql.count('%s') == len(params)
    assert len(BOARD) == rt.BOARD_LEN == 41
    rt.store_approval(DAY, BOARD)
    sql, params = db.statements('INSERT INTO cube_clear_boards')[-1]
    assert params[:4] == (DAY, 'admin', BOARD, 'admin') and sql.count('%s') == len(params)
    assert [s.split(' ')[0] for s, _ in db.executed[-5:]] == ['SELECT', 'START', 'DELETE', 'INSERT', 'SELECT']
    failing = _ScriptedDB(answers=dict(FREE), fail='INSERT INTO cube_clear_boards')
    monkeypatch.setattr(rt, 'db_cursor', failing)
    with pytest.raises(RuntimeError):
        rt.store_approval(DAY, BOARD)
    assert failing.commits == 0
    monkeypatch.setattr(rt, 'db_cursor', db)
    assert rt.remove_approval(BOARD, DAY) == 1
    assert db.executed[-1][1] == (BOARD, 'admin', DAY)
    assert rt.remove_board(BOARD, DAY) == 1
    assert db.executed[-1][1] == (BOARD, DAY)
    rt.rows_logged_between(DAY, DAY)
    assert db.statements('WHERE board IN (SELECT board FROM cube_clear_boards WHERE played_on BETWEEN')


def test_a_player_over_the_daily_limit_logs_nothing(monkeypatch):
    import routes.cube_clear as rt
    db = _ScriptedDB(answers=dict(FREE, **{'SELECT COUNT(*)': (rt.BOARDS_PER_PLAYER_PER_DAY,)}))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, None, BOARD, 'typed')
    assert not db.statements('INSERT INTO cube_clear_boards')
    assert db.executed[-1][0].startswith('SELECT RELEASE_LOCK')


def test_a_failed_log_or_read_alerts_and_the_page_carries_on(client, capsys, monkeypatch):
    from monitoring import alerts
    alerts.reset_throttle()
    _log(client, 1)              # conftest's cursor fails
    assert _todays(client) == []
    out = ''.join(capsys.readouterr())
    assert 'cube_clear_board_log_failed' in out and 'cube_clear_board_read_failed' in out


@pytest.mark.parametrize('field', ['board', 'played', 'exclude', 'word', 'path', 'source', 'day', 'mode'])
def test_hostile_values_never_reach_the_sql_or_crash(client, monkeypatch, field):
    import routes.cube_clear as rt
    db = _ScriptedDB(answers=dict(FREE))
    monkeypatch.setattr(rt, 'db_cursor', db)
    hostile = ["'; DROP TABLE x; --", {'a': 1}, [[['x']]], 10 ** 30, None, '<script>', ['a'] * 1000]
    for value in hostile:
        for action in ('log_board', 'reject', 'suggest_missing', None):
            body = {'board': ROWS, 'source': 'typed', 'word': 'test', 'path': [[5, 0], [5, 1], [5, 2]], field: value}
            if action:
                body['action'] = action
            resp = client.post('/cube_clear', json=body)
            assert resp.status_code in (200, 400), (field, value, action, resp.status_code)
    for sql, _params in db.executed:
        assert 'DROP' not in sql and '<script>' not in sql


def test_a_body_that_is_not_a_json_object_is_a_400(client):
    for raw in ('[]', '"x"', '1', 'null'):
        resp = client.post('/cube_clear', data=raw, content_type='application/json')
        assert resp.status_code == 400


def test_the_board_entry_page_has_the_paste_box_and_players_dont(client, boards, monkeypatch):
    """James pastes a whole board and taps Fill the board
    (templates/_paste_board.html); the public page has none of it."""
    html = client.get('/cube_clear_admin/board', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    for hook in ('id="cbc-paste-text"', 'id="cbc-paste-fill"', '>Fill the board</button>', '.jj-paste .jj-paste-text',
                 'function boardFromText(', "wirePaste('cbc', boardFromText", 'function pasteDay('):
        assert hook in html, f"the board entry lost {hook}"
    html = client.get('/cube_clear').get_data(as_text=True)
    for hook in ('cbc-paste-board', 'cbc-paste-text', 'jj-paste', 'wirePaste', 'pasteDay', 'boardFromText'):
        assert hook not in html, f"players got {hook}"
