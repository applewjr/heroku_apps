"""Connections' today's boards, players' marks, James's answers and
/connections_admin (routes/connections.py).

Nothing here reaches a real database: secret_pass points at the production
JawsDB. Most tests swap the module's table functions for an in-memory
stand-in (MemoryBoards); the SQL itself is checked against test_blossom's
scripted fake. Each simulated player is a different X-Forwarded-For, which
is what helpers.client_ip reads. The boards are made up from everyday words,
never a real puzzle's.
"""

import json
import os
import re
from datetime import date, datetime, timedelta

import pytest

from test_blossom import _admin_headers, _ScriptedDB

DAY = date(2026, 11, 20)
# Made-up boards, as a player might type them, each four groups of four.
GROUPS = [['APPLE', 'PEAR', 'PLUM', 'GRAPE'], ['DOG', 'CAT', 'HORSE', 'COW'],
          ['OAK', 'PINE', 'ELM', 'BIRCH'], ['PIANO', 'GUITAR', 'VIOLIN', 'DRUM']]
BOARD = [w for g in GROUPS for w in g]
OTHER = ['RED', 'BLUE', 'GREEN', 'PINK', 'IRON', 'GOLD', 'TIN', 'ZINC', 'MARS', 'VENUS', 'EARTH', 'SATURN',
         'ARM', 'LEG', 'KNEE', 'ELBOW']
THIRD = ['RAIN', 'SNOW', 'HAIL', 'SLEET', 'CAR', 'BUS', 'TRAIN', 'TRUCK', 'CIRCLE', 'SQUARE', 'OVAL', 'CUBE',
         'TEA', 'COFFEE', 'MILK', 'JUICE']
FOURTH = ['FORK', 'SPOON', 'KNIFE', 'LADLE', 'TENNIS', 'GOLF', 'RUGBY', 'POLO', 'RUBY', 'OPAL', 'PEARL', 'JADE',
          'SILK', 'WOOL', 'LINEN', 'DENIM']
ANSWER = {'groups': GROUPS, 'names': ['Fruit', 'Animals', '', 'Instruments']}
# Made-up colors for its groups, in their order.
COLORS = ['yellow', 'green', 'blue', 'purple']
FRUIT = frozenset(GROUPS[0])


class MemoryBoards:
    """Stands in for connections_boards: the writers write here and the
    readers read back, rows in routes.connections._COLUMNS order."""

    def __init__(self):
        self.rows = {}
        self.clock = datetime(2026, 11, 20, 6, 0)
        self.reads = 0

    def tick(self):
        self.clock += timedelta(minutes=1)
        return self.clock

    def _room(self, voter, day, key):
        import routes.connections as rt
        others = {k for (k, v, d) in self.rows if v == voter and d == day and k != key}
        return len(others) < rt.BOARDS_PER_PLAYER_PER_DAY

    def store(self, day, voter, prefix, key, words, source):
        if not self._room(voter, day, key):
            return
        row = self.rows.get((key, voter, day))
        if row:
            row[1], row[2], row[5], row[6] = words, source, self.tick(), prefix
        else:
            self.rows[(key, voter, day)] = [key, words, source, voter, day, self.tick(), prefix, None, None, None]

    def store_marks(self, day, voter, prefix, key, words, marks):
        if not self._room(voter, day, key):
            return
        row = self.rows.get((key, voter, day))
        if row:
            row[5], row[6], row[7] = self.tick(), prefix, marks
        else:
            self.rows[(key, voter, day)] = [key, words, 'loaded', voter, day, self.tick(), prefix, marks, None, None]

    def approve(self, day, key, words, answers, top, version):
        replaced = [k for k in self.rows if k[1] == 'admin' and k[2] == day and k[0] != key]
        for k in replaced:
            del self.rows[k]
        row = self.rows.get((key, 'admin', day))
        if row:
            row[1], row[5], row[8], row[9] = words, self.tick(), answers, row[9] or top
        else:
            self.rows[(key, 'admin', day)] = [key, words, 'admin', 'admin', day, self.tick(), None, None, answers, top]
        return len(replaced)

    def unapprove(self, key):
        gone = [k for k, row in self.rows.items() if row[0] == key and row[3] == 'admin']
        for k in gone:
            del self.rows[k]
        return len(gone)

    def remove(self, key, day):
        gone = [k for k, row in self.rows.items() if row[0] == key and row[4] == day]
        for k in gone:
            del self.rows[k]
        return len(gone)

    def with_key(self, key):
        self.reads += 1
        return [tuple(row) for row in self.rows.values() if row[0] == key]

    def logged_between(self, first, last):
        self.reads += 1
        keys = {row[0] for row in self.rows.values() if first <= row[4] <= last}
        return [tuple(row) for row in self.rows.values() if row[0] in keys]

    def approved(self, limit):
        rows = [tuple(row) for row in self.rows.values() if row[2] == 'admin' and row[8]]
        return sorted(rows, key=lambda row: row[5], reverse=True)[:limit]

    def mine(self, day=None):
        return [row for row in self.rows.values() if row[2] != 'admin' and (day is None or row[4] == day)]


@pytest.fixture
def boards(monkeypatch):
    """The in-memory table, today's boards live, Pacific's date fixed."""
    import routes.connections as rt
    memory = MemoryBoards()
    monkeypatch.setattr(rt, 'store_board', memory.store)
    monkeypatch.setattr(rt, 'store_marks', memory.store_marks)
    monkeypatch.setattr(rt, 'store_approval', memory.approve)
    monkeypatch.setattr(rt, 'remove_approval', memory.unapprove)
    monkeypatch.setattr(rt, 'remove_board', memory.remove)
    monkeypatch.setattr(rt, 'rows_with_key', memory.with_key)
    monkeypatch.setattr(rt, 'rows_logged_between', memory.logged_between)
    monkeypatch.setattr(rt, 'approved_rows', memory.approved)
    monkeypatch.setattr(rt, 'CONNECTIONS_BOARDS_LIVE', True)
    monkeypatch.setattr(rt, '_pacific_today', lambda: DAY)
    # Every read is fresh: the memo has a test of its own.
    monkeypatch.setattr(rt, 'BOARDS_CACHE_SECONDS', 0)
    monkeypatch.setattr(rt, 'ANSWERS_CACHE_SECONDS', 0)
    return memory


def _player(n):
    return {'X-Forwarded-For': f'198.51.100.{n}' if isinstance(n, int) else n}


def _iso(day):
    return day.isoformat() if isinstance(day, date) else day


def _log(client, player, tiles=BOARD, source='typed', day=DAY):
    body = {'action': 'log_board', 'tiles': tiles, 'source': source, 'played_on': _iso(day)}
    resp = client.post('/connections', headers=_player(player), json=body)
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _mark(client, player, marks, tiles=BOARD, day=DAY):
    body = {'action': 'marks', 'tiles': tiles, 'played_on': _iso(day),
            'marks': [{'tiles': list(t), 'verdict': v} for t, v in marks]}
    resp = client.post('/connections', headers=_player(player), json=body)
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _todays(client, day=DAY, player=99):
    return client.post('/connections', headers=_player(player),
                       json={'action': 'todays_boards', 'played_on': _iso(day)}).get_json()['boards']


def _served(tiles=BOARD, approved=False):
    return {'tiles': sorted(tiles), 'approved': approved}


def _solve(client, tiles=BOARD, marks=(), player=99):
    body = {'tiles': tiles, 'marks': [{'tiles': list(t), 'verdict': v} for t, v in marks]}
    resp = client.post('/connections', headers=_player(player), json=body)
    assert resp.status_code == 200
    return resp.get_json()


def _key(tiles=BOARD):
    from functions import connections as cn
    return cn.board_key(cn.parse_board(tiles))


def _label(result, word):
    return next(g['label'] for g in result['groups'] if word in g['tiles'])


def _groups(result):
    return {frozenset(g['tiles']) for g in result['groups']}


def _approve(client, auth, tiles=BOARD, answer=ANSWER, day=DAY):
    data = {'tiles': json.dumps(tiles), 'played_on': _iso(day), 'tab': 'boards'}
    if answer:
        data.update(groups=json.dumps(answer['groups']), names=json.dumps(answer['names']))
        if 'colors' in answer:
            data['colors'] = json.dumps(answer['colors'])
    return client.post('/connections_admin/approve_typed_board', headers=auth, data=data)


def _preload(html):
    return json.loads(html.split('const PRELOAD = ', 1)[1].split(';\n', 1)[0])


# --- a day of players ---------------------------------------------------------------

def test_two_players_with_the_same_board_serve_it(client, boards):
    _log(client, 1)
    assert _todays(client) == []
    _log(client, 2)
    assert _todays(client) == [_served()]


def test_a_board_is_its_words_in_any_order_served_alphabetically(client, boards):
    _log(client, 1)
    _log(client, 2, tiles=list(reversed(BOARD)))
    [board] = _todays(client)
    assert board['tiles'] == sorted(BOARD) and board['tiles'] != BOARD


def test_players_on_one_network_count_once(client, boards):
    _log(client, '2001:db8:1:1::5')
    _log(client, '2001:db8:1:2::9')       # the same /48
    assert _todays(client) == []
    _log(client, 7)
    assert _todays(client) == [_served()]


def test_a_loaded_board_is_never_logged(client, boards):
    resp = client.post('/connections', headers=_player(1),
                       json={'action': 'log_board', 'tiles': BOARD, 'source': 'shared', 'played_on': '2026-11-20'})
    assert resp.status_code == 400
    assert boards.mine() == []


def test_an_edited_board_back_to_the_offered_one_does_not_vote(client, boards):
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, tiles=list(reversed(BOARD)), source='edited')
    assert len(boards.mine()) == 2
    _log(client, 3, tiles=OTHER, source='edited')
    assert len(boards.mine()) == 3


def test_one_player_logs_at_most_ten_boards_a_day(client, boards):
    import routes.connections as rt
    for n in range(rt.BOARDS_PER_PLAYER_PER_DAY + 2):
        _log(client, 1, tiles=BOARD[:15] + ['WORD' + 'ABCDEFGHIJKL'[n]])
    assert len(boards.mine()) == rt.BOARDS_PER_PLAYER_PER_DAY


def test_a_relog_replaces_the_players_row(client, boards):
    _log(client, 1)
    _log(client, 1, tiles=list(reversed(BOARD)))
    [row] = boards.mine()
    assert row[1] == '|'.join(reversed(BOARD))


def test_boards_go_by_the_players_own_date(client, boards):
    tomorrow = DAY + timedelta(days=1)
    # Players already past midnight (Asia, Oceania) log tomorrow's puzzle.
    _log(client, 1, day=tomorrow)
    _log(client, 2, day=tomorrow)
    assert _todays(client, day=tomorrow) == [_served()]
    assert _todays(client, day=DAY) == []
    # A date no clock on Earth shows is a wrong clock: not logged, nothing served.
    _log(client, 3, tiles=OTHER, day=DAY + timedelta(days=2))
    assert len(boards.mine()) == 2
    assert _todays(client, day=DAY - timedelta(days=2)) == []
    resp = client.post('/connections', json={'action': 'log_board', 'tiles': BOARD, 'source': 'typed',
                                             'played_on': 'soon'})
    assert resp.status_code == 400


def test_the_dark_launch_logs_but_offers_nothing(client, boards, monkeypatch):
    import routes.connections as rt
    monkeypatch.setattr(rt, 'CONNECTIONS_BOARDS_LIVE', False)
    _log(client, 1)
    _log(client, 2)
    assert len(boards.mine()) == 2 and _todays(client) == []
    _approve(client, _admin_headers(monkeypatch))
    # No answers either, on the public page.
    assert _solve(client)['checked'] is False
    auth = _admin_headers(monkeypatch)
    reply = client.post('/connections_admin/board', headers=auth,
                        json={'action': 'todays_boards', 'played_on': '2026-11-20'})
    assert reply.get_json()['boards'] == [_served(approved=True)]


def test_at_most_three_boards_a_day_approval_first(client, boards, monkeypatch):
    player = 10
    for players, tiles in zip((4, 3, 2), (OTHER, THIRD, FOURTH)):
        for _ in range(players):
            player += 1
            _log(client, player, tiles=tiles)
    assert [b['tiles'] for b in _todays(client)] == [sorted(OTHER), sorted(THIRD), sorted(FOURTH)]
    _approve(client, _admin_headers(monkeypatch))
    assert _todays(client) == [_served(approved=True), _served(OTHER), _served(THIRD)]


def test_a_past_puzzle_is_not_served_again(client, boards, monkeypatch):
    yesterday = DAY - timedelta(days=1)
    _log(client, 1, day=yesterday)
    _log(client, 2, day=yesterday)
    # Two archive players type it today: still yesterday's puzzle.
    _log(client, 3)
    _log(client, 4)
    assert _todays(client) == []
    # Unless James approves it for today.
    _approve(client, _admin_headers(monkeypatch))
    assert _todays(client) == [_served(approved=True)]


def test_one_player_alone_cannot_date_a_board(client, boards):
    _log(client, 1, day=DAY - timedelta(days=1))
    _log(client, 2)
    _log(client, 3)
    assert _todays(client) == [_served()]


def test_todays_boards_are_read_once_a_minute(client, boards, monkeypatch):
    import routes.connections as rt
    monkeypatch.setattr(rt, 'BOARDS_CACHE_SECONDS', 60)
    _todays(client)
    reads = boards.reads
    _todays(client)
    _todays(client)
    assert boards.reads == reads
    # An admin change is seen at once.
    _approve(client, _admin_headers(monkeypatch))
    assert _todays(client) == [_served(approved=True)]


def test_a_failed_read_keeps_the_last_boards_and_waits_to_retry(client, boards, monkeypatch):
    import routes.connections as rt
    monkeypatch.setattr(rt, 'BOARDS_CACHE_SECONDS', 0)
    _log(client, 1)
    _log(client, 2)
    assert _todays(client) == [_served()]

    def down(*_args):
        raise RuntimeError('no database')
    monkeypatch.setattr(rt, 'rows_logged_between', down)
    # The memo's boards stay on offer through an outage.
    assert _todays(client) == [_served()]
    expires = rt._boards_cache[DAY][0]
    assert expires > rt.time.monotonic() + rt.READ_RETRY_SECONDS - 5


# --- players' marks -------------------------------------------------------------------

RIGHT = (tuple(GROUPS[0]), 'right')
WRONG = (('APPLE', 'PEAR', 'PLUM', 'DOG'), 'wrong')


def test_marks_on_a_loaded_board_never_count_toward_serving_it(client, boards):
    _mark(client, 1, [RIGHT])
    _mark(client, 2, [RIGHT])
    [first, second] = boards.mine()
    assert first[2] == 'loaded' and json.loads(first[7]) == [['APPLE|PEAR|PLUM|GRAPE', 'r']]
    assert _todays(client) == []
    # A logged board keeps its source when its marks come in.
    _log(client, 3)
    _mark(client, 3, [RIGHT])
    assert {row[2] for row in boards.mine()} == {'loaded', 'typed'}


def test_every_kind_of_mark_is_kept_by_its_code(client, boards):
    _mark(client, 1, [RIGHT, WRONG])
    [row] = boards.mine()
    assert [code for _words, code in json.loads(row[7])] == ['r', 'w']


def test_three_networks_confirm_a_group(client, boards):
    for n in (1, 2):
        _mark(client, n, [RIGHT])
    assert _label(_solve(client), 'APPLE') != 'players'
    _mark(client, 3, [RIGHT])
    result = _solve(client)
    assert _label(result, 'APPLE') == 'players' and result['checked'] is False
    # The player's own mark still reads as theirs.
    assert _label(_solve(client, marks=[RIGHT]), 'APPLE') == 'yours'


def test_more_misses_refuse_a_group_and_a_tie_settles_nothing(client, boards):
    refused = (tuple(GROUPS[0]), 'wrong')
    for n in (1, 2, 3):
        _mark(client, n, [refused])
    assert FRUIT not in _groups(_solve(client))
    for n in (4, 5, 6):
        _mark(client, n, [RIGHT])
    tied = _solve(client)
    assert FRUIT in _groups(tied) and _label(tied, 'APPLE') != 'players'


def test_a_wrong_mark_leaves_out_only_that_group(client, boards):
    import routes.connections as rt
    wrong = (tuple(GROUPS[0]), 'wrong')
    # The player's own: the solver leaves that group out, and only that.
    assert FRUIT not in _groups(_solve(client, marks=[wrong]))
    result = _solve(client, marks=[WRONG])
    assert FRUIT in _groups(result) and result['mistakes'] == 1
    for n in (1, 2, 3):
        _mark(client, n, [wrong])
    assert rt.mark_counts(boards.with_key(_key()))[FRUIT] == [0, 3]
    assert FRUIT not in _groups(_solve(client))


def test_a_players_latest_marks_are_the_ones_that_count(client, boards):
    for n in (1, 2, 3):
        _mark(client, n, [RIGHT])
    _mark(client, 3, [])
    assert _label(_solve(client), 'APPLE') != 'players'


def test_groups_players_confirm_must_fit_together(client, boards):
    import routes.connections as rt
    clash = (('APPLE', 'PEAR', 'DOG', 'CAT'), 'right')     # shares two words with RIGHT
    for n in (1, 2, 3, 4):
        _mark(client, n, [RIGHT])
    for n in (5, 6, 7):
        _mark(client, n, [clash])
    assert rt.crowd_answers(boards.with_key(_key()))['players'] == [FRUIT]


def test_marks_off_the_board_are_refused(client, boards):
    for tiles in (['APPLE', 'PEAR', 'PLUM', 'NOPE'], ['APPLE', 'PEAR', 'PLUM'], ['APPLE', 'PEAR', 'PLUM', 'PLUM']):
        resp = client.post('/connections', json={'action': 'marks', 'tiles': BOARD, 'played_on': '2026-11-20',
                                                 'marks': [{'tiles': tiles, 'verdict': 'right'}]})
        assert resp.status_code == 400, tiles
    assert boards.mine() == []


# --- James's answers -------------------------------------------------------------------

def test_admin_pages_need_the_password(client, boards):
    for path in ('/connections_admin', '/connections_admin/board'):
        assert client.get(path).status_code == 401
    for path in ('/connections_admin/approve_typed_board', '/connections_admin/unapprove_board',
                 '/connections_admin/remove_board'):
        assert client.post(path).status_code == 401, path


def test_an_approved_answer_is_checked_for_every_player_of_the_board(client, boards, monkeypatch):
    resp = _approve(client, _admin_headers(monkeypatch))
    assert resp.status_code == 302 and 'success=' in resp.headers['Location']
    result = _solve(client, tiles=list(reversed(BOARD)))
    assert result['checked'] is True and all(g['label'] == 'checked' for g in result['groups'])
    assert _groups(result) == {frozenset(g) for g in GROUPS}
    themes = {frozenset(g['tiles']): g['theme'] for g in result['groups']}
    assert themes[FRUIT] == 'Fruit' and themes[frozenset(GROUPS[3])] == 'Instruments'
    # James's answer beats what players marked.
    for n in (1, 2, 3):
        _mark(client, n, [(('APPLE', 'PEAR', 'DOG', 'CAT'), 'right')])
    assert all(g['label'] == 'checked' for g in _solve(client)['groups'])


def test_an_approval_keeps_the_solvers_first_pass_from_before_it(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    [row] = [r for r in boards.rows.values() if r[2] == 'admin']
    top = json.loads(row[9])
    assert len(top['groups']) == 4 and all(len(g) == 5 for g in top['groups'])
    # Saving the answer again keeps the first pass: it came before any answer.
    _approve(client, auth, answer=dict(ANSWER, names=['', '', '', '']))
    [row] = [r for r in boards.rows.values() if r[2] == 'admin']
    assert json.loads(row[9]) == top and json.loads(row[8])['names'] == ['', '', '', '']


def test_a_first_pass_that_fails_never_stops_the_approval(client, boards, monkeypatch):
    import routes.connections as rt

    def broken(*_args):
        raise RuntimeError('solver down')
    monkeypatch.setattr(rt, '_first_pass', broken)
    resp = _approve(client, _admin_headers(monkeypatch))
    assert 'success=' in resp.headers['Location']
    [row] = [r for r in boards.rows.values() if r[2] == 'admin']
    assert row[8] is not None and row[9] is None
    assert _solve(client)['checked'] is True


def test_an_approval_without_groups_serves_the_board_alone(client, boards, monkeypatch):
    resp = _approve(client, _admin_headers(monkeypatch), answer=None)
    assert 'success=' in resp.headers['Location']
    assert _todays(client) == [_served(approved=True)]
    [row] = [r for r in boards.rows.values() if r[2] == 'admin']
    assert row[8] is None and row[9] is None
    assert _solve(client)['checked'] is False


def test_an_approvals_colors_name_each_groups_color(client, boards, monkeypatch):
    import routes.connections as rt
    auth = _admin_headers(monkeypatch)
    _approve(client, auth, answer=dict(ANSWER, colors=COLORS))
    [row] = [r for r in boards.rows.values() if r[2] == 'admin']
    assert json.loads(row[8])['colors'] == COLORS
    result = _solve(client, tiles=list(reversed(BOARD)))
    assert {frozenset(g['tiles']): g['color'] for g in result['groups']} == {
        frozenset(g): c for g, c in zip(GROUPS, COLORS)}
    html = client.get('/connections_admin', headers=auth).get_data(as_text=True)
    assert 'PIANO + GUITAR + VIOLIN + DRUM <span class="label">purple</span>' in html
    # The same answer without colors: none for players.
    _approve(client, auth, answer=dict(ANSWER, colors=['', '', '', '']))
    [row] = [r for r in boards.rows.values() if r[2] == 'admin']
    assert 'colors' not in json.loads(row[8])
    assert {g['color'] for g in _solve(client)['groups']} == {None}
    # Damaged colors are no colors; the answer itself still counts.
    damaged = rt.parse_answer(json.dumps(dict(ANSWER, colors=['purple', 'blue'])))
    assert damaged['colors'] is None and damaged['groups'][0] == FRUIT
    assert rt.parse_answer(json.dumps(dict(ANSWER, colors='purple')))['colors'] is None


def test_the_editor_opens_with_the_answers_colors(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _log(client, 1)
    html = client.get(f'/connections_admin/board?key={_key()}', headers=auth).get_data(as_text=True)
    assert _preload(html)['colors'] == [''] * 4
    _approve(client, auth, answer=dict(ANSWER, colors=COLORS))
    html = client.get(f'/connections_admin/board?key={_key()}', headers=auth).get_data(as_text=True)
    assert _preload(html)['colors'] == COLORS
    assert 'name="colors"' in html


def test_one_approval_a_date(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    resp = _approve(client, auth, tiles=OTHER, answer=None)
    assert 'in+place+of+your+earlier' in resp.headers['Location']
    assert _todays(client) == [_served(OTHER, approved=True)]


@pytest.mark.parametrize('change', [
    {'tiles': 'not json'},
    {'tiles': json.dumps(BOARD[:15])},
    {'tiles': json.dumps(BOARD[:15] + ['APPLE'])},
    {'played_on': 'someday'},
    {'groups': json.dumps(GROUPS[:3])},
    {'groups': json.dumps([GROUPS[0], GROUPS[0], GROUPS[2], GROUPS[3]])},
    {'groups': json.dumps([GROUPS[0][:3] + ['DOG'], ['GRAPE'] + GROUPS[1][1:], GROUPS[2], GROUPS[3][:3]])},
    {'groups': json.dumps([GROUPS[0][:3] + ['NOPE'], GROUPS[1], GROUPS[2], GROUPS[3]])},
    {'groups': 'not json'},
    {'groups': json.dumps(7)},
    # Colors are all four, different, or none.
    {'colors': json.dumps(['purple', 'blue', '', ''])},
    {'colors': json.dumps(['purple', 'purple', 'blue', 'green'])},
    {'colors': json.dumps(['purple', 'blue', 'green', 'red'])},
    {'colors': json.dumps('purple')},
    {'colors': 'not json'},
])
def test_a_bad_approval_changes_nothing(client, boards, monkeypatch, change):
    data = {'tiles': json.dumps(BOARD), 'played_on': '2026-11-20', 'groups': json.dumps(GROUPS),
            'names': json.dumps(ANSWER['names'])}
    data.update(change)
    resp = client.post('/connections_admin/approve_typed_board', headers=_admin_headers(monkeypatch), data=data)
    assert resp.status_code == 302 and 'error=' in resp.headers['Location']
    assert boards.rows == {}


def test_long_names_are_cut_and_odd_ones_dropped(client, boards, monkeypatch):
    import routes.connections as rt
    answer = dict(ANSWER, names=['x' * 99, 7, None, '  spaced   out  '])
    _approve(client, _admin_headers(monkeypatch), answer=answer)
    [row] = [r for r in boards.rows.values() if r[2] == 'admin']
    assert json.loads(row[8])['names'] == ['x' * rt.NAME_MAX, '', '', 'spaced out']


def _width(column):
    path = os.path.join(os.path.dirname(__file__), os.pardir, 'mysql_tables', 'connections_boards.sql')
    with open(path, encoding='utf-8') as fh:
        return int(re.search(rf'^\s*{column}\s+VARCHAR\((\d+)\)', fh.read(), re.M).group(1))


def test_the_longest_board_marks_and_answer_fit_their_columns_and_read_back(client, boards, monkeypatch):
    import routes.connections as rt
    from functions import connections as cn
    # Sixteen 40-letter words, and four names at the most a name can be, of
    # characters JSON writes as 12 each (an emoji).
    tiles = [c * cn.MAX_TILE_LEN for c in 'ABCDEFGHIJKLMNOP']
    groups = [tiles[k:k + 4] for k in range(0, 16, 4)]
    names = ['\U0001F600' * rt.NAME_MAX] * cn.GROUPS
    answer = {'groups': groups, 'names': names, 'colors': COLORS}
    assert 'success=' in _approve(client, _admin_headers(monkeypatch), tiles=tiles, answer=answer).headers['Location']
    [row] = [r for r in boards.rows.values() if r[2] == 'admin']
    assert len(row[1]) <= _width('words') and len(row[8]) <= _width('answers') and len(row[9]) <= _width('solver_top')
    assert rt.parse_answer(row[8])['names'] == names and rt.parse_answer(row[8])['colors'] == COLORS
    assert {g['theme'] for g in _solve(client, tiles=tiles)['groups']} == {names[0]}
    # As many marks as a board takes, each of four of the longest words.
    marks = [((tiles[k % 13], tiles[k % 13 + 1], tiles[k % 13 + 2], tiles[k % 13 + 3]), 'wrong')
             for k in range(rt.MAX_MARKS)]
    _mark(client, 1, marks, tiles=tiles)
    [mine] = boards.mine()
    assert len(json.loads(mine[7])) == rt.MAX_MARKS and len(mine[7]) <= _width('marks')


@pytest.mark.parametrize('damaged', [
    {'groups': GROUPS[:3]},
    {'groups': [GROUPS[0], GROUPS[0], GROUPS[2], GROUPS[3]]},
    {'groups': [[['APPLE'], 'PEAR', 'PLUM', 'GRAPE']] + GROUPS[1:]},
    {'groups': 7},
])
def test_a_damaged_answer_is_no_answer_and_players_marks_still_count(client, boards, monkeypatch, damaged):
    import routes.connections as rt
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    boards.rows[(_key(), 'admin', DAY)][8] = json.dumps(damaged)
    assert rt.parse_answer(json.dumps(damaged)) is None
    for n in (1, 2, 3):
        _mark(client, n, [RIGHT])
    result = _solve(client)
    assert result['checked'] is False and _label(result, 'APPLE') == 'players'
    for tab in ('boards', 'accuracy'):
        assert client.get(f'/connections_admin?tab={tab}', headers=auth).status_code == 200


def test_undo_and_remove(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _log(client, 1)
    _approve(client, auth)
    resp = client.post('/connections_admin/unapprove_board', headers=auth, data={'key': _key()})
    assert 'success=' in resp.headers['Location'] and _todays(client) == []
    resp = client.post('/connections_admin/unapprove_board', headers=auth, data={'key': _key()})
    assert 'error=' in resp.headers['Location']
    _log(client, 2)
    assert _todays(client) == [_served()]
    resp = client.post('/connections_admin/remove_board', headers=auth,
                       data={'key': _key(), 'played_on': DAY.isoformat()})
    assert 'success=' in resp.headers['Location'] and boards.rows == {} and _todays(client) == []
    for bad in ({'key': 'x', 'played_on': '2026-11-20'}, {'key': _key(), 'played_on': 'never'}):
        assert 'error=' in client.post('/connections_admin/remove_board', headers=auth,
                                       data=bad).headers['Location']


# --- boards like the one being typed (match_board) ---------------------------------

def _match(client, tiles, day=DAY):
    resp = client.post('/connections', headers=_player(97),
                       json={'action': 'match_board', 'tiles': tiles, 'played_on': _iso(day)})
    assert resp.status_code == 200
    return resp.get_json()['boards']


def test_a_past_board_a_word_off_is_offered_with_its_answers(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth, day=DAY - timedelta(days=9))
    # A replay of that puzzle, one word mistyped: offered, from its day.
    typo = ['APPEL'] + BOARD[1:]
    assert _match(client, typo) == [{'tiles': sorted(BOARD), 'approved': True, 'day': '2026-11-11'}]
    # Six words in is enough; five isn't, nor six of thirteen typed.
    assert len(_match(client, BOARD[:6])) == 1
    assert _match(client, BOARD[:5]) == []
    assert _match(client, BOARD[:6] + OTHER[:7]) == []
    # The very board is never offered to itself: it has its answers already.
    assert _match(client, BOARD) == []
    assert _solve(client)['checked'] is True


def test_matching_reaches_a_day_ahead_and_the_days_own_boards(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth, day=DAY + timedelta(days=1))
    _approve(client, auth, tiles=OTHER, answer=None, day=DAY + timedelta(days=2))
    # A player whose date is already tomorrow can have tomorrow's board;
    # nobody can have the day after's yet.
    assert len(_match(client, BOARD[:8], day=DAY + timedelta(days=1))) == 1
    assert _match(client, OTHER[:8]) == []
    # The players' boards for the player's date count too.
    _log(client, 1, tiles=THIRD)
    _log(client, 2, tiles=THIRD)
    assert _match(client, THIRD[:7] + ['TYPO']) == [{'tiles': sorted(THIRD), 'approved': False, 'day': '2026-11-20'}]


def test_a_board_answered_for_two_dates_matches_as_the_later_one(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    # Answered for 11-17, then again for 11-11 (saved last), and for 11-23,
    # past anyone's date: the match is the 11-17 one.
    _approve(client, auth, day=DAY - timedelta(days=3))
    _approve(client, auth, day=DAY + timedelta(days=3))
    _approve(client, auth, day=DAY - timedelta(days=9))
    typo = ['APPEL'] + BOARD[1:]
    assert [b['day'] for b in _match(client, typo)] == ['2026-11-17']
    # On offer for the player's own date, it comes as that date's, though
    # it's answered for a later one (tomorrow) too.
    _approve(client, auth, day=DAY - timedelta(days=1))
    _approve(client, auth, day=DAY + timedelta(days=1))
    assert [b['day'] for b in _match(client, typo)] == ['2026-11-21']
    assert [b['day'] for b in _match(client, typo, day=DAY - timedelta(days=1))] == ['2026-11-19']


def test_an_undone_approval_is_not_matched_from_before_the_undo(client, boards, monkeypatch):
    import routes.connections as rt
    auth = _admin_headers(monkeypatch)
    _approve(client, auth, day=DAY - timedelta(days=9))
    typo = ['APPEL'] + BOARD[1:]
    assert len(_match(client, typo)) == 1
    client.post('/connections_admin/unapprove_board', headers=auth, data={'key': _key()})

    def down(*_args):
        raise RuntimeError('no database')
    monkeypatch.setattr(rt, 'approved_rows', down)
    assert _match(client, typo) == []


def test_matching_needs_words(client, boards):
    for bad in ({'tiles': 'APPLE'}, {'tiles': BOARD + ['EXTRA']}, {'tiles': [1, 2, 3]}):
        resp = client.post('/connections', headers=_player(97),
                           json={'action': 'match_board', 'played_on': '2026-11-20', **bad})
        assert resp.status_code == 400, bad
    # A clock that can't be today anywhere matches nothing.
    assert _match(client, BOARD[:8], day=DAY + timedelta(days=5)) == []


# --- the admin pages ------------------------------------------------------------------

def test_a_players_earlier_tries_fold_away(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    typo = ['APPEL'] + BOARD[1:]
    # Player 1 fixed a typo; player 2's only board is another one entirely.
    _log(client, 1, tiles=typo)
    _log(client, 1)
    _log(client, 2, tiles=OTHER)
    html = client.get('/connections_admin', headers=auth).get_data(as_text=True)
    fold = html.index('<details class="earlier-tries">')
    assert '1 earlier try:' in html and html.count('<details class="earlier-tries">') == 1
    assert html.index(f'key={_key()}&') < fold and html.index(f'key={_key(OTHER)}&') < fold
    assert html.index(f'key={_key(typo)}&') > fold
    assert len(boards.rows) == 3


def test_the_admin_page_shows_each_date_and_why(client, boards, monkeypatch):
    from functions import connections as cn
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, tiles=OTHER)
    _log(client, 4, tiles=THIRD, day=DAY + timedelta(days=1))
    _mark(client, 5, [RIGHT])
    html = client.get('/connections_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert '2026-11-21' in html and cn.puzzle_label(DAY) in html
    assert 'Served' in html and 'needs 1 more player' in html
    assert f'/connections_admin/board?key={_key()}&amp;day=2026-11-20' in html
    assert '<span>APPLE</span>' in html
    # The solver's prediction, and the players' marks.
    assert 'APPLE + PEAR + PLUM + GRAPE <span class="label">(sure)</span>' in html
    assert 'APPLE + GRAPE + PEAR + PLUM: <span class="right">1</span>' in html


def test_the_accuracy_tab_scores_the_first_pass_before_each_answer(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    html = client.get('/connections_admin?tab=accuracy', headers=auth).get_data(as_text=True)
    assert 'Groups:</strong> 4 / 4 right' in html and 'Whole boards:</strong> 1 / 1' in html
    assert 'First group:</strong> 1 / 1' in html and 'Sure: 4 / 4' in html
    assert 'APPLE + PEAR + PLUM + GRAPE' in html and '(Fruit)' in html
    assert '<td>cos_mean</td>' in html


def test_only_a_boards_first_answer_keeps_a_first_pass(client, boards, monkeypatch):
    import routes.connections as rt
    auth = _admin_headers(monkeypatch)
    old = DAY - timedelta(days=rt.ACCURACY_DAYS + 10)
    _approve(client, auth, day=old)
    # A first pass that stands out, to see which one the tab scores.
    standout = [['APPLE', 'PEAR', 'PLUM', 'DOG', 'guess'], ['GRAPE', 'CAT', 'HORSE', 'COW', 'guess'],
                GROUPS[2] + ['sure'], GROUPS[3] + ['sure']]
    boards.rows[(_key(), 'admin', old)][9] = json.dumps({'groups': standout})
    # Answered again for a later date: the solver has seen an answer by then,
    # so that approval keeps no first pass of its own.
    _approve(client, auth, day=DAY)
    assert boards.rows[(_key(), 'admin', DAY)][9] is None
    # Listed by its latest date, and scored on its first answer's first pass,
    # however old that is.
    html = client.get('/connections_admin?tab=accuracy', headers=auth).get_data(as_text=True)
    assert 'Groups:</strong> 2 / 4 right' in html and 'Whole boards:</strong> 0 / 1' in html
    assert '<span class="wrong">APPLE + PEAR + PLUM + DOG</span>' in html
    # Without that first answer, there is nothing fair to score.
    client.post('/connections_admin/remove_board', headers=auth, data={'key': _key(), 'played_on': old.isoformat()})
    html = client.get('/connections_admin?tab=accuracy', headers=auth).get_data(as_text=True)
    assert 'not kept' in html and 'Groups:</strong>' not in html


def test_the_board_entry_page_opens_a_board_and_never_logs_or_marks(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _log(client, 1, tiles=list(reversed(BOARD)))
    html = client.get(f'/connections_admin/board?key={_key()}&day=2026-11-20', headers=auth).get_data(as_text=True)
    preload = _preload(html)
    assert preload['tiles'] == list(reversed(BOARD)) and len(preload['groups']) == 4
    assert {frozenset(g) for g in preload['groups']} == {frozenset(g) for g in GROUPS}
    assert "the solver's groups" in preload['note']
    assert 'value="2026-11-20"' in html and 'Approve' in html
    assert 'Frequently Asked Questions' not in html and 'More daily puzzle solvers' not in html
    for body in ({'action': 'log_board', 'tiles': BOARD, 'source': 'typed', 'played_on': '2026-11-20'},
                 {'action': 'marks', 'tiles': BOARD, 'marks': [], 'played_on': '2026-11-20'}):
        assert client.post('/connections_admin/board', headers=auth, json=body).status_code == 400
    assert len(boards.mine()) == 1
    assert client.post('/connections_admin/board', headers=auth, json={'tiles': BOARD}).status_code == 200
    # Once answered, it opens with James's own answer.
    _approve(client, auth)
    preload = _preload(client.get(f'/connections_admin/board?key={_key()}', headers=auth).get_data(as_text=True))
    assert preload['names'] == ANSWER['names'] and preload['groups'] == GROUPS and 'your answer' in preload['note']
    assert 'Not a board' in client.get('/connections_admin/board?key=nope', headers=auth).get_data(as_text=True)
    missing = client.get(f"/connections_admin/board?key={'0' * 40}", headers=auth).get_data(as_text=True)
    assert 'No board has that key' in missing


def test_the_editor_starts_from_the_groups_players_confirmed(client, boards, monkeypatch):
    for n in (1, 2, 3):
        _mark(client, n, [RIGHT])
    html = client.get(f'/connections_admin/board?key={_key()}', headers=_admin_headers(monkeypatch))
    preload = _preload(html.get_data(as_text=True))
    assert FRUIT in {frozenset(g) for g in preload['groups']} and 'players confirmed' in preload['note']


def test_the_editor_opens_the_answer_players_get_and_when_it_was_saved(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)                                              # saved 11-20 06:01
    later = dict(ANSWER, names=['Fruits', 'Farm', 'Trees', 'Music'])
    _approve(client, auth, answer=later, day=DAY + timedelta(days=1))   # saved 11-20 06:02
    html = client.get(f'/connections_admin/board?key={_key()}&day={DAY.isoformat()}', headers=auth)
    preload = _preload(html.get_data(as_text=True))
    assert preload['names'] == later['names'] and preload['note'] == 'your answer from 11-20 06:02'


def test_the_board_entry_page_has_the_paste_box_and_players_dont(client, boards, monkeypatch):
    """James pastes a whole board and taps Fill the board
    (templates/_paste_board.html); the public page has none of it."""
    html = client.get('/connections_admin/board', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    for hook in ('id="con-paste-text"', 'id="con-paste-fill"', '>Fill the board</button>', '.jj-paste .jj-paste-text',
                 'function boardFromText(', "wirePaste('con', boardFromText", 'function pasteDay('):
        assert hook in html, f"the board entry lost {hook}"
    html = client.get('/connections').get_data(as_text=True)
    for hook in ('con-paste-board', 'con-paste-text', 'jj-paste', 'wirePaste', 'pasteDay', 'boardFromText'):
        assert hook not in html, f"players got {hook}"


# --- the SQL itself ---------------------------------------------------------------------

# A lock that's free, and a player with no boards yet.
FREE = {'GET_LOCK': (1,), 'RELEASE_LOCK': (1,), 'SELECT COUNT(*)': (0,)}


def test_the_writes_say_what_they_mean(monkeypatch):
    import routes.connections as rt
    db = _ScriptedDB(answers=dict(FREE))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, 'p' * 32, _key(), '|'.join(BOARD), 'typed')
    # Counted and inserted under one lock on this voter's rows for the date.
    assert [s.split('(')[0] for s, _ in db.executed] == [
        'SELECT GET_LOCK', 'SELECT COUNT', 'INSERT INTO connections_boards ', 'SELECT RELEASE_LOCK']
    lock = 'connections:' + 'v' * 32 + ':2026-11-20'
    assert db.executed[0][1] == (lock, rt.LOCK_SECONDS) and db.executed[-1][1] == (lock,) and len(lock) <= 64
    [(sql, params)] = db.statements('INSERT INTO connections_boards')
    assert 'AS new ON DUPLICATE KEY UPDATE words = new.words, source = new.source' in sql
    assert params[0] == DAY and params[4] == '|'.join(BOARD) and sql.count('%s') == len(params)
    rt.store_marks(DAY, 'v' * 32, 'p' * 32, _key(), '|'.join(BOARD), '[]')
    sql, params = db.statements('INSERT INTO connections_boards')[-1]
    assert 'ON DUPLICATE KEY UPDATE marks = new.marks' in sql and 'source = new' not in sql
    assert params[5] == 'loaded' and sql.count('%s') == len(params)
    rt.store_approval(DAY, _key(), '|'.join(BOARD), '{}', '{"groups": []}', 'abcd1234')
    sql, params = db.statements('INSERT INTO connections_boards')[-1]
    assert params[1] == 'admin' and params[4] == 'admin' and sql.count('%s') == len(params)
    assert 'COALESCE(connections_boards.solver_top, new.solver_top)' in sql
    assert [s.split(' ')[0] for s, _ in db.executed[-5:]] == ['SELECT', 'START', 'DELETE', 'INSERT', 'SELECT']
    # The same lock whichever board is approved, so two can't both go in.
    assert db.executed[-5][1] == ('connections:admin:2026-11-20', rt.LOCK_SECONDS)
    assert db.executed[-3][1] == ('admin', DAY, _key())
    failing = _ScriptedDB(answers=dict(FREE), fail='INSERT INTO connections_boards')
    monkeypatch.setattr(rt, 'db_cursor', failing)
    with pytest.raises(RuntimeError):
        rt.store_approval(DAY, _key(), '|'.join(BOARD), None, None, None)
    assert [s.split('(')[0] for s, _ in failing.executed[-2:]] == ['ROLLBACK', 'SELECT RELEASE_LOCK']
    assert failing.commits == 0
    monkeypatch.setattr(rt, 'db_cursor', db)
    assert rt.remove_approval(_key()) == 1
    assert db.statements('DELETE FROM connections_boards WHERE board_key = %s AND voter_hash = %s')
    assert rt.remove_board(_key(), DAY) == 1
    rt.rows_logged_between(DAY, DAY)
    assert db.statements('WHERE board_key IN (SELECT board_key FROM connections_boards WHERE played_on BETWEEN')
    rt.approved_rows(5)
    [(sql, params)] = db.statements('WHERE source = %s AND answers IS NOT NULL')
    assert params == ('admin', 5) and 'ORDER BY updated_at DESC LIMIT %s' in sql


@pytest.mark.parametrize('answer', [(0,), (None,), None])
def test_a_write_that_cannot_get_its_lock_writes_nothing(client, capsys, monkeypatch, answer):
    import routes.connections as rt
    from monitoring import alerts
    alerts.reset_throttle()
    db = _ScriptedDB(answers=dict(FREE, GET_LOCK=answer))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, None, _key(), '|'.join(BOARD), 'typed')
    assert 'connections_board_log_failed' in ''.join(capsys.readouterr())
    resp = _approve(client, _admin_headers(monkeypatch))
    assert 'Database+error' in resp.headers['Location']
    assert {s.split('(')[0] for s, _ in db.executed if 'GET_LOCK' in s or 'INSERT' in s} == {'SELECT GET_LOCK'}
    assert db.commits == 0


def test_a_player_over_the_daily_limit_logs_nothing(monkeypatch):
    import routes.connections as rt
    db = _ScriptedDB(answers=dict(FREE, **{'SELECT COUNT(*)': (rt.BOARDS_PER_PLAYER_PER_DAY,)}))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, None, _key(), '|'.join(BOARD), 'typed')
    rt.store_marks(DAY, 'v' * 32, None, _key(), '|'.join(BOARD), '[]')
    assert not db.statements('INSERT INTO connections_boards')
    # Let go of all the same.
    assert db.executed[-1][0].startswith('SELECT RELEASE_LOCK')


def test_a_failed_log_or_read_alerts_and_the_page_carries_on(client, capsys, monkeypatch):
    import routes.connections as rt
    from monitoring import alerts
    # DAY is fixed, so pin "today" to it; on the real clock a date more than a day away is ignored.
    monkeypatch.setattr(rt, '_pacific_today', lambda: DAY)
    alerts.reset_throttle()
    _log(client, 1)
    _mark(client, 1, [RIGHT])
    assert _todays(client) == []
    assert _groups(_solve(client)) == {frozenset(g) for g in GROUPS}
    out = capsys.readouterr().out
    assert 'check=connections_board_log_failed' in out and 'check=connections_board_read_failed' in out


# --- today's board in the page as it arrives ------------------------------------------

def _first_paint(html):
    """The boards the page arrived with, by date, which its offer script
    draws at once for the player's own."""
    return json.loads(re.search(r'const FIRST_BOARDS = (.*?);\n', html).group(1))


def test_the_page_arrives_with_the_boards_its_last_lookups_found(client, boards, monkeypatch):
    # An offer drawn after the page paints pushes the boxes down (a layout
    # shift), so the page carries each nearby date's boards as the memo last
    # had them, and loading it never reads the table.
    import routes.connections as rt
    monkeypatch.setattr(rt, '_boards_cache', {})
    _log(client, 1)
    _log(client, 2)
    assert _first_paint(client.get('/connections').get_data(as_text=True)) is None
    assert _todays(client) == [_served()]
    assert _todays(client, day=DAY + timedelta(days=1)) == []

    def no_reads(*_args):
        raise AssertionError('the page read the boards table')
    monkeypatch.setattr(rt, 'rows_logged_between', no_reads)
    assert _first_paint(client.get('/connections').get_data(as_text=True)) == {DAY.isoformat(): [_served()]}
    rt._forget_boards()
    assert _first_paint(client.get('/connections').get_data(as_text=True)) is None


def test_todays_board_and_its_number_are_in_the_html_but_never_its_answer(client, boards, monkeypatch):
    # Search engines read the HTML: Pacific today's board, with the puzzle's
    # number and date, is in it as the server sends it. The answer stays
    # behind a tap.
    import routes.connections as rt
    from functions import connections as cn
    auth = _admin_headers(monkeypatch)
    html = client.get('/connections').get_data(as_text=True)
    assert not re.search(r'Connections #\d', html)
    _approve(client, auth, answer=dict(ANSWER, colors=COLORS))
    _todays(client)
    html = client.get('/connections').get_data(as_text=True)
    offer = html[html.index('id="con-shared"'):html.index('</div>', html.index('id="con-shared-picks"'))]
    assert cn.puzzle_label(DAY) in offer and 'hidden' not in offer.split('>', 1)[0]
    assert all(f'<span>{w}</span>' in offer for w in BOARD)
    for name in ('Fruit', 'Instruments', 'APPLE + PEAR'):
        assert name not in html
    # Only Pacific today's: tomorrow's boards go in the script's data alone.
    monkeypatch.setattr(rt, '_pacific_today', lambda: DAY - timedelta(days=1))
    html = client.get('/connections').get_data(as_text=True)
    assert not re.search(r'Connections #\d', html)
    assert _first_paint(html) == {DAY.isoformat(): [_served(approved=True)]}
