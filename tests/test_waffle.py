"""Waffle's solver (functions/waffle.py) and its page (routes/waffle.py,
templates/waffle.html).

Every board here is made up: six common words that cross, scrambled by a
script, never a real puzzle's. Nothing here reaches a database
(conftest.no_waffle_db); tests/test_waffle_boards.py covers today's boards,
marks and the admin pages.
"""

import json
import random
import re
from collections import deque
from datetime import date, datetime, timezone

import pytest

from functions import waffle as wf

# SMILE AWARD FIELD across, STAFF IMAGE ENDED down.
GRID = 'SMILETMNAWARDFGEFIELD'
# A starting board for it: exactly 10 swaps away, corners and centre green.
BOARD = 'SLDMEREWNAATEMILFGFID'
COLORS = 'gyxygxyxxygxyxyxgxxyg'
# STUDY OLDER MARKS across, STORM UNDER YARDS down, and a board for it.
OTHER_GRID = 'STUDYTNAOLDERREDMARKS'
OTHER = 'SROLYEANUTDRTEKAMDDRS'
OTHER_COLORS = 'gxxxgxxxxxgyxxxygxxyg'
# A starting board three grids fit, every one 10 swaps away.
AMBIG = 'HREARERRDETIUAAMYODES'
AMBIG_COLORS = 'gxyxgxyxyygxxyxxgxyxg'
AMBIG_GRIDS = ['HUMORAEIRATEDREEYARDS', 'HUMORAIERATEDREEYARDS', 'HOMERAUIRATEDREEYARDS']


@pytest.fixture(scope='module')
def lex():
    import routes.waffle as rt
    lexicon = rt.get_lexicon()
    assert lexicon is not None
    return lexicon


def _scramble(rng, grid, moves):
    """The grid after `moves` random swaps of tiles that aren't corners or
    the centre."""
    board = grid
    tiles = [t for t in range(wf.SIZE) if t not in (0, 4, 10, 16, 20)]
    for _ in range(moves):
        i, j = rng.sample(tiles, 2)
        board = wf.apply_swap(board, i, j)
    return board


# --- the words ---------------------------------------------------------------------

def test_the_solver_knows_newer_words_neither_list_has(lex):
    assert wf.NEWER_WORDS and all(len(w) == 5 and w.isalpha() and w.islower() for w in wf.NEWER_WORDS)
    assert 'WIKIS' in lex.info and lex.zipf('WIKIS') == wf.NEWER_WORDS['wikis'] > 0


# --- the board and its colors ------------------------------------------------------

def test_the_made_up_boards_are_what_they_say():
    assert wf.words_of(GRID) == ['SMILE', 'AWARD', 'FIELD', 'STAFF', 'IMAGE', 'ENDED']
    for board, grid, colors in ((BOARD, GRID, COLORS), (OTHER, OTHER_GRID, OTHER_COLORS)):
        assert wf.min_swaps(board, grid) == wf.START_SWAPS and wf.is_starting_board(board, grid)
        for variant in wf.VARIANTS:
            assert wf.color_board(board, grid, variant) == colors


def test_puzzle_numbers():
    assert wf.puzzle_number(wf.PUZZLE_ZERO) == 1
    assert wf.puzzle_number(date(2026, 12, 20)) == 1794


@pytest.mark.parametrize('letters, colors', [
    (BOARD[:-1], COLORS), (BOARD, COLORS[:-1]), (BOARD[:-1] + '1', COLORS), (BOARD, COLORS[:-1] + 'b'),
    (None, COLORS), (BOARD, 7), ('', ''),
])
def test_bad_boards_are_refused(letters, colors):
    with pytest.raises(wf.BoardError):
        wf.parse_board(letters, colors)


def test_a_board_is_cleaned_and_keyed():
    assert wf.parse_board(' ' + BOARD.lower(), COLORS.upper() + ' ') == (BOARD, COLORS)
    key = wf.board_key(BOARD, COLORS)
    assert len(key) == 42 and wf.split_key(key) == (BOARD, COLORS)
    with pytest.raises(wf.BoardError):
        wf.split_key(key[:-1])


def test_the_true_grid_always_fits_its_colors_whatever_the_rule_for_repeats():
    # The game doesn't say how it colors repeated letters, so the filter
    # must keep the answer under each way the solver knows.
    rng = random.Random(4)
    for grid in (GRID, OTHER_GRID, *AMBIG_GRIDS):
        for _ in range(200):
            board = _scramble(rng, grid, rng.randint(1, 12))
            for variant in wf.VARIANTS:
                assert wf.colors_ok(board, wf.color_board(board, grid, variant), grid), (board, variant)


def test_a_grid_that_breaks_the_colors_is_refused():
    assert not wf.colors_ok(BOARD, COLORS, OTHER_GRID)
    # A green tile must keep its letter; a grey one can't be needed.
    flipped = 'x' + COLORS[1:]
    assert not wf.colors_ok(BOARD, flipped, GRID)
    assert not wf.colors_ok(BOARD, COLORS, GRID[::-1])


# --- the fewest swaps ----------------------------------------------------------------

def _brute_min_swaps(board, grid):
    seen, queue = {board: 0}, deque([board])
    while queue:
        now = queue.popleft()
        if now == grid:
            return seen[now]
        for i in range(len(now)):
            if now[i] == grid[i]:
                continue
            for j in range(i + 1, len(now)):
                nxt = wf.apply_swap(now, i, j)
                if nxt not in seen:
                    seen[nxt] = seen[now] + 1
                    queue.append(nxt)
    return None


def test_the_fewest_swaps_are_exact_even_with_repeated_letters():
    rng = random.Random(8)
    for _ in range(300):
        grid = ''.join(rng.choice('AAB' if rng.random() < 0.5 else 'ABCC') for _ in range(rng.randint(3, 7)))
        board = ''.join(rng.sample(grid, len(grid)))
        assert wf.min_swaps(board, grid) == _brute_min_swaps(board, grid), (board, grid)


def test_the_swap_plan_reaches_the_grid_in_the_fewest_swaps():
    rng = random.Random(2)
    for grid in (GRID, OTHER_GRID, *AMBIG_GRIDS):
        for _ in range(100):
            board = _scramble(rng, grid, rng.randint(1, 14))
            plan = wf.swap_plan(board, grid)
            assert len(plan) == wf.min_swaps(board, grid)
            now = board
            for i, j in plan:
                right = sum(a == b for a, b in zip(now, grid))
                now = wf.apply_swap(now, i, j)
                # Every swap puts at least one tile right.
                assert sum(a == b for a, b in zip(now, grid)) > right
            assert now == grid


def test_swaps_that_fix_two_tiles_come_first():
    board = wf.apply_swap(wf.apply_swap(wf.apply_swap(GRID, 1, 13), 2, 7), 7, 9)
    plan = wf.swap_plan(board, GRID)
    assert sorted(plan[0]) == [1, 13] and len(plan) == 3


def test_a_board_and_a_grid_with_different_letters_have_no_swaps():
    with pytest.raises(ValueError):
        wf.min_swaps(BOARD, OTHER_GRID)


# --- solving -------------------------------------------------------------------------

@pytest.mark.parametrize('start', [False, True])
def test_a_starting_board_solves_to_its_grid_in_ten_swaps(lex, start):
    result = wf.solve(lex, BOARD, COLORS, start=start)
    assert result['status'] == 'ok' and result['found'] == 1
    [top] = result['grids']
    assert top['letters'] == GRID and len(top['swaps']) == wf.START_SWAPS and top['exact']


def test_a_board_partway_through_a_game_solves_from_there(lex):
    plan = wf.swap_plan(BOARD, GRID)
    board = BOARD
    for i, j in plan[:4]:
        board = wf.apply_swap(board, i, j)
    colors = wf.color_board(board, GRID)
    top = wf.solve(lex, board, colors)['grids'][0]
    assert top['letters'] == GRID and len(top['swaps']) == 6


def test_every_grid_that_fits_is_offered_best_first(lex):
    result = wf.solve(lex, AMBIG, AMBIG_COLORS, start=True)
    assert [g['letters'] for g in result['grids']][:3] == AMBIG_GRIDS


def test_colors_nothing_fits_and_a_search_too_long_say_so(lex):
    assert wf.solve(lex, 'QXZJQ' + BOARD[5:], 'ggggg' + COLORS[5:]) == {'status': 'none', 'grids': [], 'found': 0}
    assert wf.solve(lex, AMBIG, AMBIG_COLORS, nodes=3) == {'status': 'too_many', 'grids': [], 'found': None}


# --- the game's day ------------------------------------------------------------------

def _at(*args):
    return datetime(*args, tzinfo=timezone.utc)


@pytest.mark.parametrize('now, local, days', [
    # Midday UTC in winter: one day for everyone on it.
    (_at(2026, 12, 20, 12), None, ['2026-12-20']),
    (_at(2026, 12, 20, 12), date(2026, 12, 20), ['2026-12-20']),
    # 5 PM Pacific: the new puzzle is out by default, the old one for a
    # player on their own midnight.
    (_at(2026, 12, 21, 1), date(2026, 12, 20), ['2026-12-20', '2026-12-21']),
    # Tokyo's morning is still the UTC day before.
    (_at(2026, 12, 20, 23, 30), date(2026, 12, 21), ['2026-12-20', '2026-12-21']),
    # British summer time: London's date runs an hour ahead of UTC's.
    (_at(2027, 6, 20, 23, 30), None, ['2027-06-20', '2027-06-21']),
    # A clock no place on Earth shows is left out.
    (_at(2026, 12, 20, 12), date(2026, 12, 25), ['2026-12-20']),
    (_at(2026, 12, 20, 12), date(2026, 12, 18), ['2026-12-20']),
])
def test_the_days_a_player_could_be_on(now, local, days):
    assert [d.isoformat() for d in wf.candidate_days(now, local)] == days


D1, D2 = date(2026, 12, 20), date(2026, 12, 21)


def test_each_day_gets_one_board_and_each_board_one_day():
    # Yesterday's board, logged all day by players who could only be on
    # yesterday, and in the US evening by players on their own midnight,
    # can't take today from today's.
    counts = {('A', D1): (6, 4), ('A', D2): (2, 0), ('B', D1): (2, 0), ('B', D2): (2, 0)}
    assert wf.assign_days(counts, {}) == {D1: ('A', 6, False), D2: ('B', 2, False)}
    # One network isn't enough.
    assert wf.assign_days({('A', D1): (1, 1)}, {}) == {}
    # A tie goes to the board more players could only have been on.
    counts = {('A', D2): (3, 1), ('C', D2): (3, 2)}
    assert wf.assign_days(counts, {})[D2][0] == 'C'


def test_an_approval_takes_its_day_first():
    counts = {('A', D1): (6, 4), ('B', D1): (2, 2)}
    assert wf.assign_days(counts, {D1: 'B'}) == {D1: ('B', 2, True)}
    assert wf.assign_days(counts, {D2: 'A'}) == {D2: ('A', 0, True), D1: ('B', 2, False)}


# --- the page ----------------------------------------------------------------------------

def test_the_page_says_what_it_is(client):
    html = client.get('/waffle').get_data(as_text=True)
    assert 'id="waf-data-ok"' in html and 'Not affiliated with or endorsed by Waffle' in html
    assert 'href="https://wafflegame.net/daily"' in html and 'Beta' in html
    assert '<link rel="canonical" href="https://www.jamesapplewhite.com/waffle">' in html


def test_the_faq_markup_matches_the_visible_faq(client):
    html = client.get('/waffle').get_data(as_text=True)
    blocks = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]
    faq = next(b for b in blocks if b.get('@type') == 'FAQPage')
    visible = re.findall(r'<p class="waf-faq-q">(.*?)</p>', html)
    assert [q['name'] for q in faq['mainEntity']] == [q.replace('&#39;', "'") for q in visible]
    assert any('midnight GMT' in q['acceptedAnswer']['text'] for q in faq['mainEntity'])


def test_the_page_never_tells_players_how_the_crowd_works_or_where_admin_is(client):
    import routes.waffle as rt
    html = client.get('/waffle').get_data(as_text=True)
    assert '/waffle_admin' not in html and 'approve_typed_board' not in html and 'wirePaste' not in html
    for n in (rt.SERVE_NETWORKS, rt.CONFIRM_NETWORKS):
        assert not re.search(rf'\b{n} (players|networks|people)', html)
    assert not re.search(r'hurry|faster|speed bonus', html, re.I)


def test_the_pages_puzzle_numbers_match_the_servers(client):
    html = client.get('/waffle').get_data(as_text=True)
    assert f'const WAF_PUZZLE_ZERO = "{wf.PUZZLE_ZERO.isoformat()}";' in html


def test_a_solve_comes_back_with_the_grid_and_swaps(client):
    resp = client.post('/waffle', json={'letters': BOARD, 'colors': COLORS})
    assert resp.status_code == 200
    data = resp.get_json()
    assert data['status'] == 'ok' and data['start'] is True
    [top] = data['grids']
    assert top['letters'] == GRID and top['words'][0] == 'SMILE' and len(top['swaps']) == 10
    assert top['checked'] is False and set(top) == {'letters', 'words', 'swaps', 'checked'}


def test_a_board_partway_through_is_not_a_starting_board(client):
    board = wf.apply_swap(BOARD, *wf.swap_plan(BOARD, GRID)[0])
    data = client.post('/waffle', json={'letters': board, 'colors': wf.color_board(board, GRID)}).get_json()
    assert data['start'] is False and len(data['grids'][0]['swaps']) == 9


@pytest.mark.parametrize('body', [
    {'letters': BOARD}, {'letters': BOARD[:20], 'colors': COLORS}, {'letters': BOARD, 'colors': 'q' * 21},
    {'letters': 21, 'colors': COLORS}, {'action': 'dance'},
    {'action': 'marks', 'letters': BOARD, 'colors': COLORS, 'marks': ['NOTAGRID']},
    {'action': 'marks', 'letters': BOARD, 'colors': COLORS, 'marks': [GRID] * 11},
    {'action': 'log_board', 'letters': BOARD, 'colors': COLORS, 'source': 'loaded'},
    {'action': 'todays_boards', 'played_on': 'soon'},
])
def test_bad_requests_are_refused(client, body):
    assert client.post('/waffle', json=body).status_code == 400


def test_without_its_words_the_solver_says_so(client, monkeypatch):
    import routes.waffle as rt
    monkeypatch.setattr(rt, 'get_lexicon', lambda: None)
    html = client.get('/waffle').get_data(as_text=True)
    assert 'id="waf-data-ok"' not in html and 'The solver is unavailable right now' in html
    assert client.post('/waffle', json={'letters': BOARD, 'colors': COLORS}).status_code == 503
