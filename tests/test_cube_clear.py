"""The Cube Clear solver (functions/cube_clear.py): reading boards, tracing
words, what a word clears and how the tiles fall, the search against a plain
breadth-first search, and what the page gets. Every board here is made up,
and the words are a short list of plain dictionary words, never a real
puzzle's."""

import random
from collections import deque

import pytest

from functions import cube_clear as cc

# Plain words over a few letters, with J and X for the row-clear tiles.
WORDS = set("""
ant art ate ear eat eon era ion its net nit nor not oar oat one ore rat rot sat sea set sin sir sit
son sot tan tar tea ten tie tin tit toe ton too tor jar jet jot tax axe sax six sex
anti ants arts east eats iron near neat nest nets nine none nose note oars oats ones rain rant rate
rats rent rest riot rise rite roan root rose rota rote rots sane sate seat sent sire site snit snot
soar sort sore star stir tarn tart taro tear teen tens tent tier tine tins tire toes tone tons tore
torn tort toss tote tots tree trio trot jars jets jots taxi axes
arise aster irate noise notes onset raise ratio reins resin rinse riots roast rotes saint satin
senor siren snare snore sonar stain stair stare stern stone store tease tenor tents terse tines
tires titan toast tones torso trait train treat trees tries trite trots
""".split())
LEX = cc.Lexicon.build(WORDS)


def board(*rows):
    return cc.parse_board(list(rows))


def path_of(height, columns, *cells):
    return [cc.tile_number(height, columns, list(rc)) for rc in cells]


def after(rows, *cells):
    """The board's rows after a word along these [row, column] cells."""
    h, cols = board(*rows)
    mask = cc.clear_mask(cols, path_of(h, cols, *cells))
    return cc.board_rows(h, cc.apply_mask(cols, mask))


##### reading boards #####

def test_rows_become_columns_bottom_up():
    h, cols = board('abc', 'def')
    assert h == 2
    assert cols == ('da', 'eb', 'fc')
    assert cc.board_rows(h, cols) == ['abc', 'def']
    assert cc.board_text(h, cols) == 'abc/def'


def test_empty_squares_sit_on_top():
    h, cols = board('.b.', 'def')
    assert cols == ('d', 'eb', 'f')
    assert cc.board_rows(h, cols) == ['.b.', 'def']
    assert cc.tiles_left(cols) == 4


def test_upper_case_and_spaces_are_fine():
    assert board(' ABC ', 'Def') == board('abc', 'def')


@pytest.mark.parametrize('rows, why', [
    (['abc', 'd.f'], 'empty under a letter'),
    (['ab1', 'def'], 'row 1'),
    (['abc', 'de'], 'same number'),
    ([], '1 to'),
    (['a'] * 9, '1 to'),
    ('abc', '1 to'),
    ([5, 'def'], 'row 1'),
])
def test_bad_boards(rows, why):
    with pytest.raises(cc.BoardError, match=why):
        cc.parse_board(rows)


def test_is_start():
    assert cc.is_start(*board(*['abcdef'] * 6))
    assert not cc.is_start(*board('.bcdef', *['abcdef'] * 5))
    assert not cc.is_start(*board(*['abcde'] * 6))


##### the word list #####

def test_lexicon_keeps_three_letters_and_up():
    lex = cc.Lexicon.build(['at', 'cat', 'Cats', 'it-s', float('nan'), 'cat', 'antidisestablishment'])
    assert lex.words == ('antidisestablishment', 'cat')
    assert 'cat' in lex and 'at' not in lex and 5 not in lex


##### tracing words #####

def test_eight_directions_and_crossing_diagonals():
    # s-t and o-p cross: STOP goes s, t, o, p. Every one of these uses all
    # four tiles, so they would merge into one move: one word at a time.
    h, cols = board('so', 'pt')
    for word in ('stop', 'tops', 'post', 'pots', 'spot'):
        found = cc.moves(cols, cc.Lexicon.build([word]), {})
        assert [w for _z, w, _p in found.values()] == [word]


def test_no_tile_twice_and_three_letters_at_least():
    h, cols = board('to', 'xx')
    words = {w for _z, w, _p in cc.moves(cols, cc.Lexicon.build(['tot', 'to', 'ox']), {}).values()}
    assert words == set()


def test_same_word_on_two_paths_keeps_both_clears():
    # CAT along the top, or down and across: different tiles, different boards.
    h, cols = board('cat', 'atc')
    cats = [m for m, (_z, w, _p) in cc.moves(cols, cc.Lexicon.build(['cat']), {}).items() if w == 'cat']
    assert len(cats) >= 2


def test_same_clear_takes_the_commoner_word():
    h, cols = board('.a', 'et')
    found = cc.moves(cols, cc.Lexicon.build(['eat', 'tea', 'ate']), {'eat': 5.0, 'tea': 4.0, 'ate': 3.0})
    assert [w for _z, w, _p in found.values()] == ['eat']


def test_excluded_words_are_left_out():
    h, cols = board('.a', 'et')
    found = cc.moves(cols, cc.Lexicon.build(['eat', 'tea', 'ate']), {'eat': 5.0, 'tea': 4.0},
                     exclude=frozenset({'eat'}))
    assert [w for _z, w, _p in found.values()] == ['tea']


##### what a word clears #####

BOARD_A = ('klmnop', 'abcdef', 'ghirst')


def test_four_tiles_clear_only_themselves():
    assert after(BOARD_A, [2, 0], [2, 1], [2, 2], [2, 3]) == ['....op', 'klmnef', 'abcdst']


def test_five_tiles_clear_up_down_left_right_not_diagonal():
    # g h i r s along the bottom: a b c d e above them and t beside s go
    # too; f, only diagonal to s, stays, and so does the top row.
    assert after(BOARD_A, [2, 0], [2, 1], [2, 2], [2, 3], [2, 4]) == ['......', '.....p', 'klmnof']


def test_row_tile_clears_its_row():
    assert after(('abcdef', 'ghjklm', 'noprst'), [1, 1], [1, 2], [1, 3]) == ['......', 'abcdef', 'noprst']


def test_row_tile_cleared_as_a_neighbour_does_nothing_more():
    # The 5 along the bottom clear j above p, but not j's row: m stays.
    assert after(('abcdef', 'ghjklm', 'noprst'), [2, 0], [2, 1], [2, 2], [2, 3], [2, 4]) == \
        ['......', '.....f', 'abcdem']


def test_two_row_tiles_clear_two_rows_and_a_column_stays_empty():
    # b, j, q: j's row and q's row go, and b's column is left empty; the
    # columns either side don't slide into it.
    assert after(('abcdef', 'ghjklm', 'nopqst'), [0, 1], [1, 2], [2, 3]) == ['......', '......', 'a.cdef']


def test_row_tile_clears_the_row_it_is_in_now():
    # After the bottom row goes, j has fallen a row; its row is the bottom
    # one now (d j f), not the one it started in, so b stays.
    h, cols = board('abc', 'djf', 'ghi')
    cols = cc.apply_mask(cols, cc.clear_mask(cols, path_of(h, cols, [2, 0], [2, 1], [2, 2])))
    assert cc.board_rows(h, cols) == ['...', 'abc', 'djf']
    cols = cc.apply_mask(cols, cc.clear_mask(cols, path_of(h, cols, [1, 0], [2, 1], [1, 2])))
    assert cc.board_rows(h, cols) == ['...', '...', '.b.']


##### a player's own word #####

def test_play_a_traced_word():
    h, cols = board('.a', 'et')
    word, cols = cc.play(h, cols, [[1, 0], [0, 1], [1, 1]])
    assert word == 'eat'
    assert cc.tiles_left(cols) == 0


@pytest.mark.parametrize('cells, why', [
    ([[2, 0], [2, 1]], '3 or more'),
    ([[2, 0], [2, 1], [2, 0]], 'once'),
    ([[2, 0], [2, 2], [2, 3]], 'touch'),
    ([[2, 0], [2, 1], [9, 9]], 'not on the board'),
    ([[2, 0], [2, 1], [True, 2]], 'row, column'),
    ('abc', 'list of tiles'),
    (None, 'list of tiles'),
])
def test_play_refuses_a_broken_path(cells, why):
    h, cols = board(*BOARD_A)
    with pytest.raises(cc.BoardError, match=why):
        cc.play(h, cols, cells)


##### how many words it takes at least #####

def test_lower_bound():
    assert cc.lower_bound(board('...', '...')[1]) == 0
    # Two groups apart, no row tile: two words at least.
    assert cc.lower_bound(board('ab.ab', 'ab.ab')[1]) == 2
    # A row tile can reach across.
    assert cc.lower_bound(board('ab.ab', 'aj.ab')[1]) == 1
    # A lone tile with nothing to clear it never goes.
    assert cc.lower_bound(board('abc..', 'abc.a')[1]) == cc.MAX_WORDS + 1
    # No vowel in a group, and no vowel-free word in the list: stranded too.
    assert cc.lower_bound(board('abc.st', 'abc.st')[1], LEX) == cc.MAX_WORDS + 1
    # But a list's vowel-free word can clear one (HMM), and without the list
    # nothing is ruled out on vowels alone.
    hmm = board('abc.hm', 'abc.hm')[1]
    assert cc.lower_bound(hmm, cc.Lexicon.build(WORDS | {'hmm'})) == 2
    assert cc.lower_bound(hmm, LEX) == cc.MAX_WORDS + 1
    assert cc.lower_bound(board('abc.st', 'abc.st')[1]) == 2


##### the search, against a plain breadth-first search #####

def _oracle_clears(columns):
    """Every clear on the board by brute force: all paths of up to 5 tiles
    (the list's longest), worked out in (x, y) cells, not tile numbers."""
    tiles = {(x, y): ch for x, col in enumerate(columns) for y, ch in enumerate(col)}
    rows = {}
    for (x, y) in tiles:
        rows.setdefault(y, set()).add((x, y))
    out = set()

    def walk(path, word):
        if len(word) >= 3 and word in WORDS:
            gone = set(path)
            for (x, y) in path:
                if tiles[(x, y)] in 'jqxz':
                    gone |= rows[y]
                if len(path) >= 5:
                    gone |= {q for q in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)) if q in tiles}
            out.add(frozenset(gone))
        if len(path) == 5:
            return
        x, y = path[-1]
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                q = (x + dx, y + dy)
                if q in tiles and q not in path:
                    walk(path + [q], word + tiles[q])

    for t, ch in tiles.items():
        walk([t], ch)
    return out


def _oracle_fewest(columns):
    """The fewest words to clear, by breadth-first search; None if never."""
    start = tuple(columns)
    seen = {start}
    queue = deque([(start, 0)])
    while queue:
        now, used = queue.popleft()
        if not any(now):
            return used
        for gone in _oracle_clears(now):
            nxt = tuple(''.join(ch for y, ch in enumerate(col) if (x, y) not in gone)
                        for x, col in enumerate(now))
            if nxt not in seen:
                seen.add(nxt)
                queue.append((nxt, used + 1))
    return None


def _random_board(rng, height, width):
    letters = 'aaeeiioorrssttnnjx'
    return tuple(''.join(rng.choice(letters) for _ in range(height)) for _ in range(width))


@pytest.mark.parametrize('height, width, seed', [(3, 3, s) for s in range(20)] + [(3, 4, s) for s in range(8)])
def test_plan_matches_breadth_first_search(height, width, seed):
    columns = _random_board(random.Random(seed), height, width)
    truth = _oracle_fewest(columns)
    got = cc.plan(height, columns, LEX, {}, seconds=30)
    if truth is None:
        assert got['status'] in ('stuck', 'no_words')
    else:
        assert got['status'] == 'fewest'
        assert got['words'] == truth
        # And the route really clears the board, word by word.
        cols = columns
        for step in got['route']:
            word, cols = cc.play(height, cols, step['path'])
            assert word == step['word'] and word in WORDS
            assert cc.board_rows(height, cols) == step['after']
        assert cc.tiles_left(cols) == 0


def test_a_search_cut_short_never_claims_fewest(monkeypatch):
    h, cols = board('eita', 'otsa', 'axto')
    assert _oracle_fewest(cols) == 3
    full = cc.plan(h, cols, LEX, {}, seconds=30)
    assert full['status'] == 'fewest' and full['words'] == 3
    # A clock that moves a second each time it's read: the plan runs out
    # of time a few boards in, wherever it is.
    seen = set()
    for budget in range(1, 40):
        ticks = iter(range(10_000))
        monkeypatch.setattr(cc, '_clock', lambda: next(ticks))
        cut = cc.plan(h, cols, LEX, {}, seconds=budget)
        seen.add(cut['status'])
        if cut['status'] == 'fewest':
            assert cut['words'] == 3
        else:
            assert cut['status'] in ('found', 'stuck')
    assert seen - {'fewest'}, 'the clock never cut a plan short'


def test_plan_prefers_the_route_with_commoner_words():
    h, cols = board('.a', 'et')
    got = cc.plan(h, cols, cc.Lexicon.build(['eat', 'tea', 'ate']), {'tea': 4.0, 'ate': 2.5})
    assert got['status'] == 'fewest' and got['words'] == 1
    assert got['route'][0]['word'] == 'tea'
    assert got['route'][0]['zipf'] == 4.0 and not got['route'][0]['rare']


def test_rare_words_are_tagged():
    h, cols = board('.a', 'et')
    got = cc.plan(h, cols, cc.Lexicon.build(['eat']), {})
    assert got['route'][0]['rare']


def test_excluded_word_is_never_on_the_route():
    h, cols = board('.a', 'et')
    got = cc.plan(h, cols, cc.Lexicon.build(['eat', 'tea']), {'eat': 5.0}, exclude=frozenset({'eat'}))
    assert [s['word'] for s in got['route']] == ['tea']


def test_steps_say_what_else_goes():
    got = cc.plan(3, board(*BOARD_A)[1], cc.Lexicon.build(['ghirs']), {})
    step = got['route'][0]
    assert step['word'] == 'ghirs'
    assert step['path'] == [[2, 0], [2, 1], [2, 2], [2, 3], [2, 4]]
    assert sorted(step['clears']) == [[1, 0], [1, 1], [1, 2], [1, 3], [1, 4], [2, 5]]
    assert step['after'] == ['......', '.....p', 'klmnof']


def test_nothing_playable_and_nothing_left():
    h, cols = board('xx', 'xx')
    assert cc.plan(h, cols, LEX, {})['status'] == 'no_words'
    h, cols = board('..', '..')
    assert cc.plan(h, cols, LEX, {}) == {'status': 'cleared', 'words': 0, 'tiles': 0, 'route': [],
                                         'others': [], 'left': 0}


def test_stuck_board_gets_the_best_partial_route():
    # Only TEA fits, and the lone X beside it never goes.
    h, cols = board('tea.x')
    got = cc.plan(h, cols, cc.Lexicon.build(['tea']), {})
    assert got['status'] == 'stuck'
    assert [s['word'] for s in got['route']] == ['tea']
    assert got['left'] == 1
