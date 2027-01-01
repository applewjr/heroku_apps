"""Bongo's page, solves, today's boards, word reports and /bongo_admin
(routes/bongo.py).

Nothing here reaches a real database: secret_pass points at the production
JawsDB. Most tests swap the module's table functions for an in-memory
stand-in (MemoryBoards); the SQL itself is checked against test_blossom's
scripted fake. Each simulated player is a different X-Forwarded-For, which
is what helpers.client_ip reads. The boards are made up (five words'
letters, random points and squares), never a real puzzle's.
"""

import json
import random
import re
from datetime import date, datetime, timedelta

import markupsafe
import pytest

from functions import bongo as bg
from support import _admin_headers, _ScriptedDB, _player, assert_paste_box

DAY = date(2027, 1, 2)
LETTERS = 'STONEBRICKPLANTCLOUDMARSH'


def _data(seed):
    """A made-up full board, as the page sends one."""
    rng = random.Random(seed)
    points = {ch: rng.choice([5, 7, 10, 20, 35, 60]) for ch in sorted(set(LETTERS))}
    squares = ['1'] * 25
    for i, m in zip(rng.sample(range(25), 3), '322'):
        squares[i] = m
    return {'tiles': {ch: [LETTERS.count(ch), points[ch]] for ch in points},
            'grid': [''.join(squares[i:i + 5]) for i in range(0, 25, 5)],
            'line': [rng.randint(0, 4) for _ in range(4)] + [-1]}


def _text(data):
    return bg.board_text(bg.parse_board(data))


DATA, OTHER_DATA, THIRD_DATA = _data(1), _data(2), _data(3)
BOARD, OTHER, THIRD = (_text(d) for d in (DATA, OTHER_DATA, THIRD_DATA))
# A tray with a letter left to type: solved if sent, never logged.
SHORT = dict(DATA, tiles={ch: pair for ch, pair in DATA['tiles'].items() if ch != 'B'})


class MemoryBoards:
    """Stands in for bongo_boards: the writers write here and the readers
    read back, rows in routes.bongo._COLUMNS order."""

    def __init__(self):
        self.rows = {}
        self.clock = datetime(2027, 1, 2, 6, 0)

    def tick(self):
        self.clock += timedelta(minutes=1)
        return self.clock

    def store(self, day, voter, prefix, board, source):
        import routes.bongo as rt
        others = {b for (b, v, d) in self.rows if v == voter and d == day and b != board}
        if len(others) >= rt.BOARDS_PER_PLAYER_PER_DAY:
            return
        self.rows[(board, voter, day)] = (board, source, voter, day, self.tick(), prefix)

    def approve(self, day, board):
        replaced = self._drop(lambda k, row: row[1] == 'admin' and k[2] == day and k[0] != board)
        self.rows[(board, 'admin', day)] = (board, 'admin', 'admin', day, self.tick(), None)
        return replaced

    def _drop(self, which):
        gone = [k for k, row in self.rows.items() if which(k, row)]
        for k in gone:
            del self.rows[k]
        return len(gone)

    def unapprove(self, board, day):
        return self._drop(lambda k, row: k[0] == board and row[1] == 'admin' and k[2] == day)

    def remove(self, board, day):
        return self._drop(lambda k, row: k[0] == board and k[2] == day)

    def logged_between(self, first, last):
        return [row for k, row in self.rows.items() if first <= k[2] <= last]


@pytest.fixture
def boards(monkeypatch):
    """The in-memory table, today's boards live, Puzzmo's day fixed at noon."""
    import routes.bongo as rt
    memory = MemoryBoards()
    monkeypatch.setattr(rt, 'store_board', memory.store)
    monkeypatch.setattr(rt, 'store_approval', memory.approve)
    monkeypatch.setattr(rt, 'remove_approval', memory.unapprove)
    monkeypatch.setattr(rt, 'remove_board', memory.remove)
    monkeypatch.setattr(rt, 'rows_logged_between', memory.logged_between)
    monkeypatch.setattr(rt, 'BONGO_BOARDS_LIVE', True)
    _at(monkeypatch, 12)
    # Every read is fresh: the memo has a test of its own.
    monkeypatch.setattr(rt._boards, 'fresh', 0)
    return memory


def _at(monkeypatch, hour, day=DAY):
    import routes.bongo as rt
    when = rt.GAME_TZ.localize(datetime(day.year, day.month, day.day, hour, 0))
    monkeypatch.setattr(rt, '_game_now', lambda: when)


def _solve(client, data=DATA, **body):
    resp = client.post('/bongo', json=dict({'board': data}, **body))
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()['plan']


def _words(plan):
    return [w['word'] for w in plan['rows'] + [plan['bonus']] if w]


def _log(client, player, data=DATA, source='typed', day=DAY):
    body = {'action': 'log_board', 'board': data, 'source': source, 'day': day.isoformat()}
    resp = client.post('/bongo', headers=_player(player), json=body)
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _reply(client, player=99):
    return client.post('/bongo', headers=_player(player), json={'action': 'todays_boards'}).get_json()


def _todays(client, player=99):
    return _reply(client, player)['boards']


def _served(data=DATA, approved=False):
    return {'board': data, 'approved': approved}


def _approve(client, auth, board=BOARD, day=DAY):
    return client.post('/bongo_admin/approve_typed_board', headers=auth,
                       data={'board': board, 'played_on': day.isoformat()})


# --- solves -------------------------------------------------------------------------

def test_a_solve_is_a_board_of_listed_words(client, bongo_lexicon):
    plan = _solve(client)
    assert plan['status'] in ('best', 'found') and plan['points'] <= plan['limit']
    assert all(word in bongo_lexicon for word in _words(plan)) and len(_words(plan)) >= 5
    assert [len(row) for row in plan['grid']] == [5] * 5


def test_no_offensive_word_is_ever_an_answer(client, bongo_lexicon):
    # The list has them (players may play them); the page never puts one up.
    import os

    from data import data_folder, words
    from functions.phrase_solver import is_blocked, load_blocklist
    blocklist = load_blocklist(os.path.join(data_folder, 'phrase_blocklist.txt'))
    bad = {w for w in words if 3 <= len(w) <= 5 and is_blocked(w, blocklist)}
    assert len(bad) > 20 and not any(w in bongo_lexicon for w in bad)


@pytest.mark.parametrize('body, why', [
    ({}, 'board needs'), ({'board': 'x'}, 'board needs'), ({'board': dict(DATA, grid=['11111'])}, '5 rows'),
    ({'board': dict(DATA, line=[0, -1, 0, -1, -1])}, 'bonus line'),
    ({'board': DATA, 'exclude': 'cat'}, 'exclude'), ({'board': DATA, 'exclude': ['c4t']}, 'exclude'),
    ({'board': DATA, 'marks': ['cat']}, 'marks'), ({'board': DATA, 'marks': {'cat': 1}}, 'marks'),
    ({'board': DATA, 'marks': {'cats and dogs': True}}, 'marks'),
])
def test_bad_requests_are_400s(client, body, why):
    resp = client.post('/bongo', json=body)
    assert resp.status_code == 400 and why in resp.get_json()['error']


def test_refused_words_never_come_back(client):
    words = _words(_solve(client))
    assert not set(words) & set(_words(_solve(client, exclude=words)))


def test_a_word_marked_by_the_player_is_scored_their_way(client):
    # Every word of the answer said to be without its 30%: none of them
    # still claims it.
    plan = _solve(client)
    common = [w['word'] for w in plan['rows'] + [plan['bonus']] if w and w['common']]
    assert common
    again = _solve(client, marks=dict.fromkeys(common, False))
    assert not [w for w in again['rows'] + [again['bonus']] if w and w['common'] and w['word'] in common]
    assert again['points'] < plan['points'] or plan['status'] == 'found'


def test_a_solve_is_worked_out_once(client, monkeypatch):
    import routes.bongo as rt
    calls = []
    real = bg.plan
    monkeypatch.setattr(rt.bg, 'plan', lambda *a, **k: calls.append(1) or real(*a, **k))
    assert _solve(client) == _solve(client, first_solve=True) and len(calls) == 1
    # Another player's marks or hidden words are another board.
    _solve(client, marks={'stone': False})
    _solve(client, exclude=['stone'])
    assert len(calls) == 3


def test_a_solve_while_another_runs_gets_a_quick_answer(client, monkeypatch):
    import routes.bongo as rt
    monkeypatch.setattr(rt, 'WAIT_SECONDS', 0.05)
    monkeypatch.setattr(rt, 'QUICK_SECONDS', 0.0)
    assert rt._search_lock.acquire()
    try:
        plan = _solve(client)
    finally:
        rt._search_lock.release()
    # Quick, unless it happened to prove its board the best.
    assert plan['quick'] is (plan['status'] == 'found') and len(_words(plan)) >= 5
    # Not kept: the next request works it out properly.
    assert not rt._plans and 'quick' not in _solve(client)


def test_the_memo_stays_small(client, monkeypatch):
    # The dyno has 512 MB for the whole site.
    import routes.bongo as rt
    monkeypatch.setattr(rt, 'PLAN_MEMO', 3)
    monkeypatch.setattr(rt, 'SOLVE_SECONDS', 0)
    for seed in range(40, 45):
        _solve(client, _data(seed))
    assert len(rt._plans) == 3 and all(isinstance(text, bytes) and len(text) < 1500 for text in rt._plans.values())


def test_the_word_list_is_built_with_its_corrections():
    import routes.bongo as rt
    first = rt._build_lexicon({'stone'}, {'zzyzx'})
    second = rt._build_lexicon(set(), set())
    assert 'stone' not in first and 'zzyzx' in first
    assert 'stone' in second and 'zzyzx' not in second
    assert first.serial != second.serial


def test_the_page_renders_with_its_marker(client):
    html = client.get('/bongo').get_data(as_text=True)
    assert 'id="bgo-data-ok"' in html
    assert html.count('class="bgo-sq"') == bg.CELLS
    assert '/bongo_admin' not in html and 'bongoApproveState_v1' not in html


def test_the_faq_matches_its_json_ld(client):
    # Every question and answer in the JSON-LD is in the section players
    # see: the scripts come out first, so the JSON-LD can't match itself.
    html = client.get('/bongo').get_data(as_text=True)
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    faq = next(d for d in map(json.loads, blocks) if d.get('@type') == 'FAQPage')
    assert len(faq['mainEntity']) >= 8
    page = re.sub(r'<script.*?</script>', ' ', html, flags=re.S)
    visible = ' '.join(markupsafe.Markup(re.sub(r'<[^>]+>', ' ', page)).unescape().split())
    for q in faq['mainEntity']:
        assert ' '.join(q['name'].split()) in visible, q['name']
        assert ' '.join(q['acceptedAnswer']['text'].split()) in visible, q['name']


# --- today's boards -------------------------------------------------------------------

def test_two_players_with_the_same_board_serve_it(client, boards):
    _log(client, 1)
    assert _todays(client) == []
    # Its letters in another order: the same board.
    _log(client, 2, dict(DATA, tiles=dict(reversed(list(DATA['tiles'].items())))))
    assert _todays(client) == [_served()]


@pytest.mark.parametrize('change', [
    {'tiles': dict(DATA['tiles'], B=[1, DATA['tiles']['B'][1] + 1])},
    {'grid': DATA['grid'][::-1]}, {'line': DATA['line'][3::-1] + [-1]}])
def test_other_points_or_squares_are_another_board(client, boards, change):
    _log(client, 1)
    _log(client, 2, dict(DATA, **change))
    assert len(boards.rows) == 2 and _todays(client) == []


def test_players_on_one_network_count_once(client, boards):
    _log(client, '2001:db8:1:1::1')
    _log(client, '2001:db8:1:2::1')
    assert _todays(client) == []
    _log(client, 3)
    assert _todays(client) == [_served()]


def test_a_board_missing_something_is_solved_but_never_logged(client, boards):
    for data in (SHORT, dict(DATA, grid=['11111'] * 5), dict(DATA, line=[-1] * 5)):
        assert _words(_solve(client, data))
        _log(client, 1, data)
        _log(client, 2, data)
    assert boards.rows == {} and _todays(client) == []


def test_an_offered_board_edited_back_does_not_vote(client, boards):
    _log(client, 1)
    _log(client, 2)
    assert _todays(client) == [_served()]
    # Loaded, changed and changed back: still the board on offer.
    _log(client, 3, source='edited')
    assert len(boards.rows) == 2


def test_one_player_logs_at_most_ten_boards_a_day(client, boards):
    for seed in range(20, 32):
        _log(client, 1, _data(seed))
    assert len(boards.rows) == 10


def test_a_board_counts_for_the_day_it_was_started_today_or_yesterday(client, boards):
    _log(client, 1, day=DAY - timedelta(days=1))
    _log(client, 2, day=DAY - timedelta(days=5))
    assert sorted(k[2] for k in boards.rows) == [DAY - timedelta(days=1), DAY]


def test_yesterdays_board_is_offered_for_the_first_hours(client, boards, monkeypatch):
    import routes.bongo as rt
    _log(client, 1, day=DAY - timedelta(days=1))
    _log(client, 2, day=DAY - timedelta(days=1))
    _at(monkeypatch, rt.YESTERDAY_HOURS - 1)
    reply = _reply(client)
    assert reply['boards'] == [] and reply['yesterday'] == [_served()]
    assert reply['yesterday_day'] == (DAY - timedelta(days=1)).isoformat()
    _at(monkeypatch, rt.YESTERDAY_HOURS)
    assert _reply(client)['yesterday'] == []


def test_a_new_day_starts_at_midnight_central():
    import pytz

    import routes.bongo as rt
    utc = datetime(2027, 1, 2, 6, 0, tzinfo=pytz.utc)
    assert utc.astimezone(rt.GAME_TZ).date() == DAY
    assert (utc - timedelta(seconds=1)).astimezone(rt.GAME_TZ).date() == date(2027, 1, 1)


def test_the_dark_launch_logs_but_offers_nothing(client, boards, monkeypatch):
    import routes.bongo as rt
    monkeypatch.setattr(rt, 'BONGO_BOARDS_LIVE', False)
    _log(client, 1)
    _log(client, 2)
    assert len(boards.rows) == 2 and _todays(client) == []
    html = client.get('/bongo').get_data(as_text=True)
    assert 'id="bgo-shared"' not in html


def test_the_approval_comes_first_and_at_most_two_a_day(client, boards, monkeypatch):
    for data in (OTHER_DATA, THIRD_DATA):
        _log(client, 1, data)
        _log(client, 2, data)
    _approve(client, _admin_headers(monkeypatch))
    served = _todays(client)
    assert served[0] == _served(approved=True) and len(served) == 2 and not served[1]['approved']


def test_a_damaged_stored_board_is_never_offered(client, boards, monkeypatch):
    bad = '<SCRIPT>!/' + BOARD
    for voter in ('a' * 32, 'b' * 32):
        boards.rows[(bad, voter, DAY)] = (bad, 'typed', voter, DAY, boards.tick(), voter)
    assert _todays(client) == []
    html = client.get('/bongo_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'not a full board' in html and '<SCRIPT>' not in html


def test_todays_boards_are_read_once_a_minute(client, boards, monkeypatch):
    import routes.bongo as rt
    monkeypatch.setattr(rt._boards, 'fresh', 60)
    reads = []
    real = boards.logged_between
    monkeypatch.setattr(rt, 'rows_logged_between', lambda a, b: reads.append(1) or real(a, b))
    _todays(client)
    _todays(client)
    _solve(client)
    assert len(reads) == 1


def test_the_page_arrives_with_the_boards_its_last_lookup_found(client, boards):
    _log(client, 1)
    _log(client, 2)
    assert json.dumps(DATA['grid']) not in client.get('/bongo').get_data(as_text=True)
    _todays(client)
    assert json.dumps(DATA['grid']) in client.get('/bongo').get_data(as_text=True)


# --- word reports -------------------------------------------------------------------------

@pytest.fixture
def votes(monkeypatch):
    import routes.bongo as rt
    calls = []
    monkeypatch.setattr(rt.BONGO_CROWD, 'record_vote', lambda *a, **k: calls.append(('vote',) + a) or False)
    monkeypatch.setattr(rt.BONGO_CROWD, 'retract_vote', lambda *a, **k: calls.append(('retract',) + a))
    return calls


def _vote(client, action, word, **body):
    return client.post('/bongo', json=dict({'action': action, 'word': word, 'board': DATA}, **body))


def test_a_refused_word_of_the_answer_is_a_vote(client, votes):
    word = _words(_solve(client))[0]
    assert _vote(client, 'reject', word, mode='help').get_json() == {'status': 'success'}
    assert votes == [('vote', word, 'invalid', BOARD.replace('/', ':'), 'help')]


@pytest.mark.parametrize('word', ['zesty', 'qqq'])
def test_a_word_the_board_could_not_show_is_no_vote(client, votes, word):
    # ZESTY needs two tiles this tray lacks; QQQ isn't listed.
    resp = _vote(client, 'reject', word)
    assert resp.status_code == 200 and votes == []


def test_taking_a_cross_back(client, votes):
    _vote(client, 'restore', 'stone')
    assert votes[0][:3] == ('retract', 'stone', 'invalid')


def test_a_word_bongo_took_that_the_list_lacks(client, votes):
    assert _vote(client, 'suggest_missing', 'Stomb').get_json() == {'status': 'success', 'result': 'recorded', 'word': 'stomb'}
    assert votes[0][:3] == ('vote', 'stomb', 'missing')
    # The wild can be one letter the tray hasn't got, not two.
    assert _vote(client, 'suggest_missing', 'stomz').get_json()['result'] == 'recorded'
    resp = _vote(client, 'suggest_missing', 'zzst')
    assert resp.status_code == 400 and "can't be spelled" in resp.get_json()['error']
    assert _vote(client, 'suggest_missing', 'stone').get_json()['result'] == 'already_listed'
    assert _vote(client, 'suggest_missing', 'stones').status_code == 400
    assert len(votes) == 2


def test_a_word_list_change_makes_the_solver_plan_again(client):
    import routes.bongo as rt
    _solve(client)
    assert len(rt._plans) == 1
    rt._forget_words()
    assert len(rt._plans) == 0


# --- admin ----------------------------------------------------------------------------------

def test_approving_serves_at_once_and_one_a_day(client, boards, monkeypatch):
    import routes.bongo as rt
    auth = _admin_headers(monkeypatch)
    where = _approve(client, auth).headers['Location']
    assert 'success=' in where and 'points' in where and 'in+place+of' not in where
    assert _todays(client) == [_served(approved=True)]
    assert rt.known_plan(bg.parse_board(DATA)) is not None
    where = _approve(client, auth, board=OTHER).headers['Location']
    assert 'in+place+of+your+earlier+board' in where
    assert _todays(client) == [_served(OTHER_DATA, approved=True)]


def test_approving_searches_again_unless_proven_and_keeps_the_better_answer(client, boards, monkeypatch):
    import routes.bongo as rt
    auth = _admin_headers(monkeypatch)
    good = _solve(client)
    asked = []

    def plan(points, status):
        def search(board, lexicon, pop, exclude, marks, seconds):
            asked.append(seconds)
            return dict(good, points=points, status=status)
        return search

    rt._plans.clear()
    monkeypatch.setattr(rt, 'ADMIN_SOLVE_SECONDS', 15.0)
    monkeypatch.setattr(rt.bg, 'plan', plan(500, 'found'))
    _solve(client)
    monkeypatch.setattr(rt.bg, 'plan', plan(400, 'found'))
    _approve(client, auth)
    assert asked == [rt.SOLVE_SECONDS, 15.0] and _solve(client)['points'] == 500
    monkeypatch.setattr(rt.bg, 'plan', plan(600, 'best'))
    _approve(client, auth)
    _approve(client, auth)          # proven now: nothing left to look for
    assert len(asked) == 3 and _solve(client)['points'] == 600


@pytest.mark.parametrize('change, why', [
    ({'board': 'JUNK'}, 'Not+a+board'), ({'board': _text(SHORT)}, 'Not+a+board'),
    ({'board': BOARD + ' '}, 'Not+a+board'), ({'played_on': 'soon'}, 'date')])
def test_a_bad_approval_changes_nothing(client, boards, monkeypatch, change, why):
    data = dict({'board': BOARD, 'played_on': DAY.isoformat()}, **change)
    resp = client.post('/bongo_admin/approve_typed_board', headers=_admin_headers(monkeypatch), data=data)
    assert 'error=' in resp.headers['Location'] and why in resp.headers['Location'] and boards.rows == {}


def test_undo_is_for_one_day_and_remove_takes_everything_that_day(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    _approve(client, auth, day=DAY + timedelta(days=1))
    _log(client, 1)
    form = {'board': BOARD, 'played_on': DAY.isoformat()}
    resp = client.post('/bongo_admin/unapprove_board', headers=auth, data=form)
    assert 'success=' in resp.headers['Location']
    assert {(row[1], k[2]) for k, row in boards.rows.items()} == {('admin', DAY + timedelta(days=1)), ('typed', DAY)}
    resp = client.post('/bongo_admin/unapprove_board', headers=auth, data=form)
    assert 'not+approved' in resp.headers['Location']
    resp = client.post('/bongo_admin/remove_board', headers=auth, data=form)
    assert 'Removed+1+entry' in resp.headers['Location']


def test_the_admin_page_shows_each_day_and_known_answers(client, boards, monkeypatch):
    _log(client, 1)
    _log(client, 2, OTHER_DATA)
    _log(client, 3, OTHER_DATA)
    plan = _solve(client, OTHER_DATA)
    html = client.get('/bongo_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'needs 1 more player' in html and 'Served' in html and 'not worked out yet' in html
    assert f"<strong>{plan['points']:,} points</strong>" in html and ' + '.join(_words(plan)).upper() in html
    assert '/bongo_admin/board?board=' in html and 'href="/bongo_admin/board"' in html


def test_the_board_entry_page_opens_a_board_and_never_logs(client, boards, monkeypatch):
    from urllib.parse import quote
    auth = _admin_headers(monkeypatch)
    html = client.get(f'/bongo_admin/board?board={quote(BOARD)}&day=2027-01-01', headers=auth).get_data(as_text=True)
    assert json.dumps(DATA['grid']) in html and 'value="2027-01-01"' in html and 'bongoApproveState_v1' in html
    html = client.get('/bongo_admin/board?board=JUNK', headers=auth).get_data(as_text=True)
    assert 'Not a board' in html and 'const PRELOAD = null' in html
    assert client.post('/bongo_admin/board', headers=auth, json={'board': DATA}).get_json()['plan']
    resp = client.post('/bongo_admin/board', headers=auth, json={'action': 'log_board', 'board': DATA, 'source': 'typed'})
    assert resp.status_code == 400 and boards.rows == {}


def test_the_board_entry_page_has_the_paste_box_and_players_dont(client, monkeypatch):
    assert_paste_box(client, _admin_headers(monkeypatch), '/bongo_admin/board', '/bongo', 'bgo')


ADMIN_POSTS = ('/bongo_admin/board', '/bongo_admin/approve_typed_board', '/bongo_admin/unapprove_board',
               '/bongo_admin/remove_board', '/bongo_admin/add_word', '/bongo_admin/remove_word')


@pytest.mark.parametrize('path', ADMIN_POSTS)
@pytest.mark.parametrize('sent', [{'Sec-Fetch-Site': 'cross-site'}, {'Origin': 'https://evil.example'}])
def test_another_sites_post_is_refused_password_and_all(client, boards, monkeypatch, path, sent):
    resp = client.post(path, headers=dict(_admin_headers(monkeypatch), **sent),
                       data={'board': BOARD, 'played_on': DAY.isoformat()})
    assert resp.status_code == 403 and boards.rows == {}


@pytest.mark.parametrize('path', ADMIN_POSTS + ('/bongo_admin',))
def test_the_admin_pages_need_the_password(client, path):
    assert (client.get if path == '/bongo_admin' else client.post)(path).status_code == 401


def test_a_database_error_is_said_on_the_admin_page(client, monkeypatch):
    auth = _admin_headers(monkeypatch)      # no table: conftest's cursor fails
    html = client.get('/bongo_admin', headers=auth).get_data(as_text=True)
    assert 'bongo_boards.sql' in html and 'bongo_crowd.sql' in html
    form = {'board': BOARD, 'played_on': DAY.isoformat()}
    for path in ('approve_typed_board', 'unapprove_board', 'remove_board'):
        resp = client.post('/bongo_admin/' + path, headers=auth, data=form)
        assert 'Database+error' in resp.headers['Location'], path


# --- the SQL itself ---------------------------------------------------------------------

# A lock that's free, and a player with no boards yet.
FREE = {'GET_LOCK': (1,), 'RELEASE_LOCK': (1,), 'SELECT COUNT(*)': (0,)}


def test_the_writes_say_what_they_mean(monkeypatch):
    import routes.bongo as rt
    db = _ScriptedDB(answers=dict(FREE))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, 'p' * 32, BOARD, 'typed')
    assert [s.split('(')[0] for s, _ in db.executed] == [
        'SELECT GET_LOCK', 'SELECT COUNT', 'INSERT INTO bongo_boards ', 'SELECT RELEASE_LOCK']
    lock = 'bongo:' + 'v' * 32 + ':2027-01-02'
    assert db.executed[0][1] == (lock, rt.LOCK_SECONDS) and len(lock) <= 64
    [(sql, params)] = db.statements('INSERT INTO bongo_boards')
    assert 'AS new ON DUPLICATE KEY UPDATE source = new.source' in sql
    assert params[:5] == (DAY, 'v' * 32, 'p' * 32, BOARD, 'typed') and sql.count('%s') == len(params)
    rt.store_approval(DAY, BOARD)
    # Only the other approval that day goes.
    [(sql, params)] = db.statements('DELETE FROM bongo_boards')
    assert 'source = %s' in sql and 'board <> %s' in sql and params == ('admin', DAY, BOARD)
    sql, params = db.statements('INSERT INTO bongo_boards')[-1]
    assert params[:4] == (DAY, 'admin', BOARD, 'admin') and sql.count('%s') == len(params)
    assert [s.split(' ')[0] for s, _ in db.executed[-5:]] == ['SELECT', 'START', 'DELETE', 'INSERT', 'SELECT']
    failing = _ScriptedDB(answers=dict(FREE), fail='INSERT INTO bongo_boards')
    monkeypatch.setattr(rt, 'db_cursor', failing)
    with pytest.raises(RuntimeError):
        rt.store_approval(DAY, BOARD)
    assert failing.commits == 0
    monkeypatch.setattr(rt, 'db_cursor', db)
    assert rt.remove_approval(BOARD, DAY) == 1
    assert 'source = %s' in db.executed[-1][0] and db.executed[-1][1] == (BOARD, 'admin', DAY)
    assert rt.remove_board(BOARD, DAY) == 1
    assert db.executed[-1][1] == (BOARD, DAY)
    rt.rows_logged_between(DAY, DAY)
    assert db.executed[-1][1] == (DAY, DAY)


def test_a_player_over_the_daily_limit_logs_nothing(monkeypatch):
    import routes.bongo as rt
    db = _ScriptedDB(answers=dict(FREE, **{'SELECT COUNT(*)': (rt.BOARDS_PER_PLAYER_PER_DAY,)}))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, None, BOARD, 'typed')
    assert not db.statements('INSERT INTO bongo_boards')
    assert db.executed[-1][0].startswith('SELECT RELEASE_LOCK')


def test_a_failed_log_or_read_alerts_and_the_page_carries_on(client, capsys):
    from monitoring import alerts
    alerts.reset_throttle()
    _log(client, 1)              # conftest's cursor fails
    assert _todays(client) == []
    out = ''.join(capsys.readouterr())
    assert 'bongo_board_log_failed' in out and 'bongo_board_read_failed' in out


@pytest.mark.parametrize('field', ['board', 'tiles', 'grid', 'line', 'exclude', 'marks', 'word', 'source', 'day', 'mode'])
def test_hostile_values_never_reach_the_sql_or_crash(client, monkeypatch, field):
    import routes.bongo as rt
    db = _ScriptedDB(answers=dict(FREE))
    monkeypatch.setattr(rt, 'db_cursor', db)
    monkeypatch.setattr(rt, 'SOLVE_SECONDS', 0)
    hostile = ["'; DROP TABLE x; --", {'a': 1}, {"A'; DROP": [1, 5]}, {'A': [1, 10 ** 30]}, [[['x']]], 10 ** 30,
               None, '<script>', ['a'] * 1000, [None] * 5]
    for value in hostile:
        for action in ('log_board', 'reject', 'suggest_missing', None):
            body = {'board': DATA, 'source': 'typed', 'word': 'stone'}
            if field in DATA:
                body['board'] = dict(DATA, **{field: value})
            else:
                body[field] = value
            if action:
                body['action'] = action
            resp = client.post('/bongo', json=body)
            assert resp.status_code in (200, 400), (field, value, action, resp.status_code)
    for sql, _params in db.executed:
        assert 'DROP' not in sql and '<script>' not in sql


def test_a_body_that_is_not_a_json_object_is_a_400(client):
    for raw in ('[]', '"x"', '1', 'null'):
        resp = client.post('/bongo', data=raw, content_type='application/json')
        assert resp.status_code == 400
