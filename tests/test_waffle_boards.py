"""Waffle's today's boards, players' "not it" marks, James's answers and
/waffle_admin (routes/waffle.py).

Nothing here reaches a real database: secret_pass points at the production
JawsDB. Most tests swap the module's table functions for an in-memory
stand-in (MemoryBoards); the SQL itself is checked against test_blossom's
scripted fake. Each simulated player is a different X-Forwarded-For, which
is what helpers.client_ip reads. The boards are test_waffle.py's made-up
ones, never a real puzzle's.
"""

import json
import re
from datetime import date, datetime, timedelta, timezone

import pytest

from functions import waffle as wf
from support import _admin_headers, _ScriptedDB, _player, assert_paste_box
from test_waffle import (AMBIG, AMBIG_COLORS, AMBIG_GRIDS, BOARD, COLORS, GRID, OTHER, OTHER_COLORS,
                         OTHER_GRID)

DAY = date(2026, 12, 20)
NOON = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
# 5 PM Pacific on DAY: the next puzzle is out by default.
US_EVENING = datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc)
KEY = wf.board_key(BOARD, COLORS)
OTHER_KEY = wf.board_key(OTHER, OTHER_COLORS)
AMBIG_KEY = wf.board_key(AMBIG, AMBIG_COLORS)


def _toward(board, grid, swaps):
    """The board after the first `swaps` of its plan, with its colors."""
    for i, j in wf.swap_plan(board, grid)[:swaps]:
        board = wf.apply_swap(board, i, j)
    return board, wf.color_board(board, grid)


class MemoryBoards:
    """Stands in for waffle_boards: the writers write here and the readers
    read back, rows in routes.waffle._COLUMNS order (board, source,
    voter_hash, played_on, other_on, updated_at, prefix_hash, marks, answer,
    solver_top, solver_version)."""

    def __init__(self):
        self.rows = {}
        self.clock = datetime(2026, 12, 20, 6, 0)
        self.now = NOON
        self.reads = 0

    def tick(self):
        self.clock += timedelta(minutes=1)
        return self.clock

    def _room(self, voter, day, key):
        import routes.waffle as rt
        others = {k for (k, v, d) in self.rows if v == voter and d == day and k != key}
        return len(others) < rt.BOARDS_PER_PLAYER_PER_DAY

    def store(self, day, other, voter, prefix, key, source):
        if not self._room(voter, day, key):
            return
        row = self.rows.get((key, voter, day))
        if row:
            row[4], row[1], row[6], row[5] = other, source, prefix, self.tick()
        else:
            self.rows[(key, voter, day)] = [key, source, voter, day, other, self.tick(), prefix,
                                            None, None, None, None]

    def store_marks(self, day, other, voter, prefix, key, marks):
        if not self._room(voter, day, key):
            return
        row = self.rows.get((key, voter, day))
        if row:
            row[7], row[6], row[5] = marks, prefix, self.tick()
        else:
            self.rows[(key, voter, day)] = [key, 'loaded', voter, day, other, self.tick(), prefix,
                                            marks, None, None, None]

    def approve(self, day, key, answer, top, version):
        replaced = [k for k in self.rows if k[1] == 'admin' and k[2] == day and k[0] != key]
        for k in replaced:
            del self.rows[k]
        row = self.rows.get((key, 'admin', day))
        if row:
            row[8], row[5] = answer, self.tick()
            row[9], row[10] = row[9] or top, row[10] or version
        else:
            self.rows[(key, 'admin', day)] = [key, 'admin', 'admin', day, None, self.tick(), None,
                                              None, answer, top, version]
        return len(replaced)

    def unapprove(self, key):
        gone = [k for k, row in self.rows.items() if row[0] == key and row[2] == 'admin']
        for k in gone:
            del self.rows[k]
        return len(gone)

    def remove(self, key, day):
        gone = [k for k, row in self.rows.items() if row[0] == key and day in (row[3], row[4])]
        for k in gone:
            del self.rows[k]
        return len(gone)

    def with_board(self, key):
        self.reads += 1
        return [tuple(row) for row in self.rows.values() if row[0] == key]

    def logged_between(self, first, last):
        self.reads += 1
        return [tuple(row) for row in self.rows.values() if first <= row[3] <= last]

    def approved(self, limit):
        rows = [tuple(row) for row in self.rows.values() if row[1] == 'admin']
        return sorted(rows, key=lambda row: row[5], reverse=True)[:limit]

    def mine(self):
        return [row for row in self.rows.values() if row[1] != 'admin']

    def admin_row(self, key=KEY, day=DAY):
        return self.rows[(key, 'admin', day)]


@pytest.fixture
def boards(monkeypatch):
    """The in-memory table, today's boards live, the clock at NOON UTC."""
    import routes.waffle as rt
    memory = MemoryBoards()
    monkeypatch.setattr(rt, 'store_board', memory.store)
    monkeypatch.setattr(rt, 'store_marks', memory.store_marks)
    monkeypatch.setattr(rt, 'store_approval', memory.approve)
    monkeypatch.setattr(rt, 'remove_approval', memory.unapprove)
    monkeypatch.setattr(rt, 'remove_board', memory.remove)
    monkeypatch.setattr(rt, 'rows_with_board', memory.with_board)
    monkeypatch.setattr(rt, 'rows_logged_between', memory.logged_between)
    monkeypatch.setattr(rt, 'approved_rows', memory.approved)
    monkeypatch.setattr(rt, 'WAFFLE_BOARDS_LIVE', True)
    monkeypatch.setattr(rt, '_utc_now', lambda: memory.now)
    # Every read is fresh: the memo has a test of its own.
    monkeypatch.setattr(rt._boards, 'fresh', 0)
    monkeypatch.setattr(rt._answers, 'fresh', 0)
    return memory


def _iso(day):
    return day.isoformat() if isinstance(day, date) else day


def _log(client, player, letters=BOARD, colors=COLORS, source='typed', day=DAY):
    body = {'action': 'log_board', 'letters': letters, 'colors': colors, 'source': source, 'played_on': _iso(day)}
    resp = client.post('/waffle', headers=_player(player), json=body)
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _mark(client, player, marks, letters=AMBIG, colors=AMBIG_COLORS, day=DAY):
    body = {'action': 'marks', 'letters': letters, 'colors': colors, 'marks': marks, 'played_on': _iso(day)}
    resp = client.post('/waffle', headers=_player(player), json=body)
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _todays(client, day=DAY, player=99):
    return client.post('/waffle', headers=_player(player),
                       json={'action': 'todays_boards', 'played_on': _iso(day)}).get_json()['boards']


def _served(key=KEY, day=DAY, approved=False):
    letters, colors = wf.split_key(key)
    return {'board': key, 'letters': letters, 'colors': colors, 'day': day.isoformat(),
            'number': wf.puzzle_number(day), 'label': f'Waffle #{wf.puzzle_number(day)}, {day:%A}, {day:%B} {day.day}',
            'approved': approved}


def _solve(client, letters=AMBIG, colors=AMBIG_COLORS, start=False, url='/waffle', headers=None):
    resp = client.post(url, json={'letters': letters, 'colors': colors, 'start': start}, headers=headers)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()


def _firsts(result):
    return [(g['letters'], g['checked']) for g in result['grids']]


def _approve(client, auth, letters=BOARD, colors=COLORS, grid=GRID, day=DAY):
    data = {'letters': letters, 'colors': colors, 'grid': grid or '', 'played_on': _iso(day), 'tab': 'boards'}
    return client.post('/waffle_admin/approve_typed_board', headers=auth, data=data)


# --- a day of players ---------------------------------------------------------------

def test_two_players_with_the_same_board_serve_it(client, boards):
    _log(client, 1)
    assert _todays(client) == []
    _log(client, 2)
    assert _todays(client) == [_served()]
    assert _served()['label'] == 'Waffle #1794, Sunday, December 20'


def test_players_on_one_network_count_once(client, boards):
    _log(client, '2001:db8:1:1::5')
    _log(client, '2001:db8:1:2::9')       # the same /48
    assert _todays(client) == []
    _log(client, 7)
    assert _todays(client) == [_served()]


def test_a_loaded_board_is_never_logged(client, boards):
    for source in ('loaded', 'admin', None):
        body = {'action': 'log_board', 'letters': BOARD, 'colors': COLORS, 'source': source, 'played_on': '2026-12-20'}
        assert client.post('/waffle', headers=_player(1), json=body).status_code == 400
    assert boards.mine() == []


def test_only_a_starting_board_is_logged(client, boards):
    # Partway through a game (fewer than 10 swaps left), or colors nothing
    # fits: solved, never logged.
    partway, colors = _toward(BOARD, GRID, 2)
    _log(client, 1, letters=partway, colors=colors)
    _log(client, 1, colors='g' * 21)
    assert boards.mine() == []
    _log(client, 1)
    assert len(boards.mine()) == 1


def test_an_edited_board_back_to_the_offered_one_does_not_vote(client, boards):
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, source='edited')
    assert len(boards.mine()) == 2
    _log(client, 3, letters=OTHER, colors=OTHER_COLORS, source='edited')
    assert len(boards.mine()) == 3


def test_a_relog_replaces_the_players_row(client, boards):
    _log(client, 1)
    _log(client, 1, source='edited')
    [row] = boards.mine()
    assert row[1] == 'edited'


def test_a_row_keeps_every_day_its_player_could_be_on(client, boards):
    _log(client, 1)
    assert boards.mine()[0][3:5] == [DAY, None]
    boards.now = US_EVENING
    _log(client, 2, day=DAY)
    row = next(r for r in boards.mine() if r[3] != DAY)
    assert row[3:5] == [DAY + timedelta(days=1), DAY]
    # A clock no place on Earth shows counts for the UTC date alone.
    _log(client, 3, day='2026-12-25')
    assert client.post('/waffle', headers=_player(4), json={
        'action': 'log_board', 'letters': BOARD, 'colors': COLORS, 'source': 'typed',
        'played_on': '2026-12-25'}).status_code == 200
    assert [r[4] for r in boards.mine() if r[2] != row[2] and r[3] != DAY] == [None, None]


def test_yesterdays_board_cannot_take_today_in_the_us_evening(client, boards):
    # All day on DAY, players log its board, which can only be DAY's.
    _log(client, 1)
    _log(client, 2)
    # At 5 PM Pacific the next Waffle is out for most US players (midnight
    # GMT), while one on their own midnight still logs DAY's board.
    boards.now = US_EVENING
    _log(client, 3, letters=OTHER, colors=OTHER_COLORS, day=DAY)
    _log(client, 4, letters=OTHER, colors=OTHER_COLORS, day=DAY)
    _log(client, 5, day=DAY)
    tomorrow = DAY + timedelta(days=1)
    # A US player could be on either: both are offered, the UTC day's first.
    assert _todays(client, day=DAY) == [_served(OTHER_KEY, tomorrow), _served(KEY, DAY)]
    # In the UK it's tomorrow already, and that's the one board.
    assert _todays(client, day=tomorrow) == [_served(OTHER_KEY, tomorrow)]


def test_one_player_alone_cannot_date_a_board(client, boards):
    _log(client, 1)
    boards.now = US_EVENING
    _log(client, 1, day=DAY)
    assert _todays(client, day=DAY) == []


def test_an_approval_takes_its_day(client, boards, monkeypatch):
    _log(client, 1)
    _log(client, 2)
    assert _approve(client, _admin_headers(monkeypatch), OTHER, OTHER_COLORS, OTHER_GRID).status_code == 302
    assert _todays(client) == [_served(OTHER_KEY, approved=True)]


def test_the_dark_launch_logs_but_offers_nothing(client, boards, monkeypatch):
    import routes.waffle as rt
    monkeypatch.setattr(rt, 'WAFFLE_BOARDS_LIVE', False)
    _log(client, 1)
    _log(client, 2)
    assert len(boards.mine()) == 2 and _todays(client) == []
    html = client.get('/waffle').get_data(as_text=True)
    # The offer is gone; what the main script shares with it is not.
    assert 'id="waf-shared"' not in html and 'const WAF_SQUARES' in html and 'function wafLocalDay' in html
    auth = _admin_headers(monkeypatch)
    resp = client.post('/waffle_admin/board', headers=auth, json={'action': 'todays_boards', 'played_on': '2026-12-20'})
    assert resp.get_json()['boards'] == [_served()]


def test_todays_boards_are_read_once_a_minute(client, boards, monkeypatch):
    import routes.waffle as rt
    monkeypatch.setattr(rt._boards, 'fresh', 60)
    _log(client, 1)
    _log(client, 2)
    _todays(client)
    reads = boards.reads
    for n in range(5):
        _todays(client, player=50 + n)
    assert boards.reads == reads


# --- "Didn't match the game?" and James's answers ------------------------------------------

def test_three_networks_send_a_grid_to_the_back(client, boards):
    assert [g for g, _c in _firsts(_solve(client))][:3] == AMBIG_GRIDS
    _mark(client, 1, [AMBIG_GRIDS[0]])
    _mark(client, 2, [AMBIG_GRIDS[0]])
    assert _firsts(_solve(client))[0][0] == AMBIG_GRIDS[0]
    _mark(client, 3, [AMBIG_GRIDS[0], AMBIG_GRIDS[1]])
    grids = [g for g, _c in _firsts(_solve(client))]
    assert grids[0] == AMBIG_GRIDS[1] and grids[-1] == AMBIG_GRIDS[0]


def test_marks_on_a_loaded_board_never_count_toward_serving_it(client, boards):
    for n in (1, 2, 3):
        _mark(client, n, [AMBIG_GRIDS[0]])
    assert _todays(client) == []
    assert {row[1] for row in boards.mine()} == {'loaded'}


def test_a_players_latest_marks_are_the_ones_that_count(client, boards):
    for n in (1, 2, 3):
        _mark(client, n, [AMBIG_GRIDS[0]])
    _mark(client, 3, [])
    assert _firsts(_solve(client))[0][0] == AMBIG_GRIDS[0]


def test_an_approved_answer_is_checked_and_wins(client, boards, monkeypatch):
    for n in (1, 2, 3):
        _mark(client, n, [AMBIG_GRIDS[2]])
    _approve(client, _admin_headers(monkeypatch), AMBIG, AMBIG_COLORS, AMBIG_GRIDS[2])
    assert _firsts(_solve(client))[0] == (AMBIG_GRIDS[2], True)
    assert [c for _g, c in _firsts(_solve(client))[1:]] == [False] * (len(_solve(client)['grids']) - 1)


def test_a_board_partway_through_gets_the_offered_boards_answer(client, boards, monkeypatch):
    _log(client, 1, AMBIG, AMBIG_COLORS)
    _log(client, 2, AMBIG, AMBIG_COLORS)
    # The offered board's top grid, carried to a player three swaps in.
    partway, colors = _toward(AMBIG, AMBIG_GRIDS[0], 3)
    assert _firsts(_solve(client, partway, colors))[0] == (AMBIG_GRIDS[0], False)
    # James's answer, checked, when it fits the player's colors.
    _approve(client, _admin_headers(monkeypatch), AMBIG, AMBIG_COLORS, AMBIG_GRIDS[1])
    partway, colors = _toward(AMBIG, AMBIG_GRIDS[1], 3)
    assert _firsts(_solve(client, partway, colors))[0] == (AMBIG_GRIDS[1], True)
    # Colors it doesn't fit get the solver's own order.
    partway, colors = _toward(AMBIG, AMBIG_GRIDS[2], 3)
    assert not wf.colors_ok(partway, colors, AMBIG_GRIDS[1])
    assert _firsts(_solve(client, partway, colors))[0] == (AMBIG_GRIDS[2], False)


def test_a_carried_grid_this_boards_players_turned_down_is_not_put_first(client, boards, monkeypatch):
    _log(client, 1, AMBIG, AMBIG_COLORS)
    _log(client, 2, AMBIG, AMBIG_COLORS)
    partway, colors = _toward(AMBIG, AMBIG_GRIDS[0], 2)
    assert _firsts(_solve(client, partway, colors))[0] == (AMBIG_GRIDS[0], False)
    for n in (3, 4, 5):
        _mark(client, n, [AMBIG_GRIDS[0]], partway, colors)
    grids = [g for g, _c in _firsts(_solve(client, partway, colors))]
    assert grids[0] != AMBIG_GRIDS[0] and grids[-1] == AMBIG_GRIDS[0]
    # James's answer still goes first.
    _approve(client, _admin_headers(monkeypatch), AMBIG, AMBIG_COLORS, AMBIG_GRIDS[0])
    assert _firsts(_solve(client, partway, colors))[0] == (AMBIG_GRIDS[0], True)


def test_the_solver_version_changes_with_any_word_or_its_popularity(monkeypatch):
    import routes.waffle as rt
    versions = []
    for zipf in (3.0, 3.5):
        lex = wf.Lexicon([('SMILE', wf.MAIN, 4.0), ('AWARD', wf.MAIN, zipf), ('FIELD', wf.EXTRA, 2.0)])
        monkeypatch.setattr(rt, '_versions', {})
        monkeypatch.setattr(rt, 'get_lexicon', lambda lex=lex: lex)
        versions.append(rt.solver_version())
    assert versions[0] != versions[1] and all(len(v) == 8 for v in versions)


def test_without_the_kill_switch_nothing_settled_is_served(client, boards, monkeypatch):
    import routes.waffle as rt
    _approve(client, _admin_headers(monkeypatch), AMBIG, AMBIG_COLORS, AMBIG_GRIDS[2])
    monkeypatch.setattr(rt, 'WAFFLE_BOARDS_LIVE', False)
    assert _firsts(_solve(client))[0] == (AMBIG_GRIDS[0], False)
    auth = _admin_headers(monkeypatch)
    assert _firsts(_solve(client, url='/waffle_admin/board', headers=auth))[0] == (AMBIG_GRIDS[2], True)


@pytest.mark.parametrize('change, error', [
    ({'grid': OTHER_GRID}, "doesn"), ({'letters': BOARD[:20]}, 'Not+a+board'), ({'colors': 'q' * 21}, 'Not+a+board'),
    ({'played_on': ''}, 'Pick+a+date'),
])
def test_a_bad_approval_changes_nothing(client, boards, monkeypatch, change, error):
    data = dict({'letters': BOARD, 'colors': COLORS, 'grid': GRID, 'played_on': '2026-12-20', 'tab': 'boards'}, **change)
    resp = client.post('/waffle_admin/approve_typed_board', headers=_admin_headers(monkeypatch), data=data)
    assert error in resp.headers['Location'] and boards.rows == {}


def test_one_approval_a_date(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    resp = _approve(client, auth, OTHER, OTHER_COLORS, OTHER_GRID)
    assert 'in+place+of' in resp.headers['Location']
    assert [k[0] for k in boards.rows] == [OTHER_KEY]


def test_an_approval_without_an_answer_serves_the_board_alone(client, boards, monkeypatch):
    _approve(client, _admin_headers(monkeypatch), grid=None)
    assert boards.admin_row()[8] is None and _todays(client) == [_served(approved=True)]
    assert _firsts(_solve(client, BOARD, COLORS))[0] == (GRID, False)


def test_an_approval_keeps_the_solvers_first_pass_only_from_the_first_answer(client, boards, monkeypatch):
    import routes.waffle as rt
    auth = _admin_headers(monkeypatch)
    _approve(client, auth, AMBIG, AMBIG_COLORS, AMBIG_GRIDS[1], day=DAY - timedelta(days=1))
    row = boards.admin_row(AMBIG_KEY, DAY - timedelta(days=1))
    assert row[9] == AMBIG_GRIDS[0] and row[10] == rt.solver_version()
    _approve(client, auth, AMBIG, AMBIG_COLORS, AMBIG_GRIDS[1])
    assert boards.admin_row(AMBIG_KEY)[9] is None


def test_a_first_pass_that_fails_never_stops_the_approval(client, boards, monkeypatch):
    import routes.waffle as rt

    def broken(*args):
        raise RuntimeError('solver down')
    monkeypatch.setattr(rt, '_first_pass', broken)
    resp = _approve(client, _admin_headers(monkeypatch))
    assert 'success' in resp.headers['Location'] and boards.admin_row()[8] == GRID


def test_undo_and_remove(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _log(client, 1)
    _log(client, 2)
    _approve(client, auth, OTHER, OTHER_COLORS, OTHER_GRID)
    resp = client.post('/waffle_admin/unapprove_board', headers=auth, data={'board': OTHER_KEY, 'tab': 'boards'})
    assert 'success' in resp.headers['Location'] and _todays(client) == [_served()]
    resp = client.post('/waffle_admin/unapprove_board', headers=auth, data={'board': OTHER_KEY})
    assert 'was+not+approved' in resp.headers['Location']
    # Remove takes the rows that count for the date, by either of their days.
    boards.now = US_EVENING
    _log(client, 3, day=DAY)
    resp = client.post('/waffle_admin/remove_board', headers=auth, data={'board': KEY, 'played_on': '2026-12-20'})
    assert 'Removed+3+entries' in resp.headers['Location'] and boards.mine() == []
    for data in ({'board': 'nope', 'played_on': '2026-12-20'}, {'board': KEY, 'played_on': 'today'}):
        assert 'Not+a+board' in client.post('/waffle_admin/remove_board', headers=auth, data=data).headers['Location']


# --- the SQL itself ---------------------------------------------------------------------

# A lock that's free, and a player with no boards yet.
FREE = {'GET_LOCK': (1,), 'RELEASE_LOCK': (1,), 'SELECT COUNT(*)': (0,)}


def test_the_writes_say_what_they_mean(monkeypatch):
    import routes.waffle as rt
    db = _ScriptedDB(answers=dict(FREE))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, DAY - timedelta(days=1), 'v' * 32, 'p' * 32, KEY, 'typed')
    # Counted and inserted under one lock on this voter's rows for the date.
    assert [s.split('(')[0] for s, _ in db.executed] == [
        'SELECT GET_LOCK', 'SELECT COUNT', 'INSERT INTO waffle_boards ', 'SELECT RELEASE_LOCK']
    lock = 'waffle:' + 'v' * 32 + ':2026-12-20'
    assert db.executed[0][1] == (lock, rt.LOCK_SECONDS) and db.executed[-1][1] == (lock,) and len(lock) <= 64
    assert db.executed[1][1] == ('v' * 32, DAY, KEY)
    [(sql, params)] = db.statements('INSERT INTO waffle_boards')
    assert 'AS new ON DUPLICATE KEY UPDATE other_on = new.other_on, source = new.source' in sql
    assert params[:2] == (DAY, DAY - timedelta(days=1)) and params[4] == KEY and sql.count('%s') == len(params)
    rt.store_marks(DAY, None, 'v' * 32, 'p' * 32, KEY, '[]')
    sql, params = db.statements('INSERT INTO waffle_boards')[-1]
    assert 'ON DUPLICATE KEY UPDATE marks = new.marks' in sql and 'source = new' not in sql
    assert params[5] == 'loaded' and sql.count('%s') == len(params)
    rt.store_approval(DAY, KEY, GRID, GRID, 'abcd1234')
    sql, params = db.statements('INSERT INTO waffle_boards')[-1]
    assert params[1] == 'admin' and params[3] == 'admin' and sql.count('%s') == len(params)
    assert 'COALESCE(waffle_boards.solver_top, new.solver_top)' in sql
    assert [s.split(' ')[0] for s, _ in db.executed[-5:]] == ['SELECT', 'START', 'DELETE', 'INSERT', 'SELECT']
    # The same lock whichever board is approved, so two can't both go in.
    assert db.executed[-5][1] == ('waffle:admin:2026-12-20', rt.LOCK_SECONDS)
    assert db.executed[-3][1] == ('admin', DAY, KEY)
    failing = _ScriptedDB(answers=dict(FREE), fail='INSERT INTO waffle_boards')
    monkeypatch.setattr(rt, 'db_cursor', failing)
    with pytest.raises(RuntimeError):
        rt.store_approval(DAY, KEY, None, None, None)
    assert [s.split('(')[0] for s, _ in failing.executed[-2:]] == ['ROLLBACK', 'SELECT RELEASE_LOCK']
    assert failing.commits == 0
    monkeypatch.setattr(rt, 'db_cursor', db)
    assert rt.remove_approval(KEY) == 1
    assert db.statements('DELETE FROM waffle_boards WHERE board = %s AND voter_hash = %s')
    assert rt.remove_board(KEY, DAY) == 1
    [(sql, params)] = db.statements('AND (played_on = %s OR other_on = %s)')
    assert params == (KEY, DAY, DAY)
    rt.rows_logged_between(DAY, DAY)
    assert db.statements('FROM waffle_boards WHERE played_on BETWEEN %s AND %s')
    rt.approved_rows(5)
    [(sql, params)] = db.statements('WHERE source = %s ORDER BY')
    assert params == ('admin', 5) and 'ORDER BY updated_at DESC LIMIT %s' in sql


@pytest.mark.parametrize('answer', [(0,), (None,), None])
def test_a_write_that_cannot_get_its_lock_writes_nothing(client, capsys, monkeypatch, answer):
    import routes.waffle as rt
    from monitoring import alerts
    alerts.reset_throttle()
    db = _ScriptedDB(answers=dict(FREE, GET_LOCK=answer))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, None, 'v' * 32, None, KEY, 'typed')
    assert 'waffle_board_log_failed' in ''.join(capsys.readouterr())
    resp = _approve(client, _admin_headers(monkeypatch))
    assert 'Database+error' in resp.headers['Location']
    assert {s.split('(')[0] for s, _ in db.executed if 'GET_LOCK' in s or 'INSERT' in s} == {'SELECT GET_LOCK'}
    assert db.commits == 0


def test_a_player_over_the_daily_limit_logs_nothing(monkeypatch):
    import routes.waffle as rt
    db = _ScriptedDB(answers=dict(FREE, **{'SELECT COUNT(*)': (rt.BOARDS_PER_PLAYER_PER_DAY,)}))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, None, 'v' * 32, None, KEY, 'typed')
    rt.store_marks(DAY, None, 'v' * 32, None, KEY, '[]')
    assert not db.statements('INSERT INTO waffle_boards')
    # Let go of all the same.
    assert db.executed[-1][0].startswith('SELECT RELEASE_LOCK')


def test_a_failed_log_or_read_alerts_and_the_solver_carries_on(client, capsys, monkeypatch):
    from monitoring import alerts
    alerts.reset_throttle()
    _log(client, 1)
    _mark(client, 1, [AMBIG_GRIDS[0]])
    assert _todays(client) == []
    assert _firsts(_solve(client))[0][0] == AMBIG_GRIDS[0]
    out = capsys.readouterr().out
    assert 'check=waffle_board_log_failed' in out and 'check=waffle_board_read_failed' in out


# --- the admin pages ------------------------------------------------------------------

def _preload(html):
    return json.loads(html.split('const PRELOAD = ', 1)[1].split(';\n', 1)[0])


def test_the_admin_page_shows_each_date_and_why(client, boards, monkeypatch):
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, letters=OTHER, colors=OTHER_COLORS)
    _mark(client, 4, [AMBIG_GRIDS[0]])
    html = client.get('/waffle_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'Waffle #1794, Sunday, December 20' in html and '2026-12-21' not in html.split('<h3>')[0]
    assert 'Served' in html and 'needs 1 more player' in html and 'only marks so far' in html
    assert f'/waffle_admin/board?board={KEY}&amp;day=2026-12-20' in html
    # The solver's prediction, and the players' marks.
    assert '<li>SMILE AWARD FIELD</li><li>STAFF IMAGE ENDED</li>' in html
    assert ' '.join(wf.words_of(AMBIG_GRIDS[0])) + ': <span class="wrong">1</span>' in html


def test_a_players_earlier_tries_fold_away(client, boards, monkeypatch):
    _log(client, 1, letters=OTHER, colors=OTHER_COLORS)
    _log(client, 1)
    _log(client, 2, AMBIG, AMBIG_COLORS)
    html = client.get('/waffle_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    fold = html.index('<details class="earlier-tries">')
    assert '1 earlier try:' in html and html.count('<details class="earlier-tries">') == 1
    assert html.index(f'board={KEY}&') < fold and html.index(f'board={AMBIG_KEY}&') < fold
    assert html.index(f'board={OTHER_KEY}&') > fold


def test_the_accuracy_tab_scores_the_first_pass_and_the_coloring_rules(client, boards, monkeypatch):
    import routes.waffle as rt
    auth = _admin_headers(monkeypatch)
    _approve(client, auth, AMBIG, AMBIG_COLORS, AMBIG_GRIDS[1])
    html = client.get('/waffle_admin?tab=accuracy', headers=auth).get_data(as_text=True)
    assert 'First grid right:</strong> 0 / 1' in html and f'solver {rt.solver_version()}' in html
    assert 'Colors fit each word on its own:</strong> 1 / 1' in html
    _approve(client, auth, day=DAY - timedelta(days=1))
    html = client.get('/waffle_admin?tab=accuracy', headers=auth).get_data(as_text=True)
    assert 'First grid right:</strong> 1 / 2' in html


def test_the_board_entry_page_opens_a_board_and_never_logs_or_marks(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _log(client, 1)
    html = client.get(f'/waffle_admin/board?board={KEY}&day=2026-12-20', headers=auth).get_data(as_text=True)
    preload = _preload(html)
    assert (preload['letters'], preload['colors'], preload['grid']) == (BOARD, COLORS, None)
    assert 'the board from' in preload['note'] and 'value="2026-12-20"' in html and 'Approve' in html
    assert 'Frequently Asked Questions' not in html and 'More daily puzzle solvers' not in html
    for body in ({'action': 'log_board', 'letters': BOARD, 'colors': COLORS, 'source': 'typed', 'played_on': '2026-12-20'},
                 {'action': 'marks', 'letters': BOARD, 'colors': COLORS, 'marks': [], 'played_on': '2026-12-20'}):
        assert client.post('/waffle_admin/board', headers=auth, json=body).status_code == 400
    assert len(boards.mine()) == 1
    assert _solve(client, BOARD, COLORS, url='/waffle_admin/board', headers=auth)['grids']
    # Once answered, it opens with James's own answer.
    _approve(client, auth)
    preload = _preload(client.get(f'/waffle_admin/board?board={KEY}', headers=auth).get_data(as_text=True))
    assert preload['grid'] == GRID and 'your answer' in preload['note']
    assert 'Not a board' in client.get('/waffle_admin/board?board=nope', headers=auth).get_data(as_text=True)
    missing = client.get(f'/waffle_admin/board?board={OTHER_KEY}', headers=auth).get_data(as_text=True)
    assert 'No board like that has been logged' in missing


def test_james_can_answer_a_board_with_a_word_the_solver_doesnt_know(client, boards, monkeypatch):
    import routes.waffle as rt
    known = rt.get_lexicon()
    monkeypatch.setitem(rt._static, 'lex', wf.Lexicon(
        [(w, known.tier(w), known.zipf(w)) for w in known.words if w != 'IMAGE']))
    rt._forget_solves()
    auth, url = _admin_headers(monkeypatch), '/waffle_admin/board'
    board = {'letters': BOARD, 'colors': COLORS, 'start': True}
    try:
        assert _solve(client, BOARD, COLORS)['status'] == 'none'
        # Typed on the board entry page, it comes back first, with its swaps.
        typed = client.post(url, headers=auth, json=dict(board, answer=GRID)).get_json()
        assert typed['status'] == 'ok' and typed['answer_fits'] is True and typed['start'] is True
        assert _firsts(typed) == [(GRID, False)] and len(typed['grids'][0]['swaps']) == wf.START_SWAPS
        # One that can't be this board's is turned down, and nothing is listed.
        wrong = client.post(url, headers=auth, json=dict(board, answer=OTHER_GRID)).get_json()
        assert (wrong['status'], wrong['grids'], wrong['answer_fits']) == ('none', [], False)
        assert client.post(url, headers=auth, json=dict(board, answer='SMILE')).status_code == 400
        # A player's page takes no answer.
        assert client.post('/waffle', json=dict(board, answer=GRID)).get_json() == {
            'status': 'none', 'grids': [], 'start': False}
        # Approved, players get it as Checked.
        assert 'success' in _approve(client, auth).headers['Location']
        assert _firsts(_solve(client, BOARD, COLORS)) == [(GRID, True)]
    finally:
        rt._forget_solves()


def test_the_board_entry_page_has_the_paste_box_and_players_dont(client, boards, monkeypatch):
    assert_paste_box(client, _admin_headers(monkeypatch), '/waffle_admin/board', '/waffle', 'waf',
                     admin_also=('name="grid"', 'action="/waffle_admin/approve_typed_board"', 'id="waf-answer"',
                                 'body.answer = typed.grid'),
                     players_never=('approve_typed_board', 'waf-answer', 'typedAnswer', 'answerBox'))


# --- today's board in the page as it arrives ------------------------------------------

def _first_paint(html):
    return json.loads(re.search(r'const boards = wafOffers\((.*?)\);\n', html).group(1))


def test_the_page_arrives_with_the_boards_its_last_lookups_found(client, boards, monkeypatch):
    # An offer drawn after the page paints pushes the board down (a layout
    # shift), so the page carries the nearby dates' boards as the memo last
    # had them, and loading it never reads the table.
    import routes.waffle as rt
    _log(client, 1)
    _log(client, 2)
    assert _first_paint(client.get('/waffle').get_data(as_text=True)) is None
    assert _todays(client) == [_served()]
    reads = []

    def no_reads(*args):
        reads.append(args)
        raise AssertionError('the page read the boards table')
    monkeypatch.setattr(rt, 'rows_logged_between', no_reads)
    monkeypatch.setattr(rt._boards, 'fresh', 60)
    rt._boards.cache[DAY] = (__import__('time').monotonic() + 60, rt._boards.cache[DAY][1])
    assert _first_paint(client.get('/waffle').get_data(as_text=True)) == {'2026-12-20': _served()}
    rt._forget_boards()
    assert _first_paint(client.get('/waffle').get_data(as_text=True)) is None
    assert reads == []


def test_todays_board_and_its_number_are_in_the_html_but_never_its_answer(client, boards, monkeypatch):
    # Search engines read the HTML: the UTC day's board, with the puzzle's
    # number and date, is in it as the server sends it. The answer stays
    # behind a tap.
    html = client.get('/waffle').get_data(as_text=True)
    assert 'Waffle #1794, Sunday, December 20' in html and 'id="waf-shared" hidden' in html
    _approve(client, _admin_headers(monkeypatch))
    _todays(client)
    html = client.get('/waffle').get_data(as_text=True)
    offer = html[html.index('id="waf-shared"'):html.index('</div>', html.index('id="waf-shared-picks"'))]
    assert 'Load Waffle #1794, Sunday, December 20' in offer and 'hidden' not in offer.split('>', 1)[0]
    assert ''.join(re.findall(r'<span class="c-[gyx]">([A-Z])</span>', offer)) == BOARD
    assert ''.join(re.findall(r'<span class="c-([gyx])">', offer)) == COLORS
    for word in wf.words_of(GRID):
        assert word not in html
