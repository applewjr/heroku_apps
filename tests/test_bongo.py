"""The Bongo engine (functions/bongo.py): its rules, and that the board it
calls the best is the best, against a plain brute force on small trays.
Boards and word lists here are made up, never a real puzzle's."""

import random
import re
from collections import Counter

import pytest

from functions import bongo as bg

PLAIN = ['11111'] * 5
NO_LINE = [-1] * 5


def _board(tiles, grid=PLAIN, line=NO_LINE):
    """`tiles`: {'A': (how many, points)}."""
    return {'tiles': {ch: list(pair) for ch, pair in tiles.items()}, 'grid': list(grid), 'line': list(line)}


def _plan(board, words, common=(), **how):
    return bg.plan(bg.parse_board(board), bg.Lexicon(words, frozenset(common)), **how)


def _points(board, cells, is_common):
    """A word's points by the written rules, from its (letter, row, column)
    tiles; a small letter is the wild."""
    base = sum(0 if ch.islower() else board['tiles'][ch][1] * int(board['grid'][r][c]) for ch, r, c in cells)
    return -(-base * 13 // 10) if is_common else base


def _check(board, plan, common=()):
    """The plan's grid is a legal Bongo board, and scores what it says."""
    used = Counter(ch for row in plan['grid'] for ch in row if ch != '.')
    wild = [ch for ch in used if ch.islower()]
    assert sum(used[ch] for ch in wild) <= 1
    for ch, n in used.items():
        assert ch.islower() or n <= board['tiles'][ch][0]
    left = Counter(plan['left'])
    assert left == Counter({ch: n - used[ch] for ch, (n, _v) in board['tiles'].items()}) + Counter('' if wild else '*')
    total = 0
    for r, (row, entry) in enumerate(zip(plan['grid'], plan['rows'])):
        runs = [(m.group().lower(), m.start()) for m in re.finditer(r'[A-Za-z]+', row)]
        longer = [run for run in runs if len(run[0]) > 1]
        if entry is None:
            assert longer == []
            continue
        assert longer == [(entry['word'], entry['start'])]
        cells = [(row[c], r, c) for c in range(entry['start'], entry['start'] + len(entry['word']))]
        assert entry['points'] == _points(board, cells, entry['word'] in common)
        assert entry['common'] == (entry['word'] in common)
        total += entry['points']
    if plan['bonus']:
        cells = [(plan['grid'][r][c], r, c) for r, c in enumerate(board['line']) if c >= 0]
        assert ''.join(ch for ch, _r, _c in cells).lower() == plan['bonus']['word']
        assert plan['bonus']['points'] == _points(board, cells, plan['bonus']['word'] in common)
        total += plan['bonus']['points']
    assert total == plan['points'] <= plan['limit']


# --- the rules ------------------------------------------------------------------

def test_a_common_word_gets_30_percent_rounded_up():
    board = _board({'C': (1, 31), 'A': (1, 5), 'T': (1, 9)})
    assert _plan(board, ['cat'])['points'] == 45
    assert _plan(board, ['cat'], common=['cat'])['points'] == 59       # 58.5
    assert _plan(board, ['cat'], marks={'cat': True})['points'] == 59
    assert _plan(board, ['cat'], common=['cat'], marks={'cat': False})['points'] == 45


def test_a_word_goes_where_the_multipliers_help_most():
    board = _board({'C': (1, 30), 'A': (1, 5), 'T': (1, 10)}, grid=['11111', '11111', '11311', '21111', '11111'])
    plan = _plan(board, ['cat'])
    assert (plan['points'], plan['rows'][2]['start'], plan['status']) == (105, 2, 'best')
    _check(board, plan)


def test_the_wild_stands_for_any_letter_and_scores_nothing():
    board = _board({'C': (1, 30), 'A': (1, 5)}, grid=['11113'] + PLAIN[1:])
    plan = _plan(board, ['cat'])
    # Worth nothing even on the x3, so the word goes anywhere with C and A.
    assert plan['points'] == 35 and ''.join(plan['grid']).strip('.') == 'CAt'
    _check(board, plan)
    # Only one wild, and with no word at all every tile is left over.
    plan = _plan(_board({'T': (2, 9), 'C': (1, 30)}), ['cat', 'act'])
    assert (plan['status'], plan['left']) == ('best', 'T')
    plan = _plan(_board({'Z': (2, 9), 'C': (1, 30)}), ['cat'])
    assert (plan['status'], plan['left']) == ('no_words', 'CZZ*')


def test_the_bonus_word_scores_on_top_loose_tiles_and_all():
    # CAT down the line and across a row; the other two rows can only hold a
    # loose letter for it.
    board = _board({'C': (2, 30), 'A': (2, 5), 'T': (1, 10)}, line=[0, 0, 0, -1, -1])
    plan = _plan(board, ['cat'])
    assert plan['bonus']['word'] == 'cat' and plan['status'] == 'best'
    _check(board, plan)
    # Exactly as long as the line: four squares can't hold CAT.
    board['line'] = [0, 0, 0, 0, -1]
    assert _plan(board, ['cat'])['bonus'] is None


def test_refused_words_never_come_back():
    board = _board({'C': (1, 30), 'A': (1, 5), 'T': (1, 10)})
    assert _plan(board, ['cat', 'act'], exclude={'cat'})['rows'] != _plan(board, ['cat'])['rows']
    assert _plan(board, ['cat'], exclude={'cat'})['status'] == 'no_words'


def test_rare_words_are_tagged():
    board = _board({'C': (1, 30), 'A': (1, 5), 'T': (1, 10)})
    for zipf, rare in ((1.2, True), (4.5, False)):
        [word] = [w for w in _plan(board, ['cat'], popularity={'cat': zipf})['rows'] if w]
        assert (word['zipf'], word['rare']) == (zipf, rare)
    # Not one taken as commonly known: the two tags would argue.
    [word] = [w for w in _plan(board, ['cat'], common=['cat'], popularity={'cat': 1.2})['rows'] if w]
    assert word['common'] and not word['rare']


# --- the best board is the best -------------------------------------------------

POOL = ['cat', 'act', 'tea', 'eat', 'ate', 'tan', 'ant', 'net', 'ten', 'seat', 'east', 'neat', 'cane', 'scan',
        'cast', 'sane', 'stand', 'caste', 'dance', 'sand', 'den', 'end', 'aces']


def _brute(board, words, common):
    """The most points there are, by laying every word, loose tile and wild
    on every row. Shares no code with the engine."""
    line = board['line']
    need = [r for r in range(5) if line[r] >= 0]
    useful = set(''.join(words))

    def options(r, have):
        out = [([], 0, have)]
        for w in words:
            for start in range(5 - len(w) + 1):
                for wild in range(-1, len(w)):
                    left, cells = Counter(have), []
                    for p, ch in enumerate(w):
                        left['*' if p == wild else ch.upper()] -= 1
                        cells.append((ch if p == wild else ch.upper(), r, start + p))
                    if min(left.values()) >= 0:
                        out.append((cells, _points(board, cells, w in common), left))
        c = line[r]
        if c >= 0:      # a tile on its own on the line, touching nothing
            for cells, points, left in list(out):
                if {c - 1, c, c + 1} & {cc for _ch, _r, cc in cells}:
                    continue
                for tile in [t for t, n in left.items() if n]:
                    for ch in (useful if tile == '*' else tile):
                        out.append((cells + [(ch, r, c)], points, left - Counter(tile)))
        return out

    def go(r, have, laid, points):
        if r == 5:
            at = {(rr, c): ch for ch, rr, c in laid}
            if need and all((rr, line[rr]) in at for rr in need):
                cells = [(at[(rr, line[rr])], rr, line[rr]) for rr in need]
                word = ''.join(ch for ch, _r, _c in cells).lower()
                if word in words:
                    points += _points(board, cells, word in common)
            return points
        return max(go(r + 1, left, laid + cells, points + more) for cells, more, left in options(r, have))

    return go(0, Counter({**{ch: n for ch, (n, _v) in board['tiles'].items()}, '*': 1}), [], 0)


@pytest.mark.parametrize('seed', range(8))
def test_on_a_small_tray_the_board_is_the_best_there_is(seed):
    rng = random.Random(seed)
    words = sorted(rng.sample(POOL, 4))
    common = {w for w in words if rng.random() < .5}
    tiles = {}
    for ch in rng.choices('CATENSD', k=5):
        tiles[ch] = (tiles.get(ch, (0, 0))[0] + 1, tiles[ch][1] if ch in tiles else rng.randint(1, 60))
    grid = [''.join(rng.choice('1111123') for _ in range(5)) for _ in range(5)]
    n = rng.choice([3, 4])
    first, c, line = rng.randint(0, 5 - n), rng.randint(0, 4), [-1] * 5
    for r in range(first, first + n):
        line[r] = c
        c = min(4, max(0, c + rng.choice([-1, 0, 1])))
    board = _board(tiles, grid, line)
    plan = _plan(board, words, common, seconds=20)
    assert plan['points'] == _brute(board, words, common)
    assert plan['status'] in ('best', 'no_words')
    if plan['status'] == 'best':
        _check(board, plan, common)


def _full(seed):
    """A made-up day: five words' letters, made-up points, squares and line."""
    rng = random.Random(seed)
    tiles = {}
    for ch in sorted('STONEBRICKPLANTCLOUDMARSH'):
        tiles[ch] = (tiles.get(ch, (0, 0))[0] + 1, tiles[ch][1] if ch in tiles else rng.choice([5, 7, 10, 20, 35]))
    return _board(tiles, ['11112', '11111', '13111', '11111', '12111'], [1, 2, 2, 3, -1])


def test_a_whole_tray_gets_a_legal_board_even_with_no_time(bongo_lexicon):
    from data import word_pop
    board = _full(1)
    common = {bongo_lexicon.word(i) for i in range(len(bongo_lexicon)) if bongo_lexicon.common[i]}
    for seconds in (0, 1):
        plan = bg.plan(bg.parse_board(board), bongo_lexicon, word_pop, seconds=seconds)
        assert plan['points'] > 0 and sum(1 for w in plan['rows'] if w) == 5
        _check(board, plan, common)


def test_the_clock_stops_the_search(bongo_lexicon, monkeypatch):
    # Every look at the clock takes a second, so it can't stop in time to
    # prove anything; what it has found is still a board.
    now = [0.0]

    def clock():
        now[0] += 1.0
        return now[0]

    monkeypatch.setattr(bg, '_clock', clock)
    plan = bg.plan(bg.parse_board(_full(2)), bongo_lexicon, seconds=3)
    assert plan['status'] == 'found' and 0 < plan['points'] < plan['limit'] and now[0] < 60


# --- boards in and out ------------------------------------------------------------

def test_a_board_reads_back_the_same():
    data = _full(3)
    board = bg.parse_board(data)
    text = bg.board_text(board)
    assert bg.board_data(board) == data and bg.board_data(bg.text_board(text)) == data
    assert text.endswith('/11112/11111/13111/11111/12111/23340') and bg.is_full(board)
    # The same board, its letters typed in another order.
    shuffled = dict(data, tiles=dict(reversed(list(data['tiles'].items()))))
    assert bg.board_text(bg.parse_board(shuffled)) == text
    # The longest text there is fits the column (mysql_tables/bongo_boards.sql).
    wide = _board({chr(65 + i): (1, 200) for i in range(bg.TILES)}, line=[4] * 5)
    assert len(bg.board_text(bg.parse_board(wide))) == 210


@pytest.mark.parametrize('change', [
    {'grid': PLAIN},                                    # no multiplier
    {'line': NO_LINE},                                  # no bonus line
    {'tiles': {'A': [24, 5]}},                          # a letter short
])
def test_a_board_missing_something_is_not_full(change):
    assert not bg.is_full(bg.parse_board(dict(_full(1), **change)))


@pytest.mark.parametrize('change, why', [
    ({'tiles': {}}, 'tiles'), ({'tiles': None}, 'tiles'), ({'tiles': {'a': [1, 5]}}, 'letters A to Z'),
    ({'tiles': {'AB': [1, 5]}}, 'letters A to Z'), ({'tiles': {'A': [0, 5]}}, 'A needs'),
    ({'tiles': {'A': [1, 0]}}, 'A needs'), ({'tiles': {'A': [1, 201]}}, 'A needs'),
    ({'tiles': {'A': [True, 5]}}, 'A needs'), ({'tiles': {'A': [1, 5.5]}}, 'A needs'),
    ({'tiles': {'A': [20, 5], 'B': [20, 5]}}, '25 letters'),
    ({'grid': PLAIN[:4]}, '5 rows'), ({'grid': ['11411'] + PLAIN[1:]}, '5 rows'), ({'grid': '11111'}, '5 rows'),
    ({'line': [0, 1]}, 'bonus line'), ({'line': [0, 0, 5, -1, -1]}, 'bonus line'),
    ({'line': [0, 0, -1, 0, 0]}, 'in a row'), ({'line': [0, 0, -1, -1, -1]}, 'in a row'),
])
def test_bad_boards(change, why):
    with pytest.raises(bg.BoardError, match=why):
        bg.parse_board(dict(_full(1), **change))


@pytest.mark.parametrize('text', [None, '', 'junk', 'A1x5', 'A1x5/11111/11111/11111/11111/11111/1111',
                                  'A1x5/11111/11111/11111/11111/11111/99999', 'A1x5 A1x5/' + '/'.join(PLAIN) + '/11100',
                                  '/' + '/'.join(PLAIN) + '/11100', 'Ax5/' + '/'.join(PLAIN) + '/11100'])
def test_bad_board_text(text):
    with pytest.raises(bg.BoardError):
        bg.text_board(text)


# --- the word lists ---------------------------------------------------------------

def test_the_word_list_keeps_what_a_row_can_hold():
    lexicon = bg.Lexicon(['cat', 'at', 'stones', 'stone', "can't", 'CAT', None, 'caf\xe9'], frozenset(['cat']))
    assert len(lexicon) == 2 and 'cat' in lexicon and 'stone' in lexicon
    for other in ('at', 'stones', 'ca', 'catt', '', None, 'zzz', 'caf\xe9'):
        assert other not in lexicon
    assert lexicon.common.tolist() == [True, False]
    # Marking words changes a copy.
    assert lexicon.marked({'stone': True, 'zzz': True}).common.tolist() == [True, True]
    assert lexicon.common.tolist() == [True, False]


def test_the_common_words_file():
    # Built from SCOWL by scripts/build_bongo_common.py.
    import os

    from data import data_folder
    common = bg.load_common(os.path.join(data_folder, 'bongo_common.txt'))
    assert len(common) == 7331 and all(re.fullmatch('[a-z]{3,5}', w) for w in common)
    assert {'cat', 'house'} <= common and not {'aalii', 'xysti'} & common
