"""The Circuits solver engine (functions/circuits.py) on made-up boards.

Boards here are invented from everyday compounds, never taken from a real
puzzle, and the word data is a tiny hand-made table packed with pack().
"""

import os

import numpy as np
import pytest

from functions import circuits as cz

B = cz.BOX

PAIRS = {
    ('snow', 'ball'): 2.5, ('snow', 'man'): 2.5, ('snow', 'flake'): 2.5, ('snow', 'storm'): 2.0,
    ('ball', 'room'): 2.5, ('ball', 'game'): 2.0, ('ball', 'park'): 2.0, ('ball', 'boy'): 1.5,
    ('foot', 'ball'): 2.5, ('basket', 'ball'): 2.5, ('man', 'hole'): 2.0, ('fire', 'man'): 2.5,
    ('game', 'plan'): 2.0, ('game', 'show'): 2.0, ('battle', 'plan'): 2.0, ('battle', 'ship'): 2.5,
    ('battle', 'field'): 2.5, ('show', 'room'): 2.0, ('store', 'room'): 2.0, ('park', 'way'): 1.5,
    ('fire', 'station'): 2.5, ('police', 'station'): 2.5, ('station', 'wagon'): 2.5,
    ('fire', 'place'): 2.5, ('fire', 'truck'): 2.5, ('ice', 'cream'): 2.6, ('ice cream', 'truck'): 2.0,
    ('dog', 'house'): 2.5, ('hot', 'dog'): 2.5, ('tree', 'house'): 2.5, ('green', 'house'): 2.5,
    ('house', 'boat'): 2.5, ('boat', 'house'): 2.5, ('light', 'house'): 2.5, ('house', 'plant'): 2.0,
    ('sun', 'light'): 2.5, ('moon', 'light'): 2.5, ('light', 'bulb'): 2.5, ('flash', 'light'): 2.5,
    ('moon', 'shine'): 2.0, ('gas', 'mask'): 2.0,
}
ZIPF = {w: 4.0 for ab in PAIRS for w in ab if ' ' not in w}


@pytest.fixture(scope='module')
def data():
    return cz.Data(**cz.pack(PAIRS, zipf=ZIPF))


def board(rows, arrows):
    """A board from 5 rows of 3 cells and arrows as (tail, head) cells."""
    cells = [c for row in rows for c in row]
    return cz.parse_board(cells, [list(a) for a in arrows])


def blank_rows(*rows):
    rows = list(rows)
    return rows + [['', '', '']] * (cz.ROWS - len(rows))


def words(result):
    return [b['word'] for b in result['boxes']]


# --- the data -------------------------------------------------------------------

def test_pack_and_lookups(data):
    snow, ball = data.id('snow'), data.id('BALL')
    assert snow >= 0 and ball >= 0 and data.id('nope') == -1
    assert data.word(snow) == 'snow'
    assert data.pair(snow, ball) == pytest.approx(2.5, abs=1 / cz.W_SCALE)
    assert data.pair(ball, snow) is None
    after = {data.word(i) for i in data.follows(snow)[0]}
    assert after == {'ball', 'man', 'flake', 'storm'}
    before = {data.word(i) for i in data.precedes(ball)[0]}
    assert before == {'snow', 'foot', 'basket'}
    # Both orders of a two-way compound are separate pairs.
    house, boat = data.id('house'), data.id('boat')
    assert data.pair(house, boat) and data.pair(boat, house)


def test_two_word_units_are_known_but_never_answers(data):
    unit = data.id('ice  cream')
    assert unit >= 0 and not data.can_answer(unit)
    assert data.can_answer(data.id('truck'))


# --- the board ------------------------------------------------------------------

@pytest.mark.parametrize('cells, arrows, message', [
    ([''] * 14, [], 'cells'),
    ([''] * 15, [], 'box'),
    (['SNOW', B] + [''] * 13, [[1, 0]], 'right or down'),
    (['SNOW', '', B] + [''] * 12, [[0, 2]], 'right or down'),
    (['SNOW', B] + [''] * 13, [[0, 4]], 'right or down'),
    (['SNOW', B, ''] + [''] * 12, [[1, 2]], 'two tiles'),
    (['SNOW', 'BALL', B] + [''] * 12, [[0, 1]], 'touches a box'),
    (['SNOW<', B] + [''] * 13, [[0, 1]], 'letters'),
    (['SNOW|BALL', B] + [''] * 13, [[0, 1]], 'letters'),
    (['WHO?', B] + [''] * 13, [[0, 1]], 'letters'),
    (['.', B] + [''] * 13, [[0, 1]], 'letters'),
    (["'", B] + [''] * 13, [[0, 1]], 'letters'),
    (["''SNOW", B] + [''] * 13, [[0, 1]], 'letters'),
    (['-', B] + [''] * 13, [[0, 1]], 'letters'),
    (['--SNOW', B] + [''] * 13, [[0, 1]], 'letters'),
    (['- SNOW', B] + [''] * 13, [[0, 1]], 'letters'),
    (['SNOW--', B] + [''] * 13, [[0, 1]], 'letters'),
    (["'" + 'A' * cz.MAX_CELL_LEN, B] + [''] * 13, [[0, 1]], 'letters'),
    (['SNOW', B] + [''] * 13, [[0, True]], 'pair'),
    (['SNOW', B, '', '', '', ''] + [''] * 9, [[2, 3]], 'right or down'),
])
def test_bad_boards_are_refused(cells, arrows, message):
    with pytest.raises(cz.BoardError, match=message):
        cz.parse_board(cells, arrows)


def test_cells_are_cleaned_and_boxes_numbered_in_reading_order():
    b = cz.parse_board(['  snow ', B, 'room', B, B, ''] + [''] * 9, [[0, 1], [1, 2], [3, 4], [1, 4], [1, 2]])
    assert b.cells[:3] == ['SNOW', B, 'ROOM']
    assert b.boxes == [1, 3, 4]
    assert [b.number(c) for c in b.boxes] == [1, 2, 3]
    assert b.arrows == [(0, 1), (1, 2), (1, 4), (3, 4)]
    assert b.key().startswith('SNOW|?|ROOM|')


def test_a_tile_may_start_or_end_with_an_apostrophe(data):
    # A phone's curly apostrophe is stored as a plain one.
    curly = chr(0x2019)
    b = cz.parse_board(["'tis but a", B, 'rockin' + curly] + [''] * 12, [[0, 1], [1, 2]])
    assert b.cells[:3] == ["'TIS BUT A", B, "ROCKIN'"]
    # The data has no apostrophes, so a tile's are dropped to look it up.
    assert data.id("'snow") == data.id("sn'ow") == data.id('snow') >= 0


def test_a_tile_may_start_or_end_with_a_hyphen(data):
    # The game prints -THINKING when the box's word joins it with a hyphen
    # (FORWARD-THINKING). The tile keeps it; the data has no edge hyphens, so
    # it's dropped to look the tile up, and the box solves as for SNOW.
    b = cz.parse_board(['-snow', B, "rockin'-"] + [''] * 12, [[0, 1], [1, 2]])
    assert b.cells[:3] == ['-SNOW', B, "ROCKIN'-"]
    assert data.id('-snow') == data.id('snow-') == data.id('snow') >= 0
    assert cz.plain('-THINKING') == cz.plain('THINKING-') == 'THINKING' and cz.plain('X-RAY') == 'X-RAY'
    plain = words(cz.solve(data, board(blank_rows(['SNOW', B, 'ROOM']), [(0, 1), (1, 2)])))
    assert words(cz.solve(data, board(blank_rows(['SNOW', B, '-ROOM']), [(0, 1), (1, 2)]))) == plain == ['BALL']


def test_a_tile_holds_a_long_clue():
    # The game printed YOU GLAD I DIDN'T SAY BANANA (28 characters, after
    # ORANGE) on 2026-12-13, past the old 24.
    b = cz.parse_board(["you glad i didn't say banana", B] + [''] * 13, [[0, 1]])
    assert b.cells[0] == "YOU GLAD I DIDN'T SAY BANANA"
    assert cz.parse_board(['A' * cz.MAX_CELL_LEN, B] + [''] * 13, [[0, 1]]).cells[0] == 'A' * cz.MAX_CELL_LEN
    # A box's word stays up to MAX_WORD_LEN letters.
    assert cz.MAX_WORD_LEN < cz.MAX_CELL_LEN
    assert not cz._WORD.fullmatch('A' * (cz.MAX_WORD_LEN + 1))


def test_a_board_always_fits_its_stored_column():
    # circuits_boards.cells holds MAX_BOARD_TEXT characters and JawsDB would
    # cut a longer board short without an error, so parse_board refuses one.
    full = ['A' * cz.MAX_CELL_LEN] * 63 + [B]
    assert len('|'.join(full)) > cz.MAX_BOARD_TEXT
    with pytest.raises(cz.BoardError, match='too much text'):
        cz.parse_board(full, [[62, 63]], 8, 8)
    # A realistic big board fits: half its squares long tiles.
    half = (['A' * cz.MAX_CELL_LEN, B] + [''] * 2) * 16
    assert cz.parse_board(half, [[0, 1]], 8, 8).cells[0] == 'A' * cz.MAX_CELL_LEN


def test_a_tile_may_hold_digits(data):
    # The game prints tiles like AS 123 (2026-11-30): a digit counts as a
    # letter. The data has no digits, so such a tile solves by its word that
    # touches the box, as any multi-word tile the data doesn't know.
    b = cz.parse_board(['snow', B, 'room 101', '123'] + [''] * 11, [[0, 1], [1, 2]])
    assert b.cells[:4] == ['SNOW', B, 'ROOM 101', '123']
    assert data.id('room 101') == -1
    assert words(cz.solve(data, board(blank_rows(['SNOW', B, 'ROOM 101']), [(0, 1), (1, 2)]))) == ['BALL']


def test_a_tile_may_hold_the_symbols_clues_print(data):
    # The game printed "& BLUES" after RHYTHM (2026-12-03): a symbol may start
    # a tile, end it or sit inside it. Full stops, commas and ! are dropped to
    # look a tile up, as apostrophes are.
    b = cz.parse_board(['& room', B, '100%', 'r&b', 'st. snow', 'snow!', 'a+', 'c#', '$5', '24/7', '-r&b']
                       + [''] * 4, [[0, 1], [1, 2]])
    assert b.cells[:11] == ['& ROOM', B, '100%', 'R&B', 'ST. SNOW', 'SNOW!', 'A+', 'C#', '$5', '24/7', '-R&B']
    assert data.id('snow!') == data.id('snow.') == data.id('snow,') == data.id('snow') >= 0
    # The data has no & or %: such a tile is unknown, and its box waits for
    # its other arrows or a pair James adds for the whole tile.
    assert data.id('& room') == -1
    b = board(blank_rows([B, '& ROOM', '']), [(0, 1)])
    r = cz.solve(data, b)
    assert words(r) == [None] and r['unknown'] == ['& ROOM']
    assert words(cz.solve(data, b, extra={(data.id('ball'), '& room'): 3.0})) == ['BALL']


def test_a_tile_may_hold_an_equals_sign(data):
    # A player couldn't type the tile after a one-letter box (=MC2,
    # 2026-12-17). It's a symbol tile: no unit matches it, and a pair James
    # adds may name it.
    b = cz.parse_board(['=mc2', B, 'e=mc2'] + [''] * 12, [[0, 1], [1, 2]])
    assert b.cells[:3] == ['=MC2', B, 'E=MC2']
    assert cz.unit_key('=MC2') == ''
    assert cz._GIVEN.fullmatch('=MC2')
    with pytest.raises(cz.BoardError):
        cz.parse_board(['=', B, 'snow'] + [''] * 12, [[0, 1], [1, 2]])


# --- solving --------------------------------------------------------------------

def test_a_box_between_two_tiles(data):
    r = cz.solve(data, board(blank_rows(['SNOW', B, 'ROOM']), [(0, 1), (1, 2)]))
    assert words(r) == ['BALL']
    box = r['boxes'][0]
    assert box['confidence'] == 'sure' and box['letters'] == 4 and box['n'] == 1
    assert [a['known'] for a in box['arcs']] == [True, True]
    assert r['start'] == 1 and not r['partial'] and r['unknown'] == []


def test_a_box_no_tile_touches_gets_candidates_through_its_neighbours(data):
    # SNOW BALL ROOM across the top, BALL GAME and GAME PLAN down the middle,
    # BATTLE PLAN into the bottom box.
    rows = blank_rows(['SNOW', B, 'ROOM'], ['', B, ''], ['BATTLE', B, ''])
    r = cz.solve(data, board(rows, [(0, 1), (1, 2), (1, 4), (4, 7), (6, 7)]))
    assert words(r) == ['BALL', 'GAME', 'PLAN']
    assert all(b['confidence'] in ('sure', 'likely') for b in r['boxes'])


def test_one_missing_compound_is_tolerated(data):
    # FIRE STATION and STATION WAGON are known. GAS is a known word, but this
    # data lacks STATION + GAS: one missing pair, and STATION still wins.
    rows = blank_rows(['FIRE', B, 'WAGON'], ['', 'GAS', ''])
    r = cz.solve(data, board(rows, [(0, 1), (1, 2), (1, 4)]))
    assert words(r) == ['STATION'] and r['unknown'] == []
    assert [a['known'] for a in r['boxes'][0]['arcs']] == [True, True, False]
    assert not any(a.get('unknown_tile') for a in r['boxes'][0]['arcs'])


def test_locked_words_hold_and_unknown_ones_do_not_break_the_solve(data):
    rows = blank_rows(['SNOW', B, 'ROOM'], ['', B, ''], ['BATTLE', B, ''])
    arrows = [(0, 1), (1, 2), (1, 4), (4, 7), (6, 7)]
    r = cz.solve(data, board(rows, arrows), locked={4: 'show'})
    assert words(r) == ['BALL', 'SHOW', 'PLAN'] or words(r)[1] == 'SHOW'
    assert r['boxes'][1]['locked'] and r['boxes'][1]['confidence'] == 'locked'
    r = cz.solve(data, board(rows, arrows), locked={4: 'zzyzx'})
    assert r['boxes'][1]['word'] == 'ZZYZX' and r['boxes'][1]['locked']
    # Arrows from a word the data doesn't know count as unknown, not as misses.
    assert words(r)[0] == 'BALL'


def test_a_word_is_not_used_twice_when_another_fits(data):
    # SUN ___ BULB takes LIGHT. MOON ___ alone would take LIGHT too (2.5 over
    # SHINE's 2.0), but a second LIGHT costs REPEAT, so it gets SHINE.
    rows = blank_rows(['SUN', '', 'MOON'], [B, '', B], ['BULB', '', ''])
    r = cz.solve(data, board(rows, [(0, 3), (3, 6), (2, 5)]))
    assert words(r) == ['LIGHT', 'SHINE']
    alone = cz.solve(data, board(blank_rows(['', '', 'MOON'], ['', '', B]), [(2, 5)]))
    assert words(alone) == ['LIGHT']


def test_multi_word_tiles(data):
    # ICE CREAM is a known unit; HOT DOG is not, so its last word joins.
    r = cz.solve(data, board(blank_rows(['ICE CREAM', B, '']), [(0, 1)]))
    assert words(r) == ['TRUCK']
    r = cz.solve(data, board(blank_rows(['HOT DOG', B, 'BOAT']), [(0, 1), (1, 2)]))
    assert words(r) == ['HOUSE']


def test_unknown_tiles_are_reported_and_ignored(data):
    r = cz.solve(data, board(blank_rows(['SNOW', B, 'QWERTY']), [(0, 1), (1, 2)]))
    assert r['unknown'] == ['QWERTY']
    assert words(r)[0] in {'BALL', 'MAN', 'FLAKE', 'STORM'}
    assert r['boxes'][0]['arcs'][1]['unknown_tile']


def test_an_ambiguous_box_is_a_guess_with_alternatives(data):
    r = cz.solve(data, board(blank_rows(['SNOW', B, '']), [(0, 1)]))
    box = r['boxes'][0]
    assert box['confidence'] in ('guess', 'likely')
    assert {a['word'] for a in box['alternatives']} <= {'BALL', 'MAN', 'FLAKE', 'STORM'}
    assert len(box['alternatives']) >= 2


def test_a_box_nothing_fits(data):
    r = cz.solve(data, board(blank_rows(['QWERTY', B, '']), [(0, 1)]))
    assert words(r) == [None] and r['boxes'][0]['confidence'] == 'none' and r['start'] is None


def test_the_time_budget_returns_what_it_has(data, monkeypatch):
    monkeypatch.setattr(cz, 'NODE_CHECK', 1)
    rows = blank_rows(['SNOW', B, 'ROOM'], ['', B, ''], ['BATTLE', B, ''])
    r = cz.solve(data, board(rows, [(0, 1), (1, 2), (1, 4), (4, 7), (6, 7)]), budget_s=0)
    assert r['partial']
    assert len(r['boxes']) == 3
    # A search cut short may not have met the best rival: nothing is sure.
    assert 'sure' not in {b['confidence'] for b in r['boxes']}


def test_extra_pairs_join_the_data(data):
    snow, room = data.id('snow'), data.id('room')
    r = cz.solve(data, board(blank_rows(['SNOW', B, '']), [(0, 1)]), extra={(snow, room): 3.0})
    assert words(r) == ['ROOM']


def test_an_arrow_from_a_tile_next_to_two_boxes_may_be_one_the_game_lacks(data):
    # HOT [DOG] above HOUSE, GAS [?] below it. DOG HOUSE is real; HOUSE down
    # into the second box is an arrow the page drew by itself. HOUSE has
    # arrows to two boxes, so HOUSE + MASK missing costs nothing and GAS MASK
    # wins. Were it a sure arrow, HOUSE BOAT (missing only GAS) would.
    rows = blank_rows(['HOT', B, ''], ['', 'HOUSE', ''], ['GAS', B, ''])
    r = cz.solve(data, board(rows, [(0, 1), (1, 4), (4, 7), (6, 7)]))
    assert words(r) == ['DOG', 'MASK']
    arcs = r['boxes'][1]['arcs']
    assert [(a['given'], a['known'], a['doubtful']) for a in arcs] == [('HOUSE', False, True), ('GAS', True, False)]
    assert [a['doubtful'] for a in r['boxes'][0]['arcs']] == [False, True]
    assert cz.doubtful_tiles(board(rows, [(0, 1), (1, 4), (4, 7), (6, 7)])) == {4}


def test_a_kept_word_is_a_tile_to_the_boxes_next_to_it(data):
    # The second box's only tile is HOT, whose other arrow goes to the third
    # box (HOT DOG, DOG HOUSE). With FIRE kept above it, it takes a word that
    # joins FIRE, which HOT alone would never have offered.
    rows = blank_rows(['', B, ''], ['HOT', B, ''], [B, '', ''], ['HOUSE', '', ''])
    b = board(rows, [(1, 4), (3, 4), (3, 6), (6, 9)])
    r = cz.solve(data, b, locked={1: 'fire'})
    assert words(r)[0] == 'FIRE' and words(r)[2] == 'DOG'
    assert words(r)[1] in {'MAN', 'STATION', 'PLACE', 'TRUCK'}
    assert r['boxes'][1]['arcs'][0] == {'other': 1, 'first': False, 'box': 1, 'known': True}


def test_first_letters_narrow_a_box(data):
    # SNOW ___ alone fits BALL, MAN, FLAKE and STORM; a Bolt's S leaves STORM.
    b = board(blank_rows(['SNOW', B, '']), [(0, 1)])
    assert words(cz.solve(data, b, starts={1: 's'})) == ['STORM']
    assert words(cz.solve(data, b, starts={1: 'FL'})) == ['FLAKE']
    # Letters nothing fits leave the box empty rather than break them.
    assert words(cz.solve(data, b, starts={1: 'Q'})) == [None]
    # A kept word wins over letters; letters that aren't letters, or for a
    # cell that isn't a box, are ignored.
    assert words(cz.solve(data, b, locked={1: 'ball'}, starts={1: 'S'})) == ['BALL']
    assert words(cz.solve(data, b, starts={1: 'S1', 0: 'S'}))[0] in {'BALL', 'MAN', 'FLAKE', 'STORM'}


def test_sizes():
    # Any size up to 8 by 8 is a board, with no list of sizes to keep up.
    assert cz.shape_name(4, 4) == '4x4' and cz.parse_shape('5x3') == (5, 3) and cz.parse_shape('6x6') == (6, 6)
    assert cz.parse_shape('8x8') == (8, 8) and cz.parse_shape('1x1') == (1, 1)
    for text in ('9x9', '0x3', '3x9', '5', '5x3x1', 'x', None):
        assert cz.parse_shape(text) is None, text
    assert cz.fits(8, 1) and not cz.fits(9, 1) and not cz.fits(5.0, 3) and not cz.fits(True, 3) and not cz.fits('5', 3)
    # A 4 by 4 board: arrows across a row end at its fourth column.
    cells = ['', '', 'SNOW', ''] + ['', '', B, ''] + [''] * 8
    b = cz.parse_board(cells, [[2, 6]], 4, 4)
    assert b.boxes == [6] and (b.rows, b.cols) == (4, 4)
    with pytest.raises(cz.BoardError):
        cz.parse_board(cells, [[3, 4]], 4, 4)
    with pytest.raises(cz.BoardError):
        cz.parse_board(cells[:15], [[2, 6]], 4, 4)
    # A 6 by 6 board: rows of six, with an arrow into its sixth row.
    cells = [''] * 24 + ['', '', '', '', 'SNOW', 'FIRE'] + [B, '', '', '', B, B]
    b = cz.parse_board(cells, [[28, 34]], 6, 6)
    assert b.boxes == [30, 34, 35] and (b.rows, b.cols) == (6, 6)
    with pytest.raises(cz.BoardError):
        cz.parse_board(cells, [[29, 30]], 6, 6)   # the end of one row to the start of the next
    with pytest.raises(cz.BoardError):
        cz.parse_board(cells[:30], [[28, 34]], 6, 6)


def test_trim_keeps_the_squares_a_board_uses():
    # SNOW [BALL] ROOM over [GAME], typed at the top left of a 5 by 3 grid,
    # and a row down and a column in on a 6 by 6 grid: the same board.
    small = cz.parse_board(['SNOW', B, 'ROOM', '', B, ''] + [''] * 9, [[0, 1], [1, 2], [1, 4]])
    cells = [''] * 36
    cells[7], cells[8], cells[9], cells[14] = 'SNOW', B, 'ROOM', B
    big = cz.parse_board(cells, [[7, 8], [8, 9], [8, 14]], 6, 6)
    for board, at in ((small, (0, 0)), (big, (1, 1))):
        trimmed, top, left = cz.trim(board)
        # It fits in 5 by 3, so it goes back in a 5 by 3 grid, as boards always were.
        assert (trimmed.rows, trimmed.cols) == (5, 3) and (top, left) == at
        assert trimmed.cells == small.cells and trimmed.arrows == small.arrows
    # Its arrows go back onto the big grid, where it was typed.
    assert cz.place(small.arrows, 3, 6, 1, 1) == [[7, 8], [8, 9], [8, 14]]
    # A board 4 wide stays 4 wide, cut to the one row it uses; trimming it
    # again changes nothing.
    cells = [''] * 20
    cells[4:8] = ['SNOW', B, 'GAME', B]
    trimmed, top, left = cz.trim(cz.parse_board(cells, [[4, 5], [5, 6], [6, 7]], 5, 4))
    assert (trimmed.rows, trimmed.cols, top, left) == (1, 4, 1, 0)
    assert trimmed.cells == ['SNOW', B, 'GAME', B] and trimmed.arrows == [(0, 1), (1, 2), (2, 3)]
    again = cz.trim(trimmed)
    assert (again[0].cells, again[0].arrows, again[1:]) == (trimmed.cells, trimmed.arrows, (0, 0))


def test_a_half_typed_board_is_inside_the_finished_one():
    # The finished board: SNOW [BALL] ROOM, [GAME] under the box, BATTLE
    # [PLAN] at the bottom.
    full = cz.Board(['SNOW', B, 'ROOM', '', B, '', 'BATTLE', B, ''] + [''] * 6, [])
    # Its top row alone; its bottom two rows, typed at the top of the grid
    # (a different offset); and a tile still being typed (BATT).
    assert cz.inside(cz.Board(['SNOW', B, 'ROOM'] + [''] * 12, []), full)
    assert cz.inside(cz.Board(['', B, '', 'BATTLE', B, ''] + [''] * 9, []), full)
    assert cz.inside(cz.Board(['SNOW', B, 'ROOM', '', B, '', 'BATT', B, ''] + [''] * 6, []), full)
    # On a 6 by 6 grid, a row down and a column in: still the same squares.
    cells = [''] * 36
    cells[7], cells[8], cells[9] = 'SNOW', B, 'ROOM'
    assert cz.inside(cz.Board(cells, [], 6, 6), full)
    # Not inside: the same board, a typo (SNOE), a box where a tile is, a
    # bigger board, an empty one.
    assert not cz.inside(full, full)
    assert not cz.inside(cz.Board(['SNOE', B, 'ROOM'] + [''] * 12, []), full)
    assert not cz.inside(cz.Board([B, B, 'ROOM'] + [''] * 12, []), full)
    assert not cz.inside(full, cz.Board(['SNOW', B, 'ROOM'] + [''] * 12, []))
    assert not cz.inside(cz.Board([''] * 15, []), full)
    # A longer tile isn't a half-typed shorter one.
    assert not cz.inside(cz.Board(['SNOWS', B] + [''] * 13, []), full)
    # An edge hyphen doesn't count: SNO is half of -SNOW, and SNOW is -SNOW.
    hyphen = cz.Board(['-SNOW', B, 'ROOM'] + [''] * 12, [])
    assert cz.inside(cz.Board(['SNO', B, 'ROOM'] + [''] * 12, []), hyphen)
    assert cz.inside(cz.Board(['-SN', B, 'ROOM'] + [''] * 12, []), hyphen)
    assert not cz.inside(cz.Board(['SNOW', B, 'ROOM'] + [''] * 12, []), hyphen)


def test_an_added_pair_can_name_a_whole_tile_the_data_lacks(data):
    # SHOW AND (the start of SHOW AND TELL) isn't in the tiny data, and nor is
    # AND, so its box has nothing to go on until SHOW AND + ROOM is added.
    b = board(blank_rows(['SHOW AND', B, '']), [(0, 1)])
    r = cz.solve(data, b)
    assert words(r) == [None] and r['unknown'] == ['SHOW AND']
    extra = {('show and', data.id('room')): 3.0}
    r = cz.solve(data, b, extra=extra)
    assert words(r) == ['ROOM'] and r['unknown'] == [] and r['boxes'][0]['arcs'][0]['known']
    # The tile is known by its whole text, and is never an answer.
    pairs = cz.lookup(data, extra)
    tile, factor = pairs.given_id('Show  And', True)
    assert tile >= len(data.vocab) and factor == 1.0 and not pairs.may_answer(tile)
    assert pairs.weight(tile, data.id('room')) == 3.0 and pairs.weight(tile, data.id('ball')) is None
    # A multi-word tile keeps what its touching word gives: HOT DOG still
    # finds DOG HOUSE with HOT DOG + PLANT added.
    hot = board(blank_rows(['HOT DOG', B, 'BOAT']), [(0, 1), (1, 2)])
    assert words(cz.solve(data, hot, extra={('hot dog', data.id('plant')): 3.0})) == ['HOUSE']
    # What an added pair calls a tile: the whole tile, never one of its words.
    assert cz.tile_word(data, 'SHOW  AND') == 'show and' and cz.tile_word(data, 'ICE CREAM') == 'ice cream'
    assert cz.tile_word(data, 'HOT DOG') == 'hot dog' and cz.tile_word(data, 'SNOW') == 'snow'


def test_a_two_word_unit_in_an_added_pair_never_becomes_an_answer(data):
    # [?] TRUCK: FIRE TRUCK is known, and so is the unit ICE CREAM (+ TRUCK).
    # An added ICE CREAM + TRUCK (say from an ICE CREAM tile) outweighs FIRE,
    # but a box takes one word, so the box stays FIRE.
    b = board(blank_rows([B, 'TRUCK', '']), [(0, 1)])
    extra = {(data.id('ice cream'), data.id('truck')): 3.0}
    assert words(cz.solve(data, b, extra=extra)) == ['FIRE']
    assert not cz.lookup(data, extra).may_answer(data.id('ice cream'))


def test_a_word_in_an_added_pair_may_be_an_answer():
    # GNU is in the data but too rare to be an answer, until James adds a
    # pair with it: his answers can be rarer words than the solver guesses.
    small = cz.Data(**cz.pack({('snow', 'gnu'): 2.5, ('gnu', 'herd'): 2.5},
                              zipf={'snow': 4.0, 'gnu': 2.0, 'herd': 3.5}, answer={'snow', 'herd'}))
    b = board(blank_rows(['SNOW', B, 'HERD']), [(0, 1), (1, 2)])
    assert words(cz.solve(small, b)) == [None]
    extra = {(small.id('snow'), small.id('gnu')): 3.0}
    assert words(cz.solve(small, b, extra=extra)) == ['GNU']


# --- phrase units ---------------------------------------------------------------

def _with_units(entries):
    """The tiny data with phrase units: {(text, after, word): weight}."""
    d = cz.Data(**cz.pack(PAIRS, zipf=ZIPF))
    d.units = cz.Units(**cz.pack_units({(t, after, d.id(w)): x for (t, after, w), x in entries.items()}, d))
    return d


def test_phrase_units_name_the_words_a_tile_starts_or_finishes():
    d = _with_units({('over the', 1, 'moon'): 1.7, ('the fire', 0, 'light'): 1.2})
    units, moon, light = d.units, d.id('moon'), d.id('light')
    assert units.pairs('OVER THE') == {('OVER THE', moon): pytest.approx(1.7, abs=1 / 32)}
    # Spelled as the data spells it: case, spaces, a hyphen or an apostrophe.
    assert list(units.pairs("over-the'")) == [("over-the'", moon)]
    assert list(units.pairs('THE  FIRE')) == [(light, 'THE  FIRE')]
    # What the pair data leaves out goes here too, but never a digit or a
    # symbol that means something: OVER & THE is not OVER THE.
    assert list(units.pairs('OVER, THE.')) == [('OVER, THE.', moon)]
    assert all(units.pairs(t) == {} for t in ('OVER & THE', 'OVER 2 THE', 'OVER THE+', 'OVER/THE'))
    # One word is the pair data's; an unknown tile has none.
    assert units.pairs('MOON') == {} and units.pairs('UNDER THE') == {}
    assert units.fits(d) and not units.fits(cz.Data(**cz.pack({('snow', 'ball'): 2.0})))


def test_a_multi_word_tile_solves_through_its_units():
    # Neither OVER nor THE is in the tiny data, so the box has nothing to go
    # on without the unit OVER THE + MOON.
    b = board(blank_rows(['OVER THE', B, '']), [(0, 1)])
    plain = cz.Data(**cz.pack(PAIRS, zipf=ZIPF))
    assert words(cz.solve(plain, b)) == [None]
    d = _with_units({('over the', 1, 'moon'): 2.0})
    r = cz.solve(d, b)
    assert words(r) == ['MOON'] and r['unknown'] == [] and r['boxes'][0]['arcs'][0]['known']
    # The admin's lookups see it too, for a board with that tile.
    pairs = cz.lookup(d, None, b.cells)
    tile, factor = pairs.given_id('OVER THE', True)
    assert factor == 1.0 and pairs.weight(tile, d.id('moon')) == pytest.approx(2.0)


def test_a_tile_no_unit_has_whole_backs_off_to_the_words_by_the_box():
    d = _with_units({('a good', 1, 'moon'): 2.0, ('the fire', 0, 'light'): 1.6})
    moon, light, half = d.id('moon'), d.id('light'), cz.SHORTER_FACTOR
    # NOT A GOOD + box reads A GOOD + box; box + THE FIRE IS reads box + THE FIRE.
    assert d.units.pairs('NOT A GOOD') == {('NOT A GOOD', moon): pytest.approx(2.0 * half, abs=1 / 32)}
    assert d.units.pairs('THE FIRE IS') == {(light, 'THE FIRE IS'): pytest.approx(1.6 * half, abs=1 / 32)}
    # Never the end away from the box, and never down to one word.
    assert d.units.pairs('A GOOD DAY') == {} and d.units.pairs('NOT GOOD') == {}
    # A unit for the whole tile on that side wins outright.
    d = _with_units({('a good', 1, 'moon'): 2.0, ('not a good', 1, 'light'): 1.0})
    assert d.units.pairs('NOT A GOOD') == {('NOT A GOOD', d.id('light')): pytest.approx(1.0, abs=1 / 32)}


def test_units_also_say_a_phrase_with_you():
    # The bank's dictionary form says "one"; a tile says "you".
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir, 'scripts'))
    import build_circuits_units as bu
    assert bu.you_form('look before one leaps'.split()) == ['look', 'before', 'you', 'leap']
    assert bu.you_form('act ones age'.split()) == ['act', 'your', 'age']
    assert bu.you_form('beside oneself'.split()) == ['beside', 'yourself']
    # The number and the plural stay as they are.
    assert bu.you_form('back to square one'.split()) is None
    assert bu.you_form('the little ones'.split()) is None


def test_an_added_pair_outweighs_a_unit():
    b = board(blank_rows(['OVER THE', B, '']), [(0, 1)])
    d = _with_units({('over the', 1, 'moon'): 2.0})
    assert words(cz.solve(d, b, extra={('over the', d.id('boat')): 3.0})) == ['BOAT']


# --- the shipped file -----------------------------------------------------------

DATA_FILE = os.path.join(os.path.dirname(__file__), os.pardir, 'datasets', 'circuits_data.npz')


def _build_script():
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir, 'scripts'))
    import build_circuits_data
    return build_circuits_data


def test_dump_listing_keeps_only_the_newest_copy_of_each_part(tmp_path):
    build = _build_script()
    name = 'enwiki-latest-pages-articles-multistream{}.xml-p{}p{}.bz2'.format
    (tmp_path / 'wiki').mkdir()
    listing = tmp_path / 'wiki' / 'files.txt'
    listing.write_text('\n'.join([
        f'{name(1, 1, 100)} 5000000',
        f'{name(2, 101, 180)} 83',  # a dead link
        f'{name(2, 101, 190)} 4000000',  # an older dump's last part
        f'{name(2, 101, 200)} 4500000',
    ]) + '\n', encoding='utf-8')
    assert build.dump_parts(str(tmp_path)) == [(name(1, 1, 100), 5000000), (name(2, 101, 200), 4500000)]
    listing.write_text(f'{name(1, 1, 100)} 5000000\n{name(2, 90, 200)} 4500000\n', encoding='utf-8')
    with pytest.raises(SystemExit):
        build.dump_parts(str(tmp_path))


UNITS_FILE = os.path.join(os.path.dirname(__file__), os.pardir, 'datasets', 'circuits_units.npz')


@pytest.mark.skipif(not os.path.exists(UNITS_FILE), reason='circuits_units.npz not built yet')
def test_shipped_units_fit_the_shipped_data():
    # Built on this circuits_data.npz's vocabulary (a rebuild of one needs
    # the other), sorted for lookups, and every word a possible answer.
    shipped = cz.Data.from_file(DATA_FILE)
    units = cz.Units.from_file(UNITS_FILE)
    assert units.fits(shipped)
    assert len(units.ptr) == len(units.text) + 1 and units.ptr[-1] == len(units.ids) == len(units.w)
    assert np.all(np.diff(units.ptr) > 0) and np.all(units.text[1:] > units.text[:-1])
    assert np.all(shipped.flags[units.ids] & cz.ANSWER)


def test_units_built_on_another_vocabulary_are_left_out(tiny, capsys):
    import routes.circuits as rc
    from monitoring import alerts
    alerts.reset_throttle()
    assert rc._units(tiny) is None
    assert 'check=circuits_units_failed' in capsys.readouterr().out


@pytest.mark.skipif(not os.path.exists(DATA_FILE), reason='circuits_data.npz not built yet')
def test_shipped_data_passes_its_canaries_and_budget():
    build = _build_script()
    shipped = cz.Data.from_file(DATA_FILE)
    assert build.canaries(shipped) == []
    nbytes = sum(getattr(shipped, name).nbytes for name in cz.FIELDS)
    assert nbytes <= build.MAX_BYTES
    assert len(shipped.succ_ids) <= build.MAX_PAIRS
    assert len(shipped.succ_ids) == len(shipped.pred_ids)
    assert np.all(np.diff(shipped.succ_ptr) >= 0)


# --- the page (routes/circuits.py, templates/circuits.html) ---------------------

@pytest.fixture
def tiny(monkeypatch, data):
    """The tiny word data in place of the shipped file. conftest.py keeps
    every database cursor of routes/circuits.py failing."""
    import routes.circuits as rc
    monkeypatch.setattr(rc, '_static', {'data': data, 'failed_at': 0.0, 'version': None})
    return data


def _faq(html):
    import json
    import re
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    return next(d for d in map(json.loads, blocks) if d.get('@type') == 'FAQPage')


def test_page_shows_the_loaded_marker_and_says_unofficial(client, tiny):
    html = client.get('/circuits').get_data(as_text=True)
    # The hourly web probe expects this marker (datasets/health_web.yaml).
    assert 'id="cc-data-ok"' in html
    assert 'Unofficial helper. Not affiliated with or endorsed by Puzzmo or Yahoo.' in html


def test_page_says_when_the_data_is_unavailable(client, monkeypatch):
    import time
    import routes.circuits as rc
    monkeypatch.setattr(rc, '_static', {'data': None, 'failed_at': time.time(), 'version': None})
    html = client.get('/circuits').get_data(as_text=True)
    assert 'id="cc-data-ok"' not in html and 'The solver is unavailable right now' in html
    resp = client.post('/circuits', json={'cells': ['SNOW', B] + [''] * 13, 'arrows': [[0, 1]]})
    assert resp.status_code == 503


def test_faq_structured_data_parses_and_matches_the_visible_faq(client, tiny):
    import re
    html = client.get('/circuits').get_data(as_text=True)
    faq = _faq(html)
    visible = re.sub(r'<[^>]+>', '', re.sub(r'<script.*?</script>', '', html, flags=re.S))
    visible = ' '.join(visible.split())
    for q in faq['mainEntity']:
        assert q['name'] in visible
        assert q['acceptedAnswer']['text'] in visible


def test_page_credits_every_source(client, tiny):
    # The credits the sources' licences ask for (datasets/CIRCUITS_DATA.md).
    html = client.get('/circuits').get_data(as_text=True)
    for required in (
        'Wikipedia contributors', 'Wiktionary contributors', 'creativecommons.org/licenses/by-sa/4.0',
        'WordNet 3.0 Copyright 2006 by Princeton University', 'Wikidata',
        'creativecommons.org/publicdomain/zero/1.0', 'ENABLE', 'wordfreq', 'Robyn Speer', 'SUBTLEX',
        'Brysbaert', 'freely available', 'Google Books Ngrams', 'ConceptNet Numberbatch',
        'Luminoso Technologies', 'List of Dirty, Naughty, Obscene, and Otherwise Bad Words',
        'creativecommons.org/licenses/by/4.0',
    ):
        assert required in html, required


def test_the_public_page_never_names_the_admin_pages(client, tiny):
    html = client.get('/circuits').get_data(as_text=True)
    assert 'circuits_admin' not in html and 'circuitsApproveState' not in html


def test_players_are_never_told_how_boards_are_chosen(client, tiny):
    lowered = client.get('/circuits').get_data(as_text=True).lower()
    for hint in ('different players', 'another player', 'players agreed', 'for everyone',
                 'two players', '2 players', 'three players', '3 players', 'majority'):
        assert hint not in lowered, f'page hints at the threshold: {hint!r}'


def test_a_solve_through_the_route(client, tiny):
    cells = ['SNOW', B, 'ROOM', '', B, '', 'BATTLE', B, ''] + [''] * 6
    arrows = [[0, 1], [1, 2], [1, 4], [4, 7], [6, 7]]
    reply = client.post('/circuits', json={'cells': cells, 'arrows': arrows}).get_json()
    assert [b['word'] for b in reply['boxes']] == ['BALL', 'GAME', 'PLAN']
    assert reply['checked'] is False and reply['known_arrows'] is None
    assert 'solutions' not in reply
    # A kept word holds, and the rest is solved around it.
    reply = client.post('/circuits', json={'cells': cells, 'arrows': arrows, 'locked': {'4': 'show'}}).get_json()
    assert reply['boxes'][1]['word'] == 'SHOW' and reply['boxes'][1]['confidence'] == 'locked'
    # First letters from a Bolt narrow a box.
    reply = client.post('/circuits', json={'cells': ['SNOW', B] + [''] * 13, 'arrows': [[0, 1]],
                                           'starts': {'1': 's'}}).get_json()
    assert [b['word'] for b in reply['boxes']] == ['STORM']


def test_a_four_by_four_board_through_the_route(client, tiny):
    # SNOW [BALL] ROOM along the second row of a 4 by 4 grid, GAME under BALL.
    cells = [''] * 4 + ['SNOW', B, 'ROOM', ''] + ['', B, '', ''] + ['', 'PLAN', '', '']
    arrows = [[4, 5], [5, 6], [5, 9], [9, 13]]
    reply = client.post('/circuits', json={'rows': 4, 'cols': 4, 'cells': cells, 'arrows': arrows}).get_json()
    assert [b['word'] for b in reply['boxes']] == ['BALL', 'GAME']
    # The same cells sent without a shape are a 5 by 3 board: 15 cells, not 16.
    assert client.post('/circuits', json={'cells': cells, 'arrows': arrows}).status_code == 400


def test_a_five_by_four_board_through_the_route(client, tiny):
    # The same compounds a row lower on a 5 by 4 grid: PLAN is on the fifth row.
    cells = [''] * 8 + ['SNOW', B, 'ROOM', ''] + ['', B, '', ''] + ['', 'PLAN', '', '']
    arrows = [[8, 9], [9, 10], [9, 13], [13, 17]]
    reply = client.post('/circuits', json={'rows': 5, 'cols': 4, 'cells': cells, 'arrows': arrows}).get_json()
    assert [b['word'] for b in reply['boxes']] == ['BALL', 'GAME']
    # 20 cells are no 4 by 4 board.
    assert client.post('/circuits', json={'rows': 4, 'cols': 4, 'cells': cells, 'arrows': arrows}).status_code == 400


def test_a_six_by_six_board_through_the_route(client, tiny):
    # The same compounds in the middle of a 6 by 6 grid: any size up to 8 by 8
    # is a board.
    cells = [''] * 36
    cells[13], cells[14], cells[15], cells[20], cells[26] = 'SNOW', B, 'ROOM', B, 'PLAN'
    arrows = [[13, 14], [14, 15], [14, 20], [20, 26]]
    reply = client.post('/circuits', json={'rows': 6, 'cols': 6, 'cells': cells, 'arrows': arrows}).get_json()
    assert [b['word'] for b in reply['boxes']] == ['BALL', 'GAME']
    assert client.post('/circuits', json={'rows': 9, 'cols': 9, 'cells': [''] * 80 + [B], 'arrows': []}).status_code == 400


@pytest.mark.parametrize('body', [
    {'cells': ['SNOW'] * 15, 'arrows': []},                       # no box
    {'cells': ['SNOW', B] + [''] * 13, 'arrows': [[1, 0]]},       # an arrow pointing left
    {'cells': ['SN*W', B] + [''] * 13, 'arrows': [[0, 1]]},       # not letters or digits
    {'cells': ['SNOW', B] + [''] * 13, 'arrows': [[0, 1]], 'locked': {'0': 'ball'}},   # not a box
    {'cells': ['SNOW', B] + [''] * 13, 'arrows': [[0, 1]], 'locked': {'1': 'two words'}},
    {'cells': ['SNOW', B] + [''] * 13, 'arrows': [[0, 1]], 'locked': {'¹': 'ball'}},   # a digit int() refuses
    {'cells': ['SNOW', B] + [''] * 13, 'arrows': [[0, 1]], 'locked': {'١': 'ball'}},   # not an ASCII digit
    {'cells': ['SNOW', B] + [''] * 13, 'arrows': [[0, 1]], 'starts': {'1': 's1'}},     # letters only
    {'cells': ['SNOW', B] + [''] * 13, 'arrows': [[0, 1]], 'starts': {'0': 's'}},      # a box's
    {'cells': ['SNOW', B] + [''] * 79, 'arrows': [[0, 1]], 'rows': 9, 'cols': 9},      # bigger than a board can be
    {'cells': ['SNOW', B] + [''] * 13, 'arrows': [[0, 1]], 'rows': '5', 'cols': 3},    # not a number
    {'cells': ['SNOW', B] + [''] * 13, 'arrows': [[0, 1]], 'rows': 5.0, 'cols': 3.0},
    {'cells': ['SNOW', B] + [''] * 14, 'arrows': [[0, 1]], 'rows': 4, 'cols': True},
])
def test_bad_solves_are_400s(client, tiny, body):
    assert client.post('/circuits', json=body).status_code == 400
