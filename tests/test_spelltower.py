"""The SpellTower solver (functions/spelltower.py): reading boards, what a
word clears and scores, finding every word against a plain search, the route
search against trying everything, and what the page gets. Every board here is
made up, and the words are a short list of plain dictionary words, never a
real puzzle's."""

import random
import tracemalloc

import numpy as np
import pytest

from functions import spelltower as st

# Plain words over a few letters, with J and X for the row tiles.
WORDS = set("""
ant art ate ear eat eon era ion its net nit nor not oar oat one ore rat rot sat sea set sin sir sit
son sot tan tar tea ten tie tin tit toe ton too tor jar jet jot tax axe sax six sex
anti ants arts east eats iron near neat nest nets nine none nose note oars oats ones rain rant rate
rats rent rest riot rise rite roan root rose rota rote rots sane sate seat sent sire site snit snot
arise aster irate noise notes onset raise ratio reins resin rinse riots roast rotes saint satin
stain stair stare stern stone store tease tenor tents terse tines tires toast tones train treat trite
""".split())
COMMON = dict.fromkeys(WORDS, 5.0)
LEX = st.Lexicon.build(WORDS, COMMON)


def tower(*rows):
    """A board from its bottom rows, filled out to the full grid."""
    rows = [r.ljust(st.WIDTH, st.EMPTY) for r in rows]
    return st.parse_board([st.EMPTY * st.WIDTH] * (st.HEIGHT - len(rows)) + rows)


def shown(board):
    """The rows that aren't empty, without the empty columns on the right."""
    return [r.rstrip(st.EMPTY) for r in st.board_rows(board) if r.strip(st.EMPTY)]


def cells(*pairs):
    """[row, column] cells counted from the bottom row (0) up."""
    return [[st.HEIGHT - 1 - up, x] for up, x in pairs]


BOTTOM = lambda n, start=0: cells(*[(0, x) for x in range(start, start + n)])      # noqa: E731


##### reading boards #####

def test_a_board_reads_and_writes_the_same_rows():
    rows = ['.........'] * 11 + ['a_.......', 'BcQ......']
    board = st.parse_board(rows)
    assert st.board_rows(board) == rows and st.board_text(board) == '/'.join(rows)
    assert st.tiles_left(board) == 5


def test_a_row_tile_never_keeps_a_star():
    assert shown(tower('jqxz')) == ['JQXZ']


@pytest.mark.parametrize('rows, why', [
    (['.........'] * 12, '13 rows'),
    ('.........', '13 rows'),
    (None, '13 rows'),
    (['.........'] * 12 + ['ABC'], 'row 13 needs 9'),
    (['.........'] * 12 + [5], 'row 13 needs 9'),
    (['.........'] * 12 + ['ABC1.....'], 'row 13 needs letters'),
    (['.........'] * 12 + ['ABCÉ.....'], 'row 13 needs letters'),
    (['.........'] * 11 + ['A........', '.B.......'], 'row 13, column 1 is empty under a tile'),
])
def test_bad_boards(rows, why):
    with pytest.raises(st.BoardError, match=why):
        st.parse_board(rows)


def test_is_start():
    full = ['ABCDEFGHI'] * 12
    assert st.is_start(st.parse_board(full + ['ABCD_FgHI']))
    assert not st.is_start(st.parse_board(['.BCDEFGHI'] + full))


##### the word list #####

def test_the_word_list_keeps_what_the_game_could_take():
    lex = st.Lexicon.build(['at', 'cat', 'Cats', 'it-s', float('nan'), 'cat', 'cater', 'x' * 21, 'été'], {'cat': 5.0})
    assert len(lex) == 2 and 'cat' in lex and 'cater' in lex
    for word in ('at', 'cats', 'cate', 'ca', '', 'x' * 21, 5, None, 'CAT', 'été'):
        assert word not in lex
    assert len(st.Lexicon.build([])) == 0


def test_the_word_list_reads_the_same_from_a_file(tmp_path):
    lex = LEX.on_disk(tmp_path / 'list')
    assert len(lex) == len(WORDS) and all(w in lex for w in WORDS)
    assert np.array_equal(lex.mask, LEX.mask) and np.array_equal(lex.first, LEX.first)


##### what a word clears and scores #####

def test_four_tiles_clear_only_themselves():
    word, points, board = st.play(tower('KLMNOP', 'ABCDEF'), BOTTOM(4))
    # A 1, B 4, C 4, D 3, times 4 letters.
    assert (word, points) == ('abcd', 12 * 4)
    assert shown(board) == ['....OP', 'KLMNEF']


def test_five_tiles_clear_up_down_left_right_not_diagonal():
    word, points, board = st.play(tower('KLMNOP', 'ABCDEF'), BOTTOM(5))
    # K L M N O above and F beside go too; P, only diagonal to E, stays.
    assert word == 'abcde' and points == (13 + 6 + 2 + 4 + 2 + 1 + 5) * 5
    assert shown(board) == ['.....P']


def test_a_short_word_clears_the_blanks_beside_it():
    # The blank over B and the one beside C go; the one diagonal to C stays.
    _word, points, board = st.play(tower('K_M_', 'ABC_'), BOTTOM(3))
    assert points == 9 * 3
    assert shown(board) == ['K.M_']


def test_a_row_tile_clears_the_row_it_is_in_now():
    board = tower('ABCDEF', 'GHJKLM', 'NOPRST')
    _word, points, left = st.play(board, cells((1, 1), (1, 2), (1, 3)))
    assert points == sum(st.LETTER_VALUES[ch] for ch in 'GHJKLM') * 3
    assert shown(left) == ['ABCDEF', 'NOPRST']


def test_a_row_tile_cleared_as_a_neighbour_does_nothing_more():
    # The five along the bottom clear J above P, but not J's row: M stays.
    left = st.play(tower('GHKJLM', 'NOPRST'), BOTTOM(5))[2]
    assert shown(left) == ['.....M']


def test_a_star_multiplies_only_in_the_word():
    plain = st.play(tower('ABCDE'), BOTTOM(3))[1]
    assert st.play(tower('AbCDE'), BOTTOM(3))[1] == plain * 2
    assert st.play(tower('abCDE'), BOTTOM(3))[1] == plain * 3
    # A star cleared beside the word is worth its letter only.
    assert st.play(tower('ABCDEf'), BOTTOM(5))[1] == st.play(tower('ABCDEF'), BOTTOM(5))[1]


def test_an_emptied_column_stays_empty():
    left = st.play(tower('.A...', '.B...', 'DCE..'), cells((2, 1), (1, 1), (0, 1)))[2]
    assert shown(left) == ['D.E']


def test_the_end_bonus():
    assert st.end_bonus(tower('A', 'B', 'C')) == 0
    assert st.end_bonus(tower('A', '_')) == st.CLEAR_BONUS
    assert st.end_bonus(tower('')) == 2 * st.CLEAR_BONUS


@pytest.mark.parametrize('path, why', [
    (BOTTOM(2), '3 or more'),
    (BOTTOM(2) + BOTTOM(1), 'once'),
    (cells((0, 0), (0, 2), (0, 3)), 'touch'),
    (BOTTOM(2) + [[99, 9]], 'not on the board'),
    (BOTTOM(2) + [[-1, 2]], 'not on the board'),
    (BOTTOM(2) + [[True, 2]], 'row, column'),
    (BOTTOM(2) + [[12, 2.0]], 'row, column'),
    (BOTTOM(5), 'only use letters'),
    (cells((0, 3), (0, 2), (1, 2)), 'only use letters'),
    ('abc', '3 or more'),
    (['a', 'b', 'c'], 'row, column'),
    (None, '3 or more'),
])
def test_a_broken_path_is_refused(path, why):
    with pytest.raises(st.BoardError, match=why):
        st.play(tower('ABCD_F'), path)


##### every word, against a plain search #####

def _plain_words(board):
    """Every (path, points, tiles cleared) by brute force, worked out from
    the rows, not the engine's tile numbers."""
    rows = st.board_rows(board)[::-1]
    tiles = {(x, y): ch for y, row in enumerate(rows) for x, ch in enumerate(row) if ch != st.EMPTY}
    longest = max(map(len, WORDS))
    out = {}

    def walk(path, word):
        if word in WORDS:
            gone = set(path)
            for (x, y) in path:
                if tiles[(x, y)] in st.ROW_LETTERS:
                    gone |= {q for q in tiles if q[1] == y}
                for q in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
                    if q in tiles and (len(path) >= 5 or tiles[q] == st.BLANK):
                        gone.add(q)
            stars = sum(tiles[q].islower() for q in path)
            value = sum(st.LETTER_VALUES.get(tiles[q].upper(), 0) for q in gone)
            out[tuple(path)] = (value * len(path) * (1 + stars), frozenset(gone))
        if len(word) == longest:
            return
        x, y = path[-1]
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                q = (x + dx, y + dy)
                if q in tiles and q not in path and tiles[q] != st.BLANK:
                    walk(path + [q], word + tiles[q].lower())

    for t, ch in tiles.items():
        if ch != st.BLANK:
            walk([t], ch.lower())
    return out


def _made_up(rng, width, height):
    letters = 'AEIORSTNAEIORSTNaeJX_'
    columns = [[rng.choice(letters) for _ in range(rng.randint(1, height))] for _ in range(width)]
    return tower(*[''.join(col[y] if y < len(col) else st.EMPTY for col in columns) for y in range(height - 1, -1, -1)])


def _xy(t):
    return divmod(t, st.HEIGHT)


def test_every_word_is_found_with_its_points_and_clears():
    # Several boards at once, as the search finds them.
    rng = random.Random(7)
    boards = [_made_up(rng, 6, 4) for _ in range(12)] + [_made_up(rng, 9, 13), _full(6), _full(7)]
    found = st._find_words(np.array(boards), LEX)
    got = [{} for _ in boards]
    for group in found:
        for i, k in enumerate(group['at'].tolist()):
            bits = int(group['low'][i]) | int(group['high'][i]) << 64
            path = tuple(_xy(t) for t in group['path'][i].tolist())
            assert path not in got[k]
            got[k][path] = (int(group['points'][i]), frozenset(_xy(t) for t in st._bits(bits)))
    for board, words in zip(boards, got):
        assert words == _plain_words(board)
    assert sum(map(len, got)) > 500


##### the route #####

def _best_total(board, memo):
    """The most points any order of words can score from here, bonus and all,
    by trying everything."""
    key = board.tobytes()
    if key not in memo:
        best = st.end_bonus(board)
        for path in _plain_words(board):
            tiles = [x * st.HEIGHT + y for x, y in path]
            points, cleared = st.score(board, tiles)
            best = max(best, points + _best_total(st.after(board, cleared), memo))
        memo[key] = best
    return memo[key]


def _check(board, plan, words=WORDS):
    """The route plays out as the plan says, word by word."""
    total = 0
    for step in plan['route']:
        assert step['word'] in words
        word, points, board = st.play(board, step['path'])
        assert (word, points) == (step['word'], step['points'])
        assert st.board_rows(board) == step['after']
        total += points
    assert plan['points'] == total and plan['bonus'] == st.end_bonus(board) and plan['left'] == st.tiles_left(board)
    return board


@pytest.mark.parametrize('seed', range(10))
def test_on_a_small_tower_the_route_is_the_best_there_is(seed):
    board = _made_up(random.Random(seed), 4, 3)
    plan = st.plan(board, LEX, COMMON, seconds=20)
    _check(board, plan)
    assert plan['points'] + plan['bonus'] == _best_total(board, {})


def _full(seed):
    rng = random.Random(seed)
    return st.parse_board([''.join(rng.choice('EEEEAAAIIOORRSSTTNNLDCUMHGPBYFWVK') for _ in range(9)) for _ in range(13)])


def test_a_full_tower_gets_a_route_that_works_even_with_no_time():
    board = _full(1)
    plan = st.plan(board, LEX, COMMON, seconds=0)
    assert plan['status'] == 'route' and len(plan['route']) > 3
    _check(board, plan)
    # Never worse than playing the biggest word each time would start.
    assert plan['points'] > plan['top'][0]['points']


def test_each_step_lists_the_biggest_words_after_it():
    plan = st.plan(_full(2), LEX, COMMON, seconds=0)
    board = _full(2)
    lists = [plan['top']] + [s['top'] for s in plan['route']]
    for k, top in enumerate(lists):
        everything = {}
        for path, (points, _gone) in _plain_words(board).items():
            word = st._spell(board, [x * st.HEIGHT + y for x, y in path])
            everything[word] = max(points, everything.get(word, 0))
        want = sorted(everything.values(), reverse=True)[:st.TOP_WORDS]
        assert [t['points'] for t in top] == want
        assert all(everything[t['word']] == t['points'] for t in top)
        if k < len(plan['route']):
            board = st.parse_board(plan['route'][k]['after'])


def test_a_known_route_is_kept_unless_a_better_one_is_found():
    board = _full(3)
    good = st.plan(board, LEX, COMMON, seconds=3)
    paths = [s['path'] for s in good['route']]
    # No time at all, starting from it: still at least as good.
    again = st.plan(board, LEX, COMMON, seconds=0, known=[paths], passes=())
    assert again['points'] + again['bonus'] == good['points'] + good['bonus']
    # One that doesn't fit, or uses a hidden word, is left out.
    other = st.plan(_full(4), LEX, COMMON, seconds=0, known=[paths, [[[0, 0]]], [5]])
    _check(_full(4), other)
    word = good['route'][0]['word']
    hidden = st.plan(board, LEX, COMMON, frozenset({word}), seconds=0, known=[paths])
    assert word not in {s['word'] for s in hidden['route']} | {t['word'] for s in hidden['route'] for t in s['top']}


def test_the_clock_stops_the_search(monkeypatch):
    # A clock that moves a second each time it's read: the plan ends wherever
    # the time runs out, with a route that works.
    for budget in (0, 1, 5, 60):
        ticks = iter(range(100_000))
        monkeypatch.setattr(st, '_clock', lambda: next(ticks))
        _check(_full(5), st.plan(_full(5), LEX, COMMON, seconds=budget))
        assert next(ticks) <= max(budget, st.FIRST_RUN_SECONDS) + 5


@pytest.mark.parametrize('rows', [('ATATATATA', 'TATATATAT'), ('NSNSNSNSN', 'ESESESESE', 'SLSLSLSLS', 'EEEEEEEEE')])
def test_a_board_made_to_have_millions_of_words_stays_small(spelltower_lexicon, rows):
    # The second took 470 MB before MAX_PATHS, on a dyno of 512.
    board = st.parse_board([rows[r % len(rows)] for r in range(13)])
    tracemalloc.start()
    try:
        plan = st.plan(board, spelltower_lexicon, seconds=0, passes=st.PASSES[:1])
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    _check(board, plan, spelltower_lexicon)
    assert plan['route'] and peak < 40e6


def test_rare_words_are_tagged_and_count_for_less():
    # EAT and TEA trace the same tiles for the same points: the common one.
    board = tower('TEA')
    lex = st.Lexicon.build(['eat', 'tea'], {'tea': 5.0})
    step = st.plan(tower('EAT', 'TEA'), lex, {'tea': 5.0})['route'][0]
    assert step['word'] == 'tea' and not step['rare'] and step['zipf'] == 5.0
    only = st.plan(board, st.Lexicon.build(['tea'], {}), {})
    assert only['route'][0]['rare'] and only['status'] == 'route'


def test_nothing_playable_and_nothing_left():
    stuck = st.plan(tower('XX_'), LEX, COMMON)
    assert (stuck['status'], stuck['route'], stuck['points'], stuck['bonus'], stuck['left']) == ('no_words', [], 0, 1000, 3)
    empty = st.plan(tower(''), LEX, COMMON)
    assert (empty['status'], empty['route'], empty['bonus'], empty['left']) == ('cleared', [], 2000, 0)
