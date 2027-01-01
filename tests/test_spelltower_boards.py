"""SpellTower's page, solves, today's boards, word reports and
/spelltower_admin (routes/spelltower.py).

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

from functions import spelltower as st
from support import _admin_headers, _ScriptedDB, _player, assert_paste_box

DAY = date(2026, 12, 31)
LETTERS = 'EEEEEEEEEEEETTTTTTTTTAAAAAAAAOOOOOOOIIIIIIINNNNNNNSSSSSSRRRRRRHHHHHLLLLDDDDCCCUUUMMMFFPPGGWWYYBVK'


def _rows(seed):
    """A made-up tower: random letters, with 3 star tiles and 4 blank ones."""
    rng = random.Random(seed)
    tiles = [rng.choice(LETTERS) for _ in range(st.CELLS)]
    special = rng.sample(range(st.CELLS), 7)
    for t in special[:3]:
        tiles[t] = tiles[t].lower()
    for t in special[3:]:
        tiles[t] = st.BLANK
    return [''.join(tiles[i:i + st.WIDTH]) for i in range(0, st.CELLS, st.WIDTH)]


ROWS, OTHER_ROWS, THIRD_ROWS = _rows(1), _rows(2), _rows(3)
BOARD, OTHER, THIRD = ('/'.join(r) for r in (ROWS, OTHER_ROWS, THIRD_ROWS))
# A board from partway through a game: the top row cleared.
PARTWAY = ['.........'] + ROWS[1:]
# The bottom row's first three letters, left to right (none of them blank).
PATH = [[12, 0], [12, 1], [12, 2]]
assert st.BLANK not in ROWS[12][:3]


class MemoryBoards:
    """Stands in for spelltower_boards: the writers write here and the
    readers read back, rows in routes.spelltower._COLUMNS order."""

    def __init__(self):
        self.rows = {}
        self.clock = datetime(2026, 12, 31, 6, 0)

    def tick(self):
        self.clock += timedelta(minutes=1)
        return self.clock

    def store(self, day, voter, prefix, board, source):
        import routes.spelltower as rt
        others = {b for (b, v, d) in self.rows if v == voter and d == day and b != board}
        if len(others) >= rt.BOARDS_PER_PLAYER_PER_DAY:
            return
        self.rows[(board, voter, day)] = (board, source, voter, day, self.tick(), prefix, None, None)

    def approve(self, day, board, site):
        replaced = self._drop(lambda k, row: row[1] == 'admin' and k[2] == day and row[6] == site and k[0] != board)
        key = (board, f'admin:{site}', day)
        route = self.rows[key][7] if key in self.rows else None
        self.rows[key] = (board, 'admin', key[1], day, self.tick(), None, site, route)
        return replaced

    def route(self, day, board, route):
        for key, row in self.rows.items():
            if key[0] == board and key[2] == day and row[1] == 'admin':
                self.rows[key] = row[:7] + (json.dumps(route),)

    def saved_routes(self, board):
        return [json.loads(row[7]) for key, row in self.rows.items() if key[0] == board and row[7]]

    def _drop(self, which):
        gone = [k for k, row in self.rows.items() if which(k, row)]
        for k in gone:
            del self.rows[k]
        return len(gone)

    def unapprove(self, board, day, site):
        return self._drop(lambda k, row: k[0] == board and row[1] == 'admin' and k[2] == day and row[6] == site)

    def remove(self, board, day):
        return self._drop(lambda k, row: k[0] == board and k[2] == day)

    def logged_between(self, first, last):
        return [row for k, row in self.rows.items() if first <= k[2] <= last]


@pytest.fixture
def boards(monkeypatch):
    """The in-memory table, today's boards live, Puzzmo's day fixed at noon."""
    import routes.spelltower as rt
    memory = MemoryBoards()
    monkeypatch.setattr(rt, 'store_board', memory.store)
    monkeypatch.setattr(rt, 'store_approval', memory.approve)
    monkeypatch.setattr(rt, 'store_route', memory.route)
    monkeypatch.setattr(rt, 'saved_routes', memory.saved_routes)
    monkeypatch.setattr(rt, 'remove_approval', memory.unapprove)
    monkeypatch.setattr(rt, 'remove_board', memory.remove)
    monkeypatch.setattr(rt, 'rows_logged_between', memory.logged_between)
    monkeypatch.setattr(rt, 'SPELLTOWER_BOARDS_LIVE', True)
    _at(monkeypatch, 12)
    # Every read is fresh: the memo has a test of its own.
    monkeypatch.setattr(rt._boards, 'fresh', 0)
    return memory


def _at(monkeypatch, hour, day=DAY):
    import routes.spelltower as rt
    when = rt.GAME_TZ.localize(datetime(day.year, day.month, day.day, hour, 0))
    monkeypatch.setattr(rt, '_game_now', lambda: when)


def _solve(client, rows=ROWS, **body):
    resp = client.post('/spelltower', json=dict({'board': rows}, **body))
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def _log(client, player, rows=ROWS, source='typed', day=DAY):
    body = {'action': 'log_board', 'board': rows, 'source': source, 'day': day.isoformat()}
    resp = client.post('/spelltower', headers=_player(player), json=body)
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _reply(client, player=99):
    return client.post('/spelltower', headers=_player(player), json={'action': 'todays_boards'}).get_json()


def _todays(client, player=99):
    return _reply(client, player)['boards']


def _served(rows=ROWS, site=None):
    return {'rows': rows, 'approved': site is not None, 'site': site}


def _approve(client, auth, board=BOARD, day=DAY, site='puzzmo'):
    return client.post('/spelltower_admin/approve_typed_board', headers=auth,
                       data={'board': board, 'played_on': day.isoformat(), 'site': site})


def _lexicon():
    import routes.spelltower as rt
    return rt.get_lexicon()


# --- solves -------------------------------------------------------------------------

def _replay(rows, reply):
    """Play the reply's route on the board: every word is in the list, every
    step's points and board are the engine's, and the totals add up."""
    board = st.parse_board(rows)
    plan = reply['plan']
    for step in plan['route']:
        word, points, board = st.play(board, step['path'])
        assert (word, points) == (step['word'], step['points']) and word in _lexicon()
        assert st.board_rows(board) == step['after']
    assert plan['points'] == sum(s['points'] for s in plan['route'])
    assert (plan['bonus'], plan['left']) == (st.end_bonus(board), st.tiles_left(board))


def test_a_solve_is_a_route_that_works(client):
    reply = _solve(client)
    assert reply['board'] == ROWS and reply['played'] == [] and reply['plan']['status'] == 'route'
    _replay(ROWS, reply)


def test_a_solve_after_played_words(client):
    full = _solve(client)['plan']
    first = full['route'][0]
    reply = _solve(client, played=[first['path']])
    assert reply['board'] == first['after']
    assert reply['played'] == [{'word': first['word'], 'points': first['points'], 'listed': True}]
    _replay(first['after'], reply)
    # Playing the route's own word never costs points: the rest of the route
    # is where the next search starts.
    assert first['points'] + reply['plan']['points'] + reply['plan']['bonus'] >= full['points'] + full['bonus']


def test_a_word_of_the_players_own_need_not_be_listed(client):
    word, points, board = st.play(st.parse_board(ROWS), PATH)
    reply = _solve(client, played=[PATH])
    assert reply['played'] == [{'word': word, 'points': points, 'listed': word in _lexicon()}]
    assert reply['board'] == st.board_rows(board)


def test_a_board_from_partway_through_a_game_is_solved(client):
    reply = _solve(client, PARTWAY)
    assert reply['board'] == PARTWAY
    _replay(PARTWAY, reply)


@pytest.mark.parametrize('body, why', [
    ({'board': ROWS[:12]}, '13 rows'),
    ({'board': ['ABCDEFGHI', 'ABCD.FGHI'] + ROWS[2:]}, 'empty under a tile'),
    ({'board': ['ABCDEFGH'] * 13}, '9 squares'),
    ({'board': ROWS, 'exclude': 'cat'}, 'exclude'),
    ({'board': ROWS, 'exclude': ['c4t']}, 'exclude'),
    ({'board': ROWS, 'played': 'x'}, 'played'),
    ({'board': ROWS, 'played': [[]] * 99}, 'played'),
    ({'board': ROWS, 'played': [[[12, 0], [12, 2], [12, 3]]]}, 'played word 1'),
    ({'board': ROWS, 'played': [[[12, 0], [12, 1], [99, 9]]]}, 'played word 1'),
])
def test_bad_requests_are_400s(client, body, why):
    resp = client.post('/spelltower', json=body)
    assert resp.status_code == 400 and why in resp.get_json()['error']


def test_excluded_words_never_come_back(client):
    def shown(plan):
        return {s['word'] for s in plan['route']} | {t['word'] for t in plan['top']} | {
            t['word'] for s in plan['route'] for t in s['top']}
    words = sorted(shown(_solve(client)['plan']))
    assert not set(words) & shown(_solve(client, exclude=words)['plan'])


def test_a_solve_is_worked_out_once(client, monkeypatch):
    import routes.spelltower as rt
    calls = []
    real = st.plan
    monkeypatch.setattr(rt.st, 'plan', lambda *a, **k: calls.append(1) or real(*a, **k))
    assert _solve(client) == _solve(client, first_solve=True) and len(calls) == 1


def test_a_solve_while_another_runs_gets_a_quick_route(client, monkeypatch):
    import routes.spelltower as rt
    monkeypatch.setattr(rt, 'WAIT_SECONDS', 0.05)
    assert rt._search_lock.acquire()
    try:
        reply = _solve(client)
    finally:
        rt._search_lock.release()
    assert reply['plan'].get('quick') is True
    _replay(ROWS, reply)
    # Not kept: the next request works it out properly.
    assert 'quick' not in _solve(client)['plan']


def test_the_memos_stay_small(client, monkeypatch):
    # The dyno has 512 MB for the whole site.
    import routes.spelltower as rt
    monkeypatch.setattr(rt, 'PLAN_MEMO', 3)
    monkeypatch.setattr(rt, 'KNOWN_BOARDS', 2)
    monkeypatch.setattr(rt, 'SOLVE_SECONDS', 0)
    for seed in range(40, 45):
        _solve(client, _rows(seed))
    assert len(rt._plans) == 3 and len(rt._known) == 2
    assert all(isinstance(text, bytes) for text in rt._plans.values())


def test_the_word_list_is_built_with_its_corrections(monkeypatch, tmp_path):
    import routes.spelltower as rt
    monkeypatch.setattr(rt, 'LEXICON_FOLDER', str(tmp_path / 'spelltower'))
    first = rt._build_lexicon({'stone'}, {'zzyzx'})
    second = rt._build_lexicon(set(), set())
    assert 'stone' not in first and 'zzyzx' in first
    assert 'stone' in second and 'zzyzx' not in second
    assert first.serial != second.serial
    # A disk that can't take the file costs memory, not the solver.
    monkeypatch.setattr(st.Lexicon, 'on_disk', lambda self, folder: (_ for _ in ()).throw(OSError('full')))
    assert 'stone' in rt._build_lexicon(set(), set())


def test_the_page_renders_with_its_marker(client):
    html = client.get('/spelltower').get_data(as_text=True)
    assert 'id="spt-data-ok"' in html
    assert html.count('class="spt-tile todo"') == st.CELLS
    assert '/spelltower_admin' not in html and 'spellTowerApproveState_v1' not in html


def test_the_faq_matches_its_json_ld(client):
    # Every question and answer in the JSON-LD is in the section players
    # see: the scripts come out first, so the JSON-LD can't match itself.
    html = client.get('/spelltower').get_data(as_text=True)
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
    _log(client, 2)
    assert _todays(client) == [_served()]


def test_a_star_or_a_blank_in_another_place_is_another_board(client, boards):
    star = next(r for r in range(13) if any(ch.islower() for ch in ROWS[r]))
    _log(client, 1)
    _log(client, 2, rows=ROWS[:star] + [ROWS[star].upper()] + ROWS[star + 1:])
    assert len(boards.rows) == 2 and _todays(client) == []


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


def test_an_offered_board_edited_back_does_not_vote(client, boards):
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
    import routes.spelltower as rt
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

    import routes.spelltower as rt
    utc = datetime(2027, 1, 1, 6, 0, tzinfo=pytz.utc)
    assert utc.astimezone(rt.GAME_TZ).date() == date(2027, 1, 1)
    assert (utc - timedelta(seconds=1)).astimezone(rt.GAME_TZ).date() == DAY


def test_one_board_on_both_games_days_apart_is_served_on_each(client, boards):
    # Yahoo has repeated Puzzmo's boards on later days.
    for day in (DAY - timedelta(days=1), DAY):
        _log(client, 1, day=day)
        _log(client, 2, day=day)
    assert _todays(client) == [_served()]


def test_the_dark_launch_logs_but_offers_nothing(client, boards, monkeypatch):
    import routes.spelltower as rt
    monkeypatch.setattr(rt, 'SPELLTOWER_BOARDS_LIVE', False)
    _log(client, 1)
    _log(client, 2)
    assert len(boards.rows) == 2 and _todays(client) == []
    html = client.get('/spelltower').get_data(as_text=True)
    assert 'id="spt-shared"' not in html


def test_each_games_approval_comes_first_named_and_at_most_three_a_day(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    for seed in (31, 32):
        _log(client, 1, rows=_rows(seed))
        _log(client, 2, rows=_rows(seed))
    _approve(client, auth, board=OTHER, site='yahoo')
    _approve(client, auth)
    served = _todays(client)
    assert served[:2] == [_served(site='Puzzmo'), _served(OTHER_ROWS, site='Yahoo')]
    assert len(served) == 3 and served[2]['site'] is None


def test_a_damaged_stored_board_is_never_offered(client, boards, monkeypatch):
    bad = '<SCRIPT>!/' + '/'.join(ROWS[1:])
    for voter in ('a' * 32, 'b' * 32):
        boards.rows[(bad, voter, DAY)] = (bad, 'typed', voter, DAY, boards.tick(), voter, None, None)
    assert _todays(client) == []
    html = client.get('/spelltower_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'not a full board' in html and '<SCRIPT>' not in html


def test_todays_boards_are_read_once_a_minute(client, boards, monkeypatch):
    import routes.spelltower as rt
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
    _todays(client)
    html = client.get('/spelltower').get_data(as_text=True)
    assert json.dumps(ROWS) in html


# --- word reports -------------------------------------------------------------------------

@pytest.fixture
def votes(monkeypatch):
    import routes.spelltower as rt
    calls = []
    monkeypatch.setattr(rt.SPELLTOWER_CROWD, 'record_vote', lambda *a, **k: calls.append(('vote',) + a) or False)
    monkeypatch.setattr(rt.SPELLTOWER_CROWD, 'retract_vote', lambda *a, **k: calls.append(('retract',) + a))
    return calls


def test_a_refused_word_on_the_board_is_a_vote(client, votes):
    word = _solve(client)['plan']['route'][0]['word']
    resp = client.post('/spelltower', json={'action': 'reject', 'word': word, 'board': ROWS, 'mode': 'help'})
    assert resp.get_json() == {'status': 'success'}
    assert votes == [('vote', word, 'invalid', ':'.join(ROWS), 'help')]


@pytest.mark.parametrize('word', ['zzzzzz', 'quizzical'])
def test_a_word_the_board_could_not_show_is_no_vote(client, votes, word):
    resp = client.post('/spelltower', json={'action': 'reject', 'word': word, 'board': ROWS})
    assert resp.status_code == 200 and votes == []


def test_taking_a_cross_back(client, votes):
    client.post('/spelltower', json={'action': 'restore', 'word': 'test', 'board': ROWS})
    assert votes[0][:3] == ('retract', 'test', 'invalid')


def test_a_traced_word_missing_from_the_list(client, votes, monkeypatch):
    import routes.spelltower as rt
    word = ROWS[12][:3].lower()

    def suggest(**body):
        return client.post('/spelltower', json=dict({'action': 'suggest_missing', 'board': ROWS, 'path': PATH}, **body))

    monkeypatch.setattr(rt, 'get_lexicon', lambda: st.Lexicon.build([]))
    assert suggest().get_json() == {'status': 'success', 'result': 'recorded', 'word': word}
    assert votes[0][:3] == ('vote', word, 'missing')
    # On the board after the words before it, not the starting one.
    after = st.play(st.parse_board(ROWS), PATH)[2]
    second = suggest(played=[PATH]).get_json()['word']
    assert second == st.play(after, PATH)[0] and votes[1][1] == second
    monkeypatch.setattr(rt, 'get_lexicon', lambda: st.Lexicon.build([word]))
    assert suggest().get_json()['result'] == 'already_listed' and len(votes) == 2
    assert suggest(path=[[12, 0], [12, 2], [12, 3]]).status_code == 400 and len(votes) == 2


def test_a_word_list_change_makes_the_solver_plan_again(client):
    import routes.spelltower as rt
    _solve(client)
    assert len(rt._plans) == 1
    rt._forget_words()
    assert len(rt._plans) == 0


# --- admin ----------------------------------------------------------------------------------

def test_approving_serves_at_once_and_one_a_day_for_each_game(client, boards, monkeypatch):
    import routes.spelltower as rt
    auth = _admin_headers(monkeypatch)
    resp = _approve(client, auth)
    assert 'success=' in resp.headers['Location'] and 'Puzzmo' in resp.headers['Location'] and 'points' in resp.headers['Location']
    assert _todays(client) == [_served(site='Puzzmo')]
    assert rt.known_plan(st.parse_board(ROWS)) is not None
    resp = _approve(client, auth, board=OTHER, site='yahoo')
    assert 'in+place+of' not in resp.headers['Location'] and len(_todays(client)) == 2
    resp = _approve(client, auth, board=THIRD)
    assert 'in+place+of+your+earlier+Puzzmo+board' in resp.headers['Location']
    assert _todays(client) == [_served(THIRD_ROWS, site='Puzzmo'), _served(OTHER_ROWS, site='Yahoo')]


def test_the_approvals_route_outlives_a_restart(client, boards, monkeypatch):
    from collections import OrderedDict

    import routes.spelltower as rt
    _approve(client, _admin_headers(monkeypatch))
    [saved] = boards.saved_routes(BOARD)
    good = rt.known_plan(st.parse_board(ROWS))
    assert saved == [s['path'] for s in good['route']]
    # A new process, with no time to search: the saved route is still there.
    monkeypatch.setattr(rt, '_plans', OrderedDict())
    monkeypatch.setattr(rt, '_known', OrderedDict())
    monkeypatch.setattr(rt, 'SOLVE_SECONDS', 0)
    plan = _solve(client)['plan']
    assert plan['points'] + plan['bonus'] >= good['points'] + good['bonus']


def _searching(monkeypatch, width):
    """Every search is one narrow run, so a better route can be planted."""
    import routes.spelltower as rt
    real = st.plan
    monkeypatch.setattr(rt.st, 'plan', lambda *args: real(*args[:6], passes=((width, 0.0),)))
    return real


def _rank(plan):
    from data import word_pop
    return st.rank([(s['word'], s['points']) for s in plan['route']], plan['bonus'], word_pop)


def _restart(monkeypatch):
    from collections import OrderedDict

    import routes.spelltower as rt
    monkeypatch.setattr(rt, '_plans', OrderedDict())
    monkeypatch.setattr(rt, '_known', OrderedDict())
    rt._forget_boards()


def _good_plan(real):
    from data import word_pop
    return real(st.parse_board(ROWS), _lexicon(), word_pop, seconds=1)


def test_approving_again_keeps_the_better_route(client, boards, monkeypatch):
    good = _good_plan(_searching(monkeypatch, 1))
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    boards.route(DAY, BOARD, [s['path'] for s in good['route']])
    _restart(monkeypatch)
    # For another day, and the other game: the route is the board's.
    for day, site in ((DAY, 'puzzmo'), (DAY + timedelta(days=1), 'yahoo')):
        _approve(client, auth, day=day, site=site)
        [row] = [row for key, row in boards.rows.items() if key[2] == day]
        assert json.loads(row[7]) == [s['path'] for s in good['route']]


def test_a_better_route_found_later_replaces_the_plans_along_it(client, boards, monkeypatch):
    import routes.spelltower as rt
    good = _good_plan(_searching(monkeypatch, 1))
    first = good['route'][0]
    elsewhere = _solve(client, played=[PATH])['plan']
    # Worked out before the better route was known, by a weak search.
    weak = _solve(client, played=[first['path']])['plan']
    rest = dict(good, route=good['route'][1:])
    assert _rank(weak) < _rank(rest)
    boards.approve(DAY, BOARD, 'puzzmo')
    boards.route(DAY, BOARD, [s['path'] for s in good['route']])
    rt._forget_boards()
    assert _rank(_solve(client)['plan']) >= _rank(good)
    assert _rank(_solve(client, played=[first['path']])['plan']) >= _rank(rest)
    # A board off the route keeps its plan, and nothing is dropped twice.
    calls = []
    plan = rt.st.plan
    monkeypatch.setattr(rt.st, 'plan', lambda *args: calls.append(1) or plan(*args))
    assert _solve(client, played=[PATH])['plan'] == elsewhere
    _solve(client), _solve(client, played=[first['path']])
    assert calls == []


@pytest.mark.parametrize('saved', ['not json', '5', '[5]', '[[[0,0],[5,5],[9,9]]]', '{"a":1}'])
def test_a_damaged_saved_route_costs_nothing(client, boards, monkeypatch, saved):
    boards.approve(DAY, BOARD, 'puzzmo')
    key = (BOARD, 'admin:puzzmo', DAY)
    boards.rows[key] = boards.rows[key][:7] + (saved,)
    assert _todays(client) == [_served(site='Puzzmo')]
    _replay(ROWS, _solve(client))


@pytest.mark.parametrize('change, why', [
    ({'board': 'JUNK'}, 'Not+a+board'), ({'board': '/'.join(PARTWAY)}, 'Not+a+board'),
    ({'played_on': 'soon'}, 'date'), ({'site': ''}, 'Puzzmo+or+for+Yahoo'), ({'site': 'nyt'}, 'Puzzmo+or+for+Yahoo')])
def test_a_bad_approval_changes_nothing(client, boards, monkeypatch, change, why):
    data = dict({'board': BOARD, 'played_on': DAY.isoformat(), 'site': 'puzzmo'}, **change)
    resp = client.post('/spelltower_admin/approve_typed_board', headers=_admin_headers(monkeypatch), data=data)
    assert 'error=' in resp.headers['Location'] and why in resp.headers['Location'] and boards.rows == {}


def test_undo_is_for_one_day_and_remove_takes_everything_that_day(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    _approve(client, auth, day=DAY + timedelta(days=1))
    _log(client, 1)
    form = {'board': BOARD, 'played_on': DAY.isoformat(), 'site': 'puzzmo'}
    resp = client.post('/spelltower_admin/unapprove_board', headers=auth, data=form)
    assert 'success=' in resp.headers['Location']
    assert {(row[1], k[2]) for k, row in boards.rows.items()} == {('admin', DAY + timedelta(days=1)), ('typed', DAY)}
    resp = client.post('/spelltower_admin/unapprove_board', headers=auth, data=form)
    assert 'not+approved' in resp.headers['Location']
    resp = client.post('/spelltower_admin/remove_board', headers=auth, data=form)
    assert 'Removed+1+entry' in resp.headers['Location']


def test_one_board_can_be_both_games_on_a_day(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _log(client, 1)
    _log(client, 1)
    # As the first approvals were stored, with no site in the voter.
    boards.rows[(BOARD, 'admin', DAY)] = (BOARD, 'admin', 'admin', DAY, boards.tick(), None, 'puzzmo', None)
    assert _todays(client) == [_served(site='Puzzmo')]
    html = client.get('/spelltower_admin', headers=auth).get_data(as_text=True)
    assert 'Approved for Puzzmo' in html and 'Approve for Yahoo' in html and 'Approve for Puzzmo' not in html
    _approve(client, auth, site='yahoo')
    assert _todays(client) == [_served(site='Puzzmo and Yahoo')]
    form = {'board': BOARD, 'played_on': DAY.isoformat(), 'site': 'puzzmo'}
    resp = client.post('/spelltower_admin/unapprove_board', headers=auth, data=form)
    assert 'Puzzmo+approval+undone' in resp.headers['Location']
    assert _todays(client) == [_served(site='Yahoo')]
    # The player's own row is still one.
    assert [row[1] for row in boards.rows.values()].count('typed') == 1


def test_the_admin_page_shows_each_day_and_known_routes(client, boards, monkeypatch):
    _log(client, 1)
    _log(client, 2, rows=OTHER_ROWS)
    _log(client, 3, rows=OTHER_ROWS)
    _solve(client, OTHER_ROWS)
    html = client.get('/spelltower_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'needs 1 more player' in html and 'Served' in html and 'not worked out yet' in html
    assert re.search(r'<strong>[\d,]+ points</strong>', html)
    assert 'Approve for Puzzmo' in html and 'Approve for Yahoo' in html
    assert '/spelltower_admin/board?board=' in html and 'Game day (America/Chicago)' in html


def test_the_board_entry_page_opens_a_board_and_never_logs(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    html = client.get(f'/spelltower_admin/board?board={BOARD}&day=2026-12-30', headers=auth).get_data(as_text=True)
    assert f'const PRELOAD = {json.dumps(ROWS)}' in html and 'value="2026-12-30"' in html
    assert 'spellTowerApproveState_v1' in html
    html = client.get('/spelltower_admin/board?board=JUNK', headers=auth).get_data(as_text=True)
    assert 'Not a board' in html and 'const PRELOAD = null' in html
    assert client.post('/spelltower_admin/board', headers=auth, json={'board': ROWS}).get_json()['plan']
    resp = client.post('/spelltower_admin/board', headers=auth, json={'action': 'log_board', 'board': ROWS, 'source': 'typed'})
    assert resp.status_code == 400 and boards.rows == {}


ADMIN_POSTS = ('/spelltower_admin/board', '/spelltower_admin/approve_typed_board', '/spelltower_admin/unapprove_board',
               '/spelltower_admin/remove_board', '/spelltower_admin/add_word', '/spelltower_admin/remove_word')


@pytest.mark.parametrize('path', ADMIN_POSTS)
@pytest.mark.parametrize('sent', [{'Sec-Fetch-Site': 'cross-site'}, {'Origin': 'https://evil.example'}])
def test_another_sites_post_is_refused_password_and_all(client, boards, monkeypatch, path, sent):
    resp = client.post(path, headers=dict(_admin_headers(monkeypatch), **sent),
                       data={'board': BOARD, 'played_on': DAY.isoformat(), 'site': 'puzzmo'})
    assert resp.status_code == 403 and boards.rows == {}


@pytest.mark.parametrize('path', ADMIN_POSTS + ('/spelltower_admin',))
def test_the_admin_pages_need_the_password(client, path):
    assert (client.get if path == '/spelltower_admin' else client.post)(path).status_code == 401


def test_a_database_error_is_said_on_the_admin_page(client, monkeypatch):
    auth = _admin_headers(monkeypatch)      # no table: conftest's cursor fails
    html = client.get('/spelltower_admin', headers=auth).get_data(as_text=True)
    assert 'spelltower_boards.sql' in html and 'spelltower_crowd.sql' in html
    form = {'board': BOARD, 'played_on': DAY.isoformat(), 'site': 'puzzmo'}
    for path in ('approve_typed_board', 'unapprove_board', 'remove_board'):
        resp = client.post('/spelltower_admin/' + path, headers=auth, data=form)
        assert 'Database+error' in resp.headers['Location'], path


# --- the SQL itself ---------------------------------------------------------------------

# A lock that's free, and a player with no boards yet.
FREE = {'GET_LOCK': (1,), 'RELEASE_LOCK': (1,), 'SELECT COUNT(*)': (0,)}


def test_the_writes_say_what_they_mean(monkeypatch):
    import routes.spelltower as rt
    db = _ScriptedDB(answers=dict(FREE))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, 'p' * 32, BOARD, 'typed')
    assert [s.split('(')[0] for s, _ in db.executed] == [
        'SELECT GET_LOCK', 'SELECT COUNT', 'INSERT INTO spelltower_boards ', 'SELECT RELEASE_LOCK']
    lock = 'spelltower:' + 'v' * 32 + ':2026-12-31'
    assert db.executed[0][1] == (lock, rt.LOCK_SECONDS) and len(lock) <= 64
    [(sql, params)] = db.statements('INSERT INTO spelltower_boards')
    assert 'AS new ON DUPLICATE KEY UPDATE source = new.source' in sql
    assert params[:5] == (DAY, 'v' * 32, 'p' * 32, BOARD, 'typed') and sql.count('%s') == len(params)
    assert len(BOARD) == rt.BOARD_LEN == 129
    rt.store_approval(DAY, BOARD, 'yahoo')
    # Only that game's other approval that day goes.
    [(sql, params)] = db.statements('DELETE FROM spelltower_boards')
    assert 'source = %s' in sql and 'site = %s AND board <> %s' in sql and params == ('admin', DAY, 'yahoo', BOARD)
    sql, params = db.statements('INSERT INTO spelltower_boards')[-1]
    assert params[:5] == (DAY, 'admin:yahoo', BOARD, 'admin', 'yahoo') and sql.count('%s') == len(params)
    assert [s.split(' ')[0] for s, _ in db.executed[-5:]] == ['SELECT', 'START', 'DELETE', 'INSERT', 'SELECT']
    failing = _ScriptedDB(answers=dict(FREE), fail='INSERT INTO spelltower_boards')
    monkeypatch.setattr(rt, 'db_cursor', failing)
    with pytest.raises(RuntimeError):
        rt.store_approval(DAY, BOARD, 'yahoo')
    assert failing.commits == 0
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_route(DAY, BOARD, [PATH])
    assert db.executed[-1][1] == (json.dumps([PATH], separators=(',', ':')), BOARD, 'admin', DAY)
    assert rt.remove_approval(BOARD, DAY, 'yahoo') == 1
    assert 'source = %s' in db.executed[-1][0] and db.executed[-1][1] == (BOARD, 'admin', DAY, 'yahoo')
    assert rt.remove_board(BOARD, DAY) == 1
    assert db.executed[-1][1] == (BOARD, DAY)
    rt.rows_logged_between(DAY, DAY)
    assert db.executed[-1][1] == (DAY, DAY)


def test_a_player_over_the_daily_limit_logs_nothing(monkeypatch):
    import routes.spelltower as rt
    db = _ScriptedDB(answers=dict(FREE, **{'SELECT COUNT(*)': (rt.BOARDS_PER_PLAYER_PER_DAY,)}))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, None, BOARD, 'typed')
    assert not db.statements('INSERT INTO spelltower_boards')
    assert db.executed[-1][0].startswith('SELECT RELEASE_LOCK')


def test_a_failed_log_or_read_alerts_and_the_page_carries_on(client, capsys, monkeypatch):
    from monitoring import alerts
    alerts.reset_throttle()
    _log(client, 1)              # conftest's cursor fails
    assert _todays(client) == []
    out = ''.join(capsys.readouterr())
    assert 'spelltower_board_log_failed' in out and 'spelltower_board_read_failed' in out


@pytest.mark.parametrize('field', ['board', 'played', 'exclude', 'word', 'path', 'source', 'day', 'mode'])
def test_hostile_values_never_reach_the_sql_or_crash(client, monkeypatch, field):
    import routes.spelltower as rt
    db = _ScriptedDB(answers=dict(FREE))
    monkeypatch.setattr(rt, 'db_cursor', db)
    monkeypatch.setattr(rt, 'SOLVE_SECONDS', 0)
    hostile = ["'; DROP TABLE x; --", {'a': 1}, [[['x']]], 10 ** 30, None, '<script>', ['a'] * 1000]
    for value in hostile:
        for action in ('log_board', 'reject', 'suggest_missing', None):
            body = {'board': ROWS, 'source': 'typed', 'word': 'test', 'path': PATH, field: value}
            if action:
                body['action'] = action
            resp = client.post('/spelltower', json=body)
            assert resp.status_code in (200, 400), (field, value, action, resp.status_code)
    for sql, _params in db.executed:
        assert 'DROP' not in sql and '<script>' not in sql


def test_a_body_that_is_not_a_json_object_is_a_400(client):
    for raw in ('[]', '"x"', '1', 'null'):
        resp = client.post('/spelltower', data=raw, content_type='application/json')
        assert resp.status_code == 400


def test_the_board_entry_page_has_the_paste_box_and_players_dont(client, boards, monkeypatch):
    assert_paste_box(client, _admin_headers(monkeypatch), '/spelltower_admin/board', '/spelltower', 'spt')
