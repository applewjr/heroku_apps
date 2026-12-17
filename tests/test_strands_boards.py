"""Strands' today's boards, players' marks, James's answers and
/strands_admin (routes/strands.py).

Nothing here reaches a real database: secret_pass points at the production
JawsDB. Most tests swap the module's table functions for an in-memory
stand-in (MemoryBoards); the SQL itself is checked against test_blossom's
scripted fake. Each simulated player is a different X-Forwarded-For, which
is what helpers.client_ip reads. The boards are made up (test_strands.py's
trees board and boards made from it), never a real puzzle's.
"""

import json
import re
from datetime import date, datetime, timedelta

import pytest

from test_blossom import _admin_headers, _ScriptedDB

DAY = date(2026, 11, 20)
# test_strands.py's made-up board: WOODLAND down the left side, a tree on
# each row.
ROWS = ['WMAPLE', 'OBIRCH', 'OCEDAR', 'DASPEN', 'LLARCH', 'AALDER', 'NROWAN', 'DHAZEL']
BOARD = ''.join(ROWS)
TREES = ['MAPLE', 'BIRCH', 'CEDAR', 'ASPEN', 'LARCH', 'ALDER', 'ROWAN', 'HAZEL']
ANSWERS = ['WOODLAND*'] + TREES
SPANGRAM_PATH = tuple(range(0, 48, 6))
# The same board in a mirror: WOODLAND down the right side.
OTHER = ''.join(row[::-1] for row in ROWS)
# Two more boards, just letters: the rows in other orders.
THIRD = ''.join(ROWS[1:] + ROWS[:1])
FOURTH = ''.join(reversed(ROWS))


def tree_path(r):
    return tuple(range(r * 6 + 1, r * 6 + 6))


def _path_text(path):
    return '-'.join(map(str, path))


class MemoryBoards:
    """Stands in for strands_boards: the writers write here and the readers
    read back, rows in routes.strands._COLUMNS order (letters, theme,
    word_count, source, voter_hash, played_on, updated_at, prefix_hash,
    marks, answers, solver_top, solver_version)."""

    def __init__(self):
        self.rows = {}
        self.clock = datetime(2026, 11, 20, 6, 0)
        self.reads = 0

    def tick(self):
        self.clock += timedelta(minutes=1)
        return self.clock

    def _room(self, voter, day, letters):
        import routes.strands as rt
        others = {k for (k, v, d) in self.rows if v == voter and d == day and k != letters}
        return len(others) < rt.BOARDS_PER_PLAYER_PER_DAY

    def store(self, day, voter, prefix, letters, theme, count, source):
        if not self._room(voter, day, letters):
            return
        row = self.rows.get((letters, voter, day))
        if row:
            row[1], row[2], row[3], row[6], row[7] = theme or None, count, source, self.tick(), prefix
        else:
            self.rows[(letters, voter, day)] = [letters, theme or None, count, source, voter, day, self.tick(),
                                                prefix, None, None, None, None]

    def store_marks(self, day, voter, prefix, letters, marks):
        if not self._room(voter, day, letters):
            return
        row = self.rows.get((letters, voter, day))
        if row:
            row[6], row[7], row[8] = self.tick(), prefix, marks
        else:
            self.rows[(letters, voter, day)] = [letters, None, None, 'loaded', voter, day, self.tick(), prefix,
                                                marks, None, None, None]

    def approve(self, day, letters, theme, count, answers, top, version):
        replaced = [k for k in self.rows if k[1] == 'admin' and k[2] == day and k[0] != letters]
        for k in replaced:
            del self.rows[k]
        row = self.rows.get((letters, 'admin', day))
        if row:
            row[1], row[2], row[6], row[9] = theme or None, count, self.tick(), answers
            row[10], row[11] = row[10] or top, row[11] or version
        else:
            self.rows[(letters, 'admin', day)] = [letters, theme or None, count, 'admin', 'admin', day, self.tick(),
                                                  None, None, answers, top, version]
        return len(replaced)

    def unapprove(self, letters):
        gone = [k for k, row in self.rows.items() if row[0] == letters and row[4] == 'admin']
        for k in gone:
            del self.rows[k]
        return len(gone)

    def remove(self, letters, day):
        gone = [k for k, row in self.rows.items() if row[0] == letters and row[5] == day]
        for k in gone:
            del self.rows[k]
        return len(gone)

    def with_letters(self, letters):
        self.reads += 1
        return [tuple(row) for row in self.rows.values() if row[0] == letters]

    def logged_between(self, first, last):
        self.reads += 1
        keys = {row[0] for row in self.rows.values() if first <= row[5] <= last}
        return [tuple(row) for row in self.rows.values() if row[0] in keys]

    def approved(self, limit):
        rows = [tuple(row) for row in self.rows.values() if row[3] == 'admin']
        return sorted(rows, key=lambda row: row[6], reverse=True)[:limit]

    def mine(self, day=None):
        return [row for row in self.rows.values() if row[3] != 'admin' and (day is None or row[5] == day)]

    def admin_row(self, letters=BOARD, day=DAY):
        return self.rows[(letters, 'admin', day)]


@pytest.fixture
def boards(monkeypatch):
    """The in-memory table, today's boards live, Pacific's date fixed."""
    import routes.strands as rt
    memory = MemoryBoards()
    monkeypatch.setattr(rt, 'store_board', memory.store)
    monkeypatch.setattr(rt, 'store_marks', memory.store_marks)
    monkeypatch.setattr(rt, 'store_approval', memory.approve)
    monkeypatch.setattr(rt, 'remove_approval', memory.unapprove)
    monkeypatch.setattr(rt, 'remove_board', memory.remove)
    monkeypatch.setattr(rt, 'rows_with_letters', memory.with_letters)
    monkeypatch.setattr(rt, 'rows_logged_between', memory.logged_between)
    monkeypatch.setattr(rt, 'approved_rows', memory.approved)
    monkeypatch.setattr(rt, 'STRANDS_BOARDS_LIVE', True)
    monkeypatch.setattr(rt, '_pacific_today', lambda: DAY)
    # Every read is fresh: the memo has a test of its own.
    monkeypatch.setattr(rt, 'BOARDS_CACHE_SECONDS', 0)
    monkeypatch.setattr(rt, 'ANSWERS_CACHE_SECONDS', 0)
    return memory


def _player(n):
    return {'X-Forwarded-For': f'198.51.100.{n}' if isinstance(n, int) else n}


def _iso(day):
    return day.isoformat() if isinstance(day, date) else day


def _log(client, player, letters=BOARD, source='typed', day=DAY, theme='Trees', count=9):
    body = {'action': 'log_board', 'letters': letters, 'source': source, 'played_on': _iso(day),
            'theme': theme, 'count': count}
    resp = client.post('/strands', headers=_player(player), json=body)
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _mark(client, player, marks, letters=BOARD, day=DAY):
    body = {'action': 'marks', 'letters': letters, 'played_on': _iso(day),
            'marks': [{'p': _path_text(p), 'k': k} for p, k in marks]}
    resp = client.post('/strands', headers=_player(player), json=body)
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _todays(client, day=DAY, player=99):
    return client.post('/strands', headers=_player(player),
                       json={'action': 'todays_boards', 'played_on': _iso(day)}).get_json()['boards']


def _served(letters=BOARD, approved=False, theme='Trees', count=9):
    return {'letters': letters, 'theme': theme, 'count': count, 'approved': approved}


def _solve(client, letters=BOARD, marks=(), player=99, theme='Trees', count=None):
    body = {'letters': letters, 'theme': theme, 'count': count,
            'marks': [{'p': _path_text(p), 'k': k} for p, k in marks]}
    resp = client.post('/strands', headers=_player(player), json=body)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()


def _label(result, word):
    return next(a['label'] for a in result['answer'] if a['word'] == word)


def _words(result):
    return {a['word'] for a in result['answer']}


def _approve(client, auth, letters=BOARD, answers=ANSWERS, day=DAY, theme='Trees', count=''):
    data = {'letters': letters, 'played_on': _iso(day), 'theme': theme, 'tab': 'boards',
            'answers': '\n'.join(answers or ()), 'count': count}
    return client.post('/strands_admin/approve_typed_board', headers=auth, data=data)


def _bird_path():
    from functions import strands as st
    return st.paths_of(BOARD, 'BIRD')[0]


# --- a day of players ---------------------------------------------------------------

def test_two_players_with_the_same_board_serve_it(client, boards):
    _log(client, 1)
    assert _todays(client) == []
    _log(client, 2)
    assert _todays(client) == [_served()]


def test_the_theme_and_count_are_what_most_players_typed_and_the_approval_wins(client, boards, monkeypatch):
    _log(client, 1, theme='trees', count=None)
    _log(client, 2, theme='Some trees', count=9)
    _log(client, 3, theme='Trees', count=8)
    _log(client, 4, theme='', count=9)
    # TREES twice (one spelling kept), 9 twice; a blank theme is no vote.
    assert _todays(client) == [_served(theme='trees')]
    _approve(client, _admin_headers(monkeypatch), answers=None, theme='Woods', count='9')
    assert _todays(client) == [_served(approved=True, theme='Woods')]


def test_players_on_one_network_count_once(client, boards):
    _log(client, '2001:db8:1:1::5')
    _log(client, '2001:db8:1:2::9')       # the same /48
    assert _todays(client) == []
    _log(client, 7)
    assert _todays(client) == [_served()]


def test_a_loaded_board_is_never_logged(client, boards):
    for source in ('loaded', 'admin', None):
        resp = client.post('/strands', headers=_player(1), json={'action': 'log_board', 'letters': BOARD,
                                                                 'source': source, 'played_on': '2026-11-20'})
        assert resp.status_code == 400
    assert boards.mine() == []


def test_an_edited_board_back_to_the_offered_one_does_not_vote(client, boards):
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, source='edited')
    assert len(boards.mine()) == 2
    _log(client, 3, letters=OTHER, source='edited')
    assert len(boards.mine()) == 3


def test_one_player_logs_at_most_ten_boards_a_day(client, boards):
    import routes.strands as rt
    for n in range(rt.BOARDS_PER_PLAYER_PER_DAY + 2):
        _log(client, 1, letters=BOARD[:47] + 'ABCDEFGHIJKL'[n])
    assert len(boards.mine()) == rt.BOARDS_PER_PLAYER_PER_DAY


def test_a_relog_replaces_the_players_row(client, boards):
    _log(client, 1)
    _log(client, 1, theme='Forest', count=None)
    [row] = boards.mine()
    assert row[1] == 'Forest' and row[2] is None


def test_letters_come_in_any_layout_and_bad_ones_are_refused(client, boards):
    _log(client, 1, letters='\n'.join(r.lower() for r in ROWS))
    _log(client, 2, letters=' / '.join(ROWS))
    assert _todays(client) == [_served()]
    for bad in (BOARD[:47], BOARD + 'A', BOARD[:47] + '1', 48, None):
        resp = client.post('/strands', headers=_player(3), json={'action': 'log_board', 'letters': bad,
                                                                 'source': 'typed', 'played_on': '2026-11-20'})
        assert resp.status_code == 400, bad
    for count in (3, 13, '9', True, 9.0):
        resp = client.post('/strands', headers=_player(3), json={'action': 'log_board', 'letters': BOARD,
                                                                 'count': count, 'source': 'typed',
                                                                 'played_on': '2026-11-20'})
        assert resp.status_code == 400, count


def test_a_long_or_odd_theme_is_cut_and_cleaned(client, boards):
    import routes.strands as rt
    _log(client, 1, theme='  Deep\tin  the\n woods ' + 'x' * 99)
    [row] = boards.mine()
    assert row[1].startswith('Deep in the woods x') and len(row[1]) == rt.THEME_MAX
    resp = client.post('/strands', headers=_player(2), json={'action': 'log_board', 'letters': BOARD,
                                                             'theme': ['Trees'], 'source': 'typed',
                                                             'played_on': '2026-11-20'})
    assert resp.status_code == 400


def test_boards_go_by_the_players_own_date(client, boards):
    tomorrow = DAY + timedelta(days=1)
    # Players already past midnight (Asia, Oceania) log tomorrow's puzzle.
    _log(client, 1, day=tomorrow)
    _log(client, 2, day=tomorrow)
    assert _todays(client, day=tomorrow) == [_served()]
    assert _todays(client, day=DAY) == []
    # A date no clock on Earth shows is a wrong clock: not logged, nothing served.
    _log(client, 3, letters=OTHER, day=DAY + timedelta(days=2))
    assert len(boards.mine()) == 2
    assert _todays(client, day=DAY - timedelta(days=2)) == []
    resp = client.post('/strands', json={'action': 'log_board', 'letters': BOARD, 'source': 'typed',
                                         'played_on': 'soon'})
    assert resp.status_code == 400


def test_the_dark_launch_logs_but_offers_nothing(client, boards, monkeypatch):
    import routes.strands as rt
    monkeypatch.setattr(rt, 'STRANDS_BOARDS_LIVE', False)
    _log(client, 1)
    _log(client, 2)
    assert len(boards.mine()) == 2 and _todays(client) == []
    _approve(client, _admin_headers(monkeypatch))
    # No answers either, on the public page.
    assert _solve(client)['checked'] is False
    auth = _admin_headers(monkeypatch)
    reply = client.post('/strands_admin/board', headers=auth,
                        json={'action': 'todays_boards', 'played_on': '2026-11-20'})
    assert reply.get_json()['boards'] == [_served(approved=True)]


def test_at_most_three_boards_a_day_approval_first(client, boards, monkeypatch):
    player = 10
    for players, letters in zip((4, 3, 2), (OTHER, THIRD, FOURTH)):
        for _ in range(players):
            player += 1
            _log(client, player, letters=letters)
    assert [b['letters'] for b in _todays(client)] == [OTHER, THIRD, FOURTH]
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
    import routes.strands as rt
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
    import routes.strands as rt
    _log(client, 1)
    _log(client, 2)
    assert _todays(client) == [_served()]

    def down(*_args):
        raise RuntimeError('no database')
    monkeypatch.setattr(rt, 'rows_logged_between', down)
    assert _todays(client) == [_served()]
    # Kept for READ_RETRY_SECONDS: the table is not read on every request.
    monkeypatch.setattr(rt, 'rows_logged_between', boards.logged_between)
    _log(client, 3, letters=OTHER)
    _log(client, 4, letters=OTHER)
    assert _todays(client) == [_served()]


# --- players' marks -------------------------------------------------------------------

MAPLE = (tree_path(0), 'f')
SPANGRAM = (SPANGRAM_PATH, 's')


def test_marks_on_a_loaded_board_never_count_toward_serving_it(client, boards):
    _mark(client, 1, [MAPLE])
    _mark(client, 2, [MAPLE])
    [first, _second] = boards.mine()
    assert first[3] == 'loaded' and json.loads(first[8]) == [['1-2-3-4-5', 'f']]
    assert _todays(client) == []
    # A logged board keeps its source when its marks come in.
    _log(client, 3)
    _mark(client, 3, [MAPLE])
    assert {row[3] for row in boards.mine()} == {'loaded', 'typed'}


def test_every_kind_of_mark_is_kept_by_its_code(client, boards):
    _mark(client, 1, [MAPLE, SPANGRAM, (_bird_path(), 'x')])
    [row] = boards.mine()
    assert [code for _path, code in json.loads(row[8])] == ['f', 's', 'x']


def test_three_networks_confirm_a_word(client, boards):
    for n in (1, 2):
        _mark(client, n, [MAPLE, SPANGRAM])
    assert _label(_solve(client), 'MAPLE') != 'players'
    _mark(client, 3, [MAPLE, SPANGRAM])
    result = _solve(client)
    assert _label(result, 'MAPLE') == 'players' and _label(result, 'WOODLAND') == 'players'
    assert result['answer'][0]['kind'] == 'spangram' and result['checked'] is False
    # The player's own mark still reads as theirs.
    assert _label(_solve(client, marks=[MAPLE]), 'MAPLE') == 'found'


def test_words_players_refuse_are_never_suggested_and_a_tie_settles_nothing(client, boards):
    refused = (tree_path(0), 'x')
    for n in (1, 2, 3):
        _mark(client, n, [refused])
    result = _solve(client)
    assert 'MAPLE' not in _words(result)
    # Its tiles are left to a word the lists don't have.
    assert any(a['kind'] == 'left' and sorted(a['path']) == list(tree_path(0)) for a in result['answer'])
    # The player's own find beats the crowd's refusal.
    assert _label(_solve(client, marks=[MAPLE]), 'MAPLE') == 'found'
    for n in (4, 5, 6):
        _mark(client, n, [MAPLE])
    tied = _solve(client)
    assert 'MAPLE' in _words(tied) and _label(tied, 'MAPLE') != 'players'


def test_a_players_latest_marks_are_the_ones_that_count(client, boards):
    for n in (1, 2, 3):
        _mark(client, n, [MAPLE])
    _mark(client, 3, [])
    assert _label(_solve(client), 'MAPLE') != 'players'


def test_words_players_confirm_must_fit_together(client, boards):
    import routes.strands as rt
    # MAPL + C shares four tiles with MAPLE.
    other = (1, 2, 3, 4, 10)
    for n in (1, 2, 3, 4):
        _mark(client, n, [MAPLE])
    for n in (5, 6, 7):
        _mark(client, n, [(other, 'f')])
    assert rt.crowd_answers(boards.with_letters(BOARD), BOARD)['players'] == [(tree_path(0), False)]


def test_a_network_counts_once_for_a_word_on_two_paths(client, boards):
    from functions import strands as st
    # CEDAR in its row and again lower down; two networks mark both, three
    # refuse it.
    cedars = [(13, 14, 15, 16, 17), (28, 34, 33, 26, 27)]
    assert all(st.word_on(BOARD, p) == 'CEDAR' for p in cedars)
    for n in (1, 2):
        _mark(client, n, [(p, 'f') for p in cedars])
    for n in (3, 4, 5):
        _mark(client, n, [(cedars[0], 'x')])
    import routes.strands as rt
    assert 'cedar' in rt.crowd_answers(boards.with_letters(BOARD), BOARD)['refused']


def test_bad_marks_are_refused(client, boards):
    import routes.strands as rt
    snake = [r * 6 + (c if r % 2 == 0 else 5 - c) for r in range(4) for c in range(6)]
    for marks in ([{'p': '0-2-4-6', 'k': 'f'}],            # tiles not side by side
                  [{'p': '1-2-3', 'k': 'f'}],              # too short
                  [{'p': '1-2-3-2', 'k': 'f'}],            # a tile twice
                  [{'p': '1-2-3-4', 'k': 'r'}],            # no such kind
                  [{'p': _path_text(snake[:rt.MARK_TILES + 1]), 'k': 'f'}],
                  [{'p': '1-2-3-4', 'k': 'f'}] * (rt.MAX_MARKS + 1),
                  'f', [['1-2-3-4', 'f']]):
        resp = client.post('/strands', json={'action': 'marks', 'letters': BOARD, 'played_on': '2026-11-20',
                                             'marks': marks})
        assert resp.status_code == 400, marks
    assert boards.mine() == []


def test_the_longest_marks_and_answers_fit_their_columns(client, boards, monkeypatch):
    """The widths in mysql_tables/strands_boards.sql hold the worst cases."""
    import os

    import routes.strands as rt
    from functions import strands as st
    sql = open(os.path.join(os.path.dirname(__file__), '..', 'mysql_tables', 'strands_boards.sql')).read()

    def width(column):
        return int(re.search(rf'^\s+{column}\s+VARCHAR\((\d+)\)', sql, re.M).group(1))
    snake = [r * 6 + (c if r % 2 == 0 else 5 - c) for r in range(8) for c in range(6)]
    longest = [(tuple(snake[-rt.MARK_TILES:]), 'f')] * rt.MAX_MARKS
    assert len(rt._marks_text(longest)) <= width('marks')
    # Twelve four-letter words over all 48 tiles, a space between each letter.
    placed = [('A B C D', tuple(snake[i:i + 4]), i == 0) for i in range(0, 48, 4)]
    assert len(rt.answer_text(placed)) <= width('answers')
    assert len(rt.clean_theme('x' * 999)) <= width('theme')
    result = {'answer': [{'word': 'A B C D', 'path': snake[i:i + 4], 'kind': 'theme', 'label': 'checked'}
                         for i in range(0, 48, 4)]}
    assert len(json.dumps(st.first_pass(result), separators=(',', ':'))) <= width('solver_top')


# --- James's answers -------------------------------------------------------------------

def test_admin_pages_need_the_password(client, boards):
    for path in ('/strands_admin', '/strands_admin/board'):
        assert client.get(path).status_code == 401
    for path in ('/strands_admin/approve_typed_board', '/strands_admin/unapprove_board',
                 '/strands_admin/remove_board'):
        assert client.post(path).status_code == 401, path


def test_an_approved_answer_is_checked_for_every_player_of_the_board(client, boards, monkeypatch):
    resp = _approve(client, _admin_headers(monkeypatch))
    assert resp.status_code == 302 and 'success=' in resp.headers['Location']
    result = _solve(client, theme='')
    assert result['checked'] is True and result['complete'] is True
    assert all(a['label'] == 'checked' for a in result['answer'])
    assert [a['word'] for a in result['answer']] == ['WOODLAND'] + TREES
    assert result['answer'][0]['path'] == list(SPANGRAM_PATH)
    # James's answer beats what players marked.
    for n in (1, 2, 3):
        _mark(client, n, [((1, 2, 3, 4, 10), 'f')])
    assert all(a['label'] == 'checked' for a in _solve(client)['answer'])


def test_an_approval_keeps_the_solvers_first_pass_from_before_it(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    row = boards.admin_row()
    top = json.loads(row[10])
    assert [item[0] for item in top['answer']][0] == 'WOODLAND' and row[2] == 9
    # Saving the answer again keeps the first pass: it came before any answer.
    _approve(client, auth, theme='Woods')
    row = boards.admin_row()
    assert json.loads(row[10]) == top and row[1] == 'Woods'


def test_a_first_pass_that_fails_never_stops_the_approval(client, boards, monkeypatch):
    import routes.strands as rt

    def broken(*_args, **_kwargs):
        raise RuntimeError('solver broke')
    monkeypatch.setattr(rt.st, 'solve', broken)
    resp = _approve(client, _admin_headers(monkeypatch))
    assert 'success=' in resp.headers['Location']
    row = boards.admin_row()
    assert row[9] and row[10] is None


def test_an_approval_without_answers_serves_the_board_alone(client, boards, monkeypatch):
    resp = _approve(client, _admin_headers(monkeypatch), answers=None, count='7')
    assert 'no+answer+yet' in resp.headers['Location']
    assert _todays(client) == [_served(approved=True, count=7)]
    row = boards.admin_row()
    assert row[9] is None and row[10] is None
    assert _solve(client)['checked'] is False


def test_the_answers_name_the_spangram_or_it_is_found(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    # Unstarred: WOODLAND is the only answer touching two opposite sides.
    _approve(client, auth, answers=['woodland'] + [t.lower() for t in TREES])
    assert json.loads(boards.admin_row()[9])['words'][0] == ['WOODLAND', _path_text(SPANGRAM_PATH), 1]
    # The answers can come in any order, with spaces; the count is theirs.
    _approve(client, auth, answers=TREES[::-1] + ['WOOD LAND *'], count='5')
    assert boards.admin_row()[2] == 9
    # Players see his words as he typed them.
    assert _solve(client)['answer'][0]['word'] == 'WOOD LAND'


def test_one_approval_a_date(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    resp = _approve(client, auth, letters=OTHER, answers=None)
    assert 'in+place+of+your+earlier' in resp.headers['Location']
    assert _todays(client) == [_served(OTHER, approved=True, count=None)]


@pytest.mark.parametrize('change', [
    {'letters': BOARD[:47]},
    {'letters': BOARD[:47] + '1'},
    {'played_on': 'someday'},
    {'answers': '\n'.join(ANSWERS[:-1])},                         # leaves tiles over
    {'answers': '\n'.join(ANSWERS[:-1] + ['HAZEN'])},             # not on the board
    {'answers': '\n'.join(['WOODLAND*', 'MAPLE*'] + TREES[1:])},  # two spangrams
    {'answers': '\n'.join(['WOODLAND'] + TREES[:-1] + ['HAZEL'] * 2)},
    {'answers': '\n'.join(['WOOD-LAND*'] + TREES)},
    {'answers': '', 'count': '3'},
    {'answers': '', 'count': 'nine'},
    {'answers': '', 'count': '\u00b2'},                              # a digit int() can't read
])
def test_a_bad_approval_changes_nothing(client, boards, monkeypatch, change):
    data = {'letters': BOARD, 'played_on': '2026-11-20', 'theme': 'Trees', 'answers': '\n'.join(ANSWERS)}
    data.update(change)
    resp = client.post('/strands_admin/approve_typed_board', headers=_admin_headers(monkeypatch), data=data)
    assert resp.status_code == 302 and 'error=' in resp.headers['Location']
    assert boards.rows == {}


@pytest.mark.parametrize('damaged', [
    'not json', '{"words": 7}', '{"words": [["MAPLE", "1-2-3-4-5", 0]]}',
    json.dumps({'words': [['WOODLAND', '0-6-12-18-24-30-36-42', 0]] + [[t, _path_text(tree_path(r)), 0]
                                                                       for r, t in enumerate(TREES)]}),
])
def test_a_damaged_answer_is_no_answer_and_players_marks_still_count(client, boards, monkeypatch, damaged):
    _approve(client, _admin_headers(monkeypatch))
    boards.admin_row()[9] = damaged
    for n in (1, 2, 3):
        _mark(client, n, [MAPLE])
    result = _solve(client)
    assert result['checked'] is False and _label(result, 'MAPLE') == 'players'


def test_undo_and_remove(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _log(client, 1)
    _approve(client, auth)
    resp = client.post('/strands_admin/unapprove_board', headers=auth, data={'letters': BOARD})
    assert 'success=' in resp.headers['Location'] and _todays(client) == []
    resp = client.post('/strands_admin/unapprove_board', headers=auth, data={'letters': BOARD})
    assert 'error=' in resp.headers['Location']
    _log(client, 2)
    assert _todays(client) == [_served()]
    resp = client.post('/strands_admin/remove_board', headers=auth,
                       data={'letters': BOARD, 'played_on': DAY.isoformat()})
    assert 'success=' in resp.headers['Location'] and boards.rows == {} and _todays(client) == []
    for bad in ({'letters': 'x', 'played_on': '2026-11-20'}, {'letters': BOARD, 'played_on': 'never'},
                {'letters': BOARD.lower(), 'played_on': '2026-11-20'}):
        assert 'error=' in client.post('/strands_admin/remove_board', headers=auth,
                                       data=bad).headers['Location']


# --- boards like the one being typed (match_board) ---------------------------------

def _cells(letters, typed):
    return letters[:typed] + '.' * (48 - typed)


def _match(client, cells, day=DAY):
    resp = client.post('/strands', headers=_player(97),
                       json={'action': 'match_board', 'cells': cells, 'played_on': _iso(day)})
    assert resp.status_code == 200
    return resp.get_json()['boards']


def test_a_past_board_a_letter_off_is_offered_from_two_rows(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth, day=DAY - timedelta(days=9))
    typo = 'X' + BOARD[1:]
    assert _match(client, typo) == [dict(_served(approved=True), day='2026-11-11')]
    # Two rows in is enough; one isn't, nor two rows with three letters off.
    assert len(_match(client, _cells(typo, 12))) == 1
    assert _match(client, _cells(BOARD, 11)) == []
    assert _match(client, _cells('XYZ' + BOARD[3:], 12)) == []
    # The very board is never offered to itself: it has its answers already.
    assert _match(client, BOARD) == []
    assert _solve(client)['checked'] is True


def test_matching_reaches_a_day_ahead_and_the_days_own_boards(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth, day=DAY + timedelta(days=1))
    _approve(client, auth, letters=OTHER, answers=None, day=DAY + timedelta(days=2))
    # A player whose date is already tomorrow can have tomorrow's board;
    # nobody can have the day after's yet.
    assert len(_match(client, _cells(BOARD, 18), day=DAY + timedelta(days=1))) == 1
    assert _match(client, _cells(OTHER, 18)) == []
    # The players' boards for the player's date count too.
    _log(client, 1, letters=THIRD)
    _log(client, 2, letters=THIRD)
    assert _match(client, _cells(THIRD, 24)) == [dict(_served(THIRD), day='2026-11-20')]


def test_matching_needs_cells(client, boards):
    for bad in ({'cells': 'ABC'}, {'cells': BOARD + 'A'}, {'cells': [1, 2, 3]}, {}):
        resp = client.post('/strands', headers=_player(97),
                           json={'action': 'match_board', 'played_on': '2026-11-20', **bad})
        assert resp.status_code == 400, bad
    # A clock that can't be today anywhere matches nothing.
    assert _match(client, _cells(BOARD, 18), day=DAY + timedelta(days=5)) == []


# --- solves -----------------------------------------------------------------------------

def test_a_solve_comes_with_hint_words_and_is_remembered(client, boards, monkeypatch):
    import routes.strands as rt
    result = _solve(client)
    assert {'answer', 'complete', 'count', 'hint_words', 'checked'} <= set(result)
    assert not any(k.startswith('_') for k in result)
    calls = []
    real = rt.st.solve
    monkeypatch.setattr(rt.st, 'solve', lambda *a, **k: calls.append(1) or real(*a, **k))
    assert _solve(client) == result and calls == []
    _solve(client, count=9)
    assert calls == [1]


def test_a_solve_that_waits_too_long_runs_a_short_search(client, boards, monkeypatch):
    import routes.strands as rt
    monkeypatch.setattr(rt, 'SEARCH_WAIT', 0.01)
    seconds = []
    real = rt.st.solve
    monkeypatch.setattr(rt.st, 'solve', lambda *a, **k: seconds.append(k['deadline_s']) or real(*a, **k))
    with rt._search_lock:
        _solve(client)
    assert seconds == [rt.QUICK_SECONDS]
    # Not remembered: the next player gets the full search.
    _solve(client)
    assert seconds == [rt.QUICK_SECONDS, rt.st.DEADLINE_SECONDS]


def test_the_admins_quick_first_pass_never_stands_in_for_a_players_solve(client, boards, monkeypatch):
    import routes.strands as rt
    rt._first_pass(BOARD, 'Trees', None, rt.ADMIN_SOLVE_SECONDS)
    calls = []
    real = rt.st.solve
    monkeypatch.setattr(rt.st, 'solve', lambda *a, **k: calls.append(k['deadline_s']) or real(*a, **k))
    _solve(client)
    assert calls == [rt.st.DEADLINE_SECONDS]


def test_no_hint_words_while_the_offensive_word_list_wont_load(client, boards, monkeypatch):
    import routes.strands as rt
    monkeypatch.setitem(rt._static, 'blocklist', None)
    monkeypatch.setitem(rt._static, 'blocklist_failed_at', 0.0)
    real = rt.ps.load_blocklist

    def missing(_path):
        raise OSError('no file')
    monkeypatch.setattr(rt.ps, 'load_blocklist', missing)
    assert _solve(client)['hint_words'] == []
    # Not remembered: once the list loads, the same solve has its hint words.
    monkeypatch.setattr(rt.ps, 'load_blocklist', real)
    monkeypatch.setattr(rt, 'LOAD_RETRY_SECONDS', 0)
    assert _solve(client)['hint_words']


def test_without_its_data_the_solver_says_so(client, boards, monkeypatch):
    import routes.strands as rt
    monkeypatch.setattr(rt, 'get_lexicon', lambda: None)
    resp = client.post('/strands', json={'letters': BOARD})
    assert resp.status_code == 503 and 'unavailable' in resp.get_json()['error']


def test_bad_solves_are_refused(client, boards):
    for body in ({'letters': BOARD[:40]}, {'letters': BOARD, 'count': 99}, {'letters': BOARD, 'theme': 5},
                 {'letters': BOARD, 'marks': 'f'}, {'action': 'nope'}):
        assert client.post('/strands', json=body).status_code == 400, body


# --- the SQL itself ---------------------------------------------------------------------

# A lock that's free, and a player with no boards yet.
FREE = {'GET_LOCK': (1,), 'RELEASE_LOCK': (1,), 'SELECT COUNT(*)': (0,)}


def test_the_writes_say_what_they_mean(monkeypatch):
    import routes.strands as rt
    db = _ScriptedDB(answers=dict(FREE))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, 'p' * 32, BOARD, 'Trees', 9, 'typed')
    # Counted and inserted under one lock on this voter's rows for the date.
    assert [s.split('(')[0] for s, _ in db.executed] == [
        'SELECT GET_LOCK', 'SELECT COUNT', 'INSERT INTO strands_boards ', 'SELECT RELEASE_LOCK']
    lock = 'strands:' + 'v' * 32 + ':2026-11-20'
    assert db.executed[0][1] == (lock, rt.LOCK_SECONDS) and db.executed[-1][1] == (lock,) and len(lock) <= 64
    [(sql, params)] = db.statements('INSERT INTO strands_boards')
    assert 'AS new ON DUPLICATE KEY UPDATE theme = new.theme, word_count = new.word_count, source = new.source' in sql
    assert params[0] == DAY and params[3] == BOARD and sql.count('%s') == len(params)
    rt.store_marks(DAY, 'v' * 32, 'p' * 32, BOARD, '[]')
    sql, params = db.statements('INSERT INTO strands_boards')[-1]
    assert 'ON DUPLICATE KEY UPDATE marks = new.marks' in sql and 'source = new' not in sql
    assert params[4] == 'loaded' and sql.count('%s') == len(params)
    rt.store_approval(DAY, BOARD, 'Trees', 9, '{"words": []}', '{}', 'abcd1234')
    sql, params = db.statements('INSERT INTO strands_boards')[-1]
    assert params[1] == 'admin' and params[5] == 'admin' and sql.count('%s') == len(params)
    assert 'COALESCE(strands_boards.solver_top, new.solver_top)' in sql
    assert [s.split(' ')[0] for s, _ in db.executed[-5:]] == ['SELECT', 'START', 'DELETE', 'INSERT', 'SELECT']
    # The same lock whichever board is approved, so two can't both go in.
    assert db.executed[-5][1] == ('strands:admin:2026-11-20', rt.LOCK_SECONDS)
    assert db.executed[-3][1] == ('admin', DAY, BOARD)
    failing = _ScriptedDB(answers=dict(FREE), fail='INSERT INTO strands_boards')
    monkeypatch.setattr(rt, 'db_cursor', failing)
    with pytest.raises(RuntimeError):
        rt.store_approval(DAY, BOARD, '', None, None, None, None)
    assert [s.split('(')[0] for s, _ in failing.executed[-2:]] == ['ROLLBACK', 'SELECT RELEASE_LOCK']
    assert failing.commits == 0
    monkeypatch.setattr(rt, 'db_cursor', db)
    assert rt.remove_approval(BOARD) == 1
    assert db.statements('DELETE FROM strands_boards WHERE letters = %s AND voter_hash = %s')
    assert rt.remove_board(BOARD, DAY) == 1
    rt.rows_logged_between(DAY, DAY)
    assert db.statements('WHERE letters IN (SELECT letters FROM strands_boards WHERE played_on BETWEEN')
    rt.approved_rows(5)
    [(sql, params)] = db.statements('WHERE source = %s ORDER BY')
    assert params == ('admin', 5) and 'ORDER BY updated_at DESC LIMIT %s' in sql


@pytest.mark.parametrize('answer', [(0,), (None,), None])
def test_a_write_that_cannot_get_its_lock_writes_nothing(client, capsys, monkeypatch, answer):
    import routes.strands as rt
    from monitoring import alerts
    alerts.reset_throttle()
    db = _ScriptedDB(answers=dict(FREE, GET_LOCK=answer))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, None, BOARD, '', None, 'typed')
    assert 'strands_board_log_failed' in ''.join(capsys.readouterr())
    resp = _approve(client, _admin_headers(monkeypatch))
    assert 'Database+error' in resp.headers['Location']
    assert {s.split('(')[0] for s, _ in db.executed if 'GET_LOCK' in s or 'INSERT' in s} == {'SELECT GET_LOCK'}
    assert db.commits == 0


def test_a_player_over_the_daily_limit_logs_nothing(monkeypatch):
    import routes.strands as rt
    db = _ScriptedDB(answers=dict(FREE, **{'SELECT COUNT(*)': (rt.BOARDS_PER_PLAYER_PER_DAY,)}))
    monkeypatch.setattr(rt, 'db_cursor', db)
    rt.store_board(DAY, 'v' * 32, None, BOARD, '', None, 'typed')
    rt.store_marks(DAY, 'v' * 32, None, BOARD, '[]')
    assert not db.statements('INSERT INTO strands_boards')
    # Let go of all the same.
    assert db.executed[-1][0].startswith('SELECT RELEASE_LOCK')


def test_a_failed_log_or_read_alerts_and_the_solver_carries_on(client, capsys, monkeypatch):
    import routes.strands as rt
    from monitoring import alerts
    # DAY is fixed, so pin "today" to it; on the real clock a date more than a day away is ignored.
    monkeypatch.setattr(rt, '_pacific_today', lambda: DAY)
    alerts.reset_throttle()
    _log(client, 1)
    _mark(client, 1, [MAPLE])
    assert _todays(client) == []
    assert 'MAPLE' in _words(_solve(client))
    out = capsys.readouterr().out
    assert 'check=strands_board_log_failed' in out and 'check=strands_board_read_failed' in out


# --- the admin pages ------------------------------------------------------------------

def _preload(html):
    return json.loads(html.split('const PRELOAD = ', 1)[1].split(';\n', 1)[0])


def test_a_players_earlier_tries_fold_away(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    typo = 'X' + BOARD[1:]
    # Player 1 fixed a typo; player 2's only board is another one entirely.
    _log(client, 1, letters=typo)
    _log(client, 1)
    _log(client, 2, letters=OTHER)
    html = client.get('/strands_admin', headers=auth).get_data(as_text=True)
    fold = html.index('<details class="earlier-tries">')
    assert '1 earlier try:' in html and html.count('<details class="earlier-tries">') == 1
    assert html.index(f'letters={BOARD}&') < fold and html.index(f'letters={OTHER}&') < fold
    assert html.index(f'letters={typo}&') > fold
    assert len(boards.rows) == 3


def test_the_admin_page_shows_each_date_and_why(client, boards, monkeypatch):
    from functions import strands as st
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, letters=OTHER)
    _log(client, 4, letters=THIRD, day=DAY + timedelta(days=1))
    _mark(client, 5, [MAPLE])
    _mark(client, 6, [(_bird_path(), 'x')])
    html = client.get('/strands_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert '2026-11-21' in html and st.puzzle_label(DAY) in html
    assert 'Served' in html and 'needs 1 more player' in html
    assert f'/strands_admin/board?letters={BOARD}&amp;day=2026-11-20' in html
    assert 'Trees <span class="label">of 9</span>' in html
    # The solver's prediction, and the players' marks.
    assert 'WOODLAND <span class="label">spangram</span>' in html
    assert 'MAPLE: <span class="right">1</span>' in html and 'BIRD: <span class="right">0</span>' in html


def test_the_accuracy_tab_scores_the_first_pass_before_each_answer(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _approve(client, auth)
    html = client.get('/strands_admin?tab=accuracy', headers=auth).get_data(as_text=True)
    assert 'Theme words:</strong>' in html and 'Whole boards:</strong>' in html and 'WOODLAND *' in html
    import routes.strands as rt
    assert f'solver {rt.solver_version()}' in html
    # A first pass that stands out, to see what the tab scores: one tree on
    # the wrong squares, and the spangram left as letters it can't name.
    standout = {'answer': [[None, '-'.join(map(str, SPANGRAM_PATH)), 's', 'guess'],
                           ['MAPLE', '5-4-3-2-1', 't', 'sure']]
                + [[t, '-'.join(map(str, tree_path(r))), 't', 'likely'] for r, t in enumerate(TREES) if r]}
    boards.admin_row()[10] = json.dumps(standout)
    html = client.get('/strands_admin?tab=accuracy', headers=auth).get_data(as_text=True)
    assert 'Theme words:</strong> 8 / 9 right' in html and 'Spangram:</strong> 1 / 1' in html
    assert 'Whole boards:</strong> 0 / 1' in html and 'Sure: 0 / 1' in html and 'Likely: 7 / 7' in html
    assert '<span class="wrong">MAPLE</span>' in html and '(letters left over)' in html


def test_only_a_boards_first_answer_keeps_a_first_pass(client, boards, monkeypatch):
    import routes.strands as rt
    auth = _admin_headers(monkeypatch)
    old = DAY - timedelta(days=rt.ACCURACY_DAYS + 10)
    _approve(client, auth, day=old)
    assert boards.admin_row(day=old)[10]
    # Answered again for a later date: the solver has seen an answer by
    # then, so that approval keeps no first pass of its own.
    _approve(client, auth, day=DAY)
    assert boards.admin_row()[10] is None
    html = client.get('/strands_admin?tab=accuracy', headers=auth).get_data(as_text=True)
    assert 'Whole boards:</strong>' in html
    # Without that first answer, there is nothing fair to score.
    client.post('/strands_admin/remove_board', headers=auth, data={'letters': BOARD, 'played_on': old.isoformat()})
    html = client.get('/strands_admin?tab=accuracy', headers=auth).get_data(as_text=True)
    assert 'not kept' in html and 'Theme words:</strong>' not in html


def test_the_board_entry_page_opens_a_board_and_never_logs_or_marks(client, boards, monkeypatch):
    auth = _admin_headers(monkeypatch)
    _log(client, 1, theme='Woods', count=9)
    html = client.get(f'/strands_admin/board?letters={BOARD}&day=2026-11-20', headers=auth).get_data(as_text=True)
    preload = _preload(html)
    assert preload['letters'] == BOARD and preload['theme'] == 'Woods' and preload['count'] == 9
    assert preload['answers'] == [] and 'the board from' in preload['note']
    assert 'value="2026-11-20"' in html and 'Approve' in html
    assert 'Frequently Asked Questions' not in html and 'More daily puzzle solvers' not in html
    for body in ({'action': 'log_board', 'letters': BOARD, 'source': 'typed', 'played_on': '2026-11-20'},
                 {'action': 'marks', 'letters': BOARD, 'marks': [], 'played_on': '2026-11-20'},
                 {'action': 'match_board', 'cells': BOARD, 'played_on': '2026-11-20'}):
        assert client.post('/strands_admin/board', headers=auth, json=body).status_code == 400
    assert len(boards.mine()) == 1
    assert client.post('/strands_admin/board', headers=auth, json={'letters': BOARD}).status_code == 200
    # Once answered, it opens with James's own answer.
    _approve(client, auth)
    preload = _preload(client.get(f'/strands_admin/board?letters={BOARD}', headers=auth).get_data(as_text=True))
    assert preload['answers'] == ['WOODLAND*'] + TREES and 'your answer' in preload['note']
    assert 'Not a board' in client.get('/strands_admin/board?letters=nope', headers=auth).get_data(as_text=True)
    missing = client.get(f'/strands_admin/board?letters={THIRD}', headers=auth).get_data(as_text=True)
    assert 'No board has those letters' in missing


def test_the_editor_starts_from_the_words_players_confirmed(client, boards, monkeypatch):
    for n in (1, 2, 3):
        _mark(client, n, [MAPLE, SPANGRAM])
    html = client.get(f'/strands_admin/board?letters={BOARD}', headers=_admin_headers(monkeypatch))
    preload = _preload(html.get_data(as_text=True))
    assert preload['answers'] == ['WOODLAND*', 'MAPLE'] and 'players confirmed' in preload['note']


def test_the_board_entry_page_has_the_paste_box_and_players_dont(client, boards, monkeypatch):
    """James pastes a whole board and taps Fill the board
    (templates/_paste_board.html); the public page has none of it."""
    html = client.get('/strands_admin/board', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    for hook in ('id="str-paste-text"', 'id="str-paste-fill"', '>Fill the board</button>', '.jj-paste .jj-paste-text',
                 'function boardFromText(', "wirePaste('str', boardFromText", 'function pasteDay(',
                 'name="answers"', 'action="/strands_admin/approve_typed_board"'):
        assert hook in html, f"the board entry lost {hook}"
    html = client.get('/strands').get_data(as_text=True)
    for hook in ('str-paste-board', 'str-paste-text', 'jj-paste', 'wirePaste', 'pasteDay', 'boardFromText',
                 'approve_typed_board'):
        assert hook not in html, f"players got {hook}"


# --- today's board in the page as it arrives ------------------------------------------

def _first_paint(html):
    """The boards the page arrived with, by date, which its offer script
    draws at once for the player's own."""
    return json.loads(re.search(r'const FIRST_BOARDS = (.*?);\n', html).group(1))


def test_the_page_arrives_with_the_boards_its_last_lookups_found(client, boards, monkeypatch):
    # An offer drawn after the page paints pushes the board down (a layout
    # shift), so the page carries each nearby date's boards as the memo last
    # had them, and loading it never reads the table.
    import routes.strands as rt
    monkeypatch.setattr(rt, '_boards_cache', {})
    _log(client, 1)
    _log(client, 2)
    assert _first_paint(client.get('/strands').get_data(as_text=True)) is None
    assert _todays(client) == [_served()]
    assert _todays(client, day=DAY + timedelta(days=1)) == []

    # Counted, not just raised: _boards_for would catch the error and serve
    # its memo, so a read could pass unseen.
    reads = []

    def no_reads(*args):
        reads.append(args)
        raise AssertionError('the page read the boards table')
    monkeypatch.setattr(rt, 'rows_logged_between', no_reads)
    assert _first_paint(client.get('/strands').get_data(as_text=True)) == {DAY.isoformat(): [_served()]}
    rt._forget_boards()
    assert _first_paint(client.get('/strands').get_data(as_text=True)) is None
    assert reads == []


def test_todays_board_and_its_number_are_in_the_html_but_never_its_answer(client, boards, monkeypatch):
    # Search engines read the HTML: Pacific today's board, with the puzzle's
    # number, date and theme, is in it as the server sends it. The answer
    # stays behind a tap.
    import routes.strands as rt
    from functions import strands as st
    auth = _admin_headers(monkeypatch)
    html = client.get('/strands').get_data(as_text=True)
    assert not re.search(r'Strands #\d', html)
    _approve(client, auth)
    _todays(client)
    html = client.get('/strands').get_data(as_text=True)
    offer = html[html.index('id="str-shared"'):html.index('</div>', html.index('id="str-shared-picks"'))]
    assert st.puzzle_label(DAY) in offer and 'hidden' not in offer.split('>', 1)[0]
    assert ''.join(re.findall(r'<span>([A-Z])</span>', offer)) == BOARD and 'Trees' in offer
    # WOODLAND runs down a column, so it's in the HTML only if the answer is.
    assert 'WOODLAND' not in html
    # Only Pacific today's: tomorrow's boards go in the script's data alone.
    monkeypatch.setattr(rt, '_pacific_today', lambda: DAY - timedelta(days=1))
    html = client.get('/strands').get_data(as_text=True)
    assert not re.search(r'Strands #\d', html)
    assert _first_paint(html) == {DAY.isoformat(): [_served(approved=True)]}
