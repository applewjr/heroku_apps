"""The Connections solver (functions/connections.py) and its page (/connections).

The engine runs on made-up data here: sixteen dictionary words in four
made-up groups (fruit, animals, trees, instruments) with hand-set vectors,
synonyms and pairs, never a real puzzle's. Its count is checked against a
slow enumeration that applies the game's rules directly. Nothing reaches a
database (conftest.py keeps /connections off it).
"""

import itertools
import json
import math
import random
import re
from datetime import date
from html import unescape

import numpy as np
import pytest

from functions import connections as cn
from tests.test_four_by_three import FakePairs, FakeWords

GROUP_WORDS = [('APPLE', 'PEAR', 'PLUM', 'GRAPE'), ('DOG', 'CAT', 'HORSE', 'COW'),
               ('OAK', 'PINE', 'ELM', 'BIRCH'), ('PIANO', 'GUITAR', 'VIOLIN', 'DRUM')]
BOARD = [w for g in GROUP_WORDS for w in g]
TRUTH = {frozenset(g) for g in GROUP_WORDS}


def _vectors(dims=8):
    """Each made-up group sits on its own direction; its words differ a little."""
    eye = np.eye(dims)
    out = {}
    for k, group in enumerate(GROUP_WORDS):
        for j, w in enumerate(group):
            out[w.lower()] = eye[k] + 0.3 * eye[4 + j]
    return out


@pytest.fixture
def words():
    return FakeWords(_vectors())


def _signals(words, tiles=BOARD, pairs=None, seed=3, sounds=None):
    tiles = list(tiles)
    random.Random(seed).shuffle(tiles)
    return cn.Signals.build(cn.parse_board(tiles), words, pairs, sounds)


def _groups(result):
    return {frozenset(g['tiles']) for g in result['groups']}


def _at(signals, ws):
    at = {t: i for i, t in enumerate(signals.tiles)}
    return tuple(at[w] for w in ws)


# --- the slow way: every split, checked against the game's rules ------------------

def _splits(tiles, allowed):
    """Every split of `tiles` (positions, in order) into groups whose index
    is in `allowed`, as tuples of group indexes."""
    if not tiles:
        yield ()
        return
    first = tiles[0]
    for three in itertools.combinations(tiles[1:], 3):
        g = cn.group_index((first,) + three)
        if g in allowed:
            rest = tuple(t for t in tiles if t not in (first,) + three)
            for more in _splits(rest, allowed):
                yield (g,) + more


def _sets(split):
    return [frozenset(cn.GROUP_TILES[g].tolist()) for g in split]


def _meets(split, kind, guess):
    """Does a split fit what the game said about a guess (a frozenset of four
    positions)? Straight from the rules."""
    groups = _sets(split)
    if kind in ('group', 'right'):
        return guess in groups
    if kind in ('wrong', 'no'):
        return guess not in groups
    raise ValueError(kind)


def _brute(scores, steps, fixed=frozenset()):
    """(total weight, share per group) over every split, by enumeration.
    fixed: a group every split has (so only the other twelve tiles are
    enumerated, 5,775 splits)."""
    free = tuple(t for t in range(cn.TILES) if not any(t in cn.GROUP_TILES[g] for g in fixed))
    allowed = set(range(cn.NGROUPS))
    shares = np.zeros(cn.NGROUPS)
    total = 0.0
    for rest in _splits(free, allowed):
        split = tuple(fixed) + rest
        if all(_meets(split, kind, frozenset(guess)) for kind, guess in steps):
            w = math.exp(sum(scores[g] for g in split))
            total += w
            for g in split:
                shares[g] += w
    return total, (shares / total if total else shares)


def _engine(scores, steps, fixed=()):
    """The engine's own count for the same constraints."""
    cons = cn._Constraints()
    for g in fixed:
        cons.add('group', int(cn.GROUP_MASKS[g]))
    for kind, guess in steps:
        cons.add(kind, cn.mask_of(guess))
    if not cons.allowed.any():
        return 0.0, np.zeros(cn.NGROUPS)
    a = cn._weights(np.asarray(scores), cons.allowed)
    _z8, z12, z = cn._count(a)
    top = np.asarray(scores)[cons.allowed].max()
    total = z * math.exp(cn.GROUPS * top)
    return total, (cn._shares(a, z12, z) if z > 0 else np.zeros(cn.NGROUPS))


# --- the tables ---------------------------------------------------------------------

def test_the_count_tables_split_each_set_once_from_its_first_word():
    assert cn.NGROUPS == 1820 and cn._L8_G.shape == (12870, 35) and cn._L12_H.shape == (1820, 165)
    for r in (0, 1, 777, 12869):
        m = int(cn._MASKS8[r])
        low = m & -m
        seen = set()
        for g, rest in zip(cn._L8_G[r], cn._L8_R[r]):
            gm, rm = int(cn.GROUP_MASKS[g]), int(cn.GROUP_MASKS[rest])
            assert gm & low and gm | rm == m and not gm & rm
            seen.add(gm)
        assert len(seen) == 35
    for g in (0, 454, 1819):
        m = cn.FULL ^ int(cn.GROUP_MASKS[g])
        low = m & -m
        for h, r8 in zip(cn._L12_H[g], cn._L12_R[g]):
            hm = int(cn.GROUP_MASKS[h])
            assert hm & low and hm | int(cn._MASKS8[r8]) == m and not hm & int(cn._MASKS8[r8])
    assert all(cn.GROUP_TILES[g][0] == 0 for g in cn._FIRST) and len(cn._FIRST) == 455


def test_the_tables_stay_small():
    arrays = [v for v in vars(cn).values() if isinstance(v, np.ndarray)]
    assert sum(a.nbytes for a in arrays) < 5 * 2 ** 20


def test_with_every_weight_one_it_counts_every_split():
    ones = np.zeros(cn.NGROUPS)
    assert _engine(ones, [])[0] == pytest.approx(2627625)
    # A group known: the other twelve words split 5,775 ways; two known, 35.
    assert _engine(ones, [], fixed=(0,))[0] == pytest.approx(5775)
    other = cn.group_index((4, 5, 6, 7))
    assert _engine(ones, [], fixed=(0, other))[0] == pytest.approx(35)


def test_shares_match_every_split_counted_one_by_one():
    rng = np.random.default_rng(7)
    for seed in range(3):
        scores = rng.normal(scale=2.0, size=cn.NGROUPS)
        fixed = (int(rng.integers(cn.NGROUPS)),)
        total, shares = _brute(scores, [], fixed)
        e_total, e_shares = _engine(scores, [], fixed)
        assert e_total == pytest.approx(total, rel=1e-9)
        assert np.allclose(e_shares, shares, atol=1e-9)
        assert e_shares.sum() == pytest.approx(cn.GROUPS)


def test_shares_on_a_whole_board_of_few_groups_match_the_slow_way():
    # All sixteen words free, with only a few hundred groups allowed (one
    # whole answer among them), so the splits can be listed.
    rng = np.random.default_rng(3)
    planted = [cn.group_index(range(4 * k, 4 * k + 4)) for k in range(4)]
    allowed = set(rng.choice(cn.NGROUPS, 250, replace=False).tolist()) | set(planted)
    scores = rng.normal(size=cn.NGROUPS)
    splits = list(_splits(tuple(range(cn.TILES)), allowed))
    weights = np.array([math.exp(sum(scores[g] for g in s)) for s in splits])
    shares = np.zeros(cn.NGROUPS)
    for s, w in zip(splits, weights):
        shares[list(s)] += w
    mask = np.zeros(cn.NGROUPS, dtype=bool)
    mask[list(allowed)] = True
    log_z, engine = cn.shares(scores, allowed=mask)
    assert log_z == pytest.approx(math.log(weights.sum()))
    assert np.allclose(engine, shares / weights.sum(), atol=1e-9)


def _rows_and_columns():
    rows = [cn.group_index(range(4 * k, 4 * k + 4)) for k in range(4)]
    columns = [cn.group_index(range(k, 16, 4)) for k in range(4)]
    return rows, columns


def test_shares_for_tuning_count_every_score_as_it_is():
    # Two splits only: the rows, every group scoring 0, and the columns, one
    # group scoring 300 and the rest -200. The rows win by exp(300); a floor
    # under each group's weight would hand it to the columns.
    rows, columns = _rows_and_columns()
    allowed = np.zeros(cn.NGROUPS, dtype=bool)
    allowed[rows + columns] = True
    scores = np.zeros(cn.NGROUPS)
    scores[columns] = [300.0, -200.0, -200.0, -200.0]
    log_z, shares = cn.shares(scores, allowed=allowed)
    assert log_z == pytest.approx(0.0, abs=1e-9)
    assert np.allclose(shares[rows], 1.0) and np.allclose(shares[columns], 0.0)


def test_shares_for_tuning_refuse_groups_that_make_no_split():
    rows, _columns = _rows_and_columns()
    scores = np.zeros(cn.NGROUPS)
    for groups in ([], rows[:1], rows[:3]):
        allowed = np.zeros(cn.NGROUPS, dtype=bool)
        allowed[groups] = True
        with pytest.raises(ValueError):
            cn.shares(scores, allowed=allowed)
    # Exactly one split is still a split.
    allowed = np.zeros(cn.NGROUPS, dtype=bool)
    allowed[rows] = True
    log_z, shares = cn.shares(np.arange(cn.NGROUPS, dtype=float), allowed=allowed)
    assert log_z == pytest.approx(sum(rows)) and np.allclose(shares[rows], 1.0)


# --- marks ---------------------------------------------------------------------------

def _random_guess(rng, free):
    return tuple(sorted(rng.sample(free, 4)))


def test_what_each_mark_allows_matches_the_rules():
    rng = random.Random(11)
    nrng = np.random.default_rng(11)
    fixed = (cn.group_index((0, 5, 10, 15)),)
    free = [t for t in range(cn.TILES) if t not in (0, 5, 10, 15)]
    for kinds in (('right',), ('wrong',), ('wrong', 'wrong'), ('right', 'wrong'), ('right', 'right'),
                  ('right', 'wrong', 'wrong')):
        for _ in range(3):
            scores = nrng.normal(size=cn.NGROUPS)
            steps = [(kind, _random_guess(rng, free)) for kind in kinds]
            # 'right' as the engine takes it: the group, and nothing overlapping.
            engine_steps = [('group' if kind == 'right' else kind, g) for kind, g in steps]
            total, shares = _brute(scores, steps, fixed)
            e_total, e_shares = _engine(scores, engine_steps, fixed)
            assert e_total == pytest.approx(total, rel=1e-9, abs=1e-12), steps
            assert np.allclose(e_shares, shares, atol=1e-9), steps


# --- solving ------------------------------------------------------------------------

def _planted(strength=4.0, seed=0):
    """Signals where the four made-up groups score high, with noise."""
    rng = np.random.default_rng(seed)
    feats = rng.normal(scale=0.01, size=(cn.NGROUPS, cn.NF))
    for k in range(4):
        feats[cn.group_index(range(4 * k, 4 * k + 4)), 0] += strength / cn.DEFAULT_WEIGHTS[0]
    return cn.Signals(BOARD, feats)


def test_a_clear_board_is_solved_and_sure(words):
    result = cn.solve(_signals(words), cn.DEFAULT_WEIGHTS)
    assert _groups(result) == TRUTH
    assert all(g['label'] == 'sure' for g in result['groups'])
    assert result['dropped'] == [] and result['mistakes'] == 0
    assert result['known'] == [True] * 16 and result['answer_p'] > 0.9


def test_the_rows_cover_the_board_and_the_first_is_the_surest_group():
    signals = _planted(strength=1.0, seed=4)
    result = cn.solve(signals, cn.DEFAULT_WEIGHTS)
    rows = [frozenset(g['tiles']) for g in result['groups']]
    assert len(set().union(*rows)) == 16 and sum(len(r) for r in rows) == 16
    log_z, shares = cn.shares(signals.feats @ np.asarray(cn.DEFAULT_WEIGHTS))
    best = int(np.argmax(shares))
    assert rows[0] == frozenset(BOARD[t] for t in cn.GROUP_TILES[best])
    assert result['groups'][0]['p'] == pytest.approx(shares[best], abs=1e-3)


def test_unsure_groups_offer_alternatives_sharing_three_words():
    signals = _planted(strength=8.0, seed=1)
    # A rival answer nearly as good: three fruit and a dog, and the grape
    # with the other animals.
    signals.feats[cn.group_index((0, 1, 2, 4)), 0] += 7.5 / cn.DEFAULT_WEIGHTS[0]
    signals.feats[cn.group_index((3, 5, 6, 7)), 0] += 8.0 / cn.DEFAULT_WEIGHTS[0]
    result = cn.solve(signals, cn.DEFAULT_WEIGHTS)
    fruit = next(g for g in result['groups'] if 'APPLE' in g['tiles'])
    assert fruit['label'] in ('likely', 'guess')
    assert any(set(a['tiles']) in (set(GROUP_WORDS[0]), {'APPLE', 'PEAR', 'PLUM', 'DOG'})
               for a in fruit['alternatives'])
    for g in result['groups']:
        assert len(g['alternatives']) <= cn.ALTERNATIVES
        for alt in g['alternatives']:
            assert len(set(alt['tiles']) & set(g['tiles'])) == 3 and alt['p'] >= cn.ALTERNATIVE_MIN


def test_a_right_mark_is_kept_and_listed_first():
    signals = _planted(strength=0.3, seed=2)
    group = (0, 4, 8, 12)        # a made-up "real" group the scores don't favour
    result = cn.solve(signals, cn.DEFAULT_WEIGHTS, marks=[(group, 'right')])
    first = result['groups'][0]
    assert set(first['tiles']) == {BOARD[t] for t in group} and first['label'] == 'yours'
    assert result['mistakes'] == 0


def test_known_groups_win_and_the_last_one_is_left_over():
    signals = _planted(seed=5)
    answer = [(0, 4, 8, 12), (1, 5, 9, 13), (2, 6, 10, 14)]
    result = cn.solve(signals, cn.DEFAULT_WEIGHTS, fixed={cn.mask_of(g): 'players' for g in answer})
    labels = {frozenset(g['tiles']): g['label'] for g in result['groups']}
    words = lambda g: frozenset(BOARD[t] for t in g)
    assert labels == {**{words(g): 'players' for g in answer}, words((3, 7, 11, 15)): 'left'}
    checked = cn.solve(signals, cn.DEFAULT_WEIGHTS, fixed={cn.mask_of(g): 'checked' for g in answer},
                       names={cn.mask_of(answer[0]): 'Firsts of each'},
                       colors={cn.mask_of(answer[0]): 'purple'})
    named = next(g for g in checked['groups'] if set(g['tiles']) == words(answer[0]))
    assert named['label'] == 'checked' and named['theme'] == 'Firsts of each' and named['color'] == 'purple'
    assert [g['label'] for g in checked['groups']] == ['checked'] * 3 + ['left']


def test_a_wrong_guess_only_says_those_four_are_not_a_group():
    signals = _planted(seed=6)
    # Three fruit and a dog: the fruit group can still be.
    result = cn.solve(signals, cn.DEFAULT_WEIGHTS, marks=[((0, 1, 2, 4), 'wrong')])
    assert _groups(result) == TRUTH and result['dropped'] == [] and result['mistakes'] == 1
    result = cn.solve(signals, cn.DEFAULT_WEIGHTS, marks=[((0, 1, 2, 3), 'wrong')])
    assert frozenset(GROUP_WORDS[0]) not in _groups(result)


def test_a_mark_that_contradicts_the_ones_before_is_left_out():
    signals = _planted(seed=8)
    group = (0, 1, 2, 3)
    result = cn.solve(signals, cn.DEFAULT_WEIGHTS, marks=[(group, 'right'), (group, 'wrong'),
                                                         ((0, 1, 2, 4), 'right')])
    # Wrong on a group already right can't be; nor can a second group
    # sharing three of its words.
    assert result['dropped'] == [1, 2] and frozenset(GROUP_WORDS[0]) in _groups(result)
    assert result['mistakes'] == 0


def test_refused_groups_are_never_suggested():
    signals = _planted(seed=10)
    bad = cn.mask_of((0, 1, 2, 3))
    assert frozenset(GROUP_WORDS[0]) not in _groups(cn.solve(signals, cn.DEFAULT_WEIGHTS, refused={bad}))


def test_a_mark_must_be_four_different_words():
    signals = _planted()
    for positions in ((0, 1, 2), (0, 1, 2, 2), (0, 1, 2, 16), (0, 1, 2, 3, 4), (0, 1, 2, 3, 3), (-1, 0, 1, 2)):
        for verdict in cn.MARK_VERDICTS:
            with pytest.raises(ValueError):
                cn.solve(signals, cn.DEFAULT_WEIGHTS, marks=[(positions, verdict)])
    # A player's mark is right or wrong; nothing else.
    for verdict in ('maybe', 'no', None):
        with pytest.raises(ValueError):
            cn.solve(signals, cn.DEFAULT_WEIGHTS, marks=[((0, 1, 2, 3), verdict)])
    # Four different positions in any order are a mark.
    result = cn.solve(signals, cn.DEFAULT_WEIGHTS, marks=[((3, 0, 2, 1), 'right')])
    assert set(result['groups'][0]['tiles']) == set(GROUP_WORDS[0]) and result['groups'][0]['label'] == 'yours'


def test_the_first_pass_is_compact(words):
    top = cn.first_pass(_signals(words), cn.DEFAULT_WEIGHTS)
    assert {frozenset(g[:4]) for g in top['groups']} == TRUTH
    assert all(g[4] == 'sure' for g in top['groups'])
    assert len(json.dumps(top)) < 1000


# --- the board ----------------------------------------------------------------------

def test_a_board_is_sixteen_different_words_in_capitals():
    tiles = ['  ice  cream', "rock 'n' roll", 'T-SHIRT', '4x4', 'don’t', 'who?', 'pie (a)'] + [
        f'w{i}' for i in range(9)]
    assert cn.parse_board(tiles)[:7] == ('ICE CREAM', "ROCK 'N' ROLL", 'T-SHIRT', '4X4', "DON'T", 'WHO?', 'PIE (A)')


@pytest.mark.parametrize('tiles', [
    None, 'sixteen words', ['A'] * 16, BOARD[:15], BOARD[:15] + [''], BOARD[:15] + ['X' * 41],
    BOARD[:15] + ['<b>'], BOARD[:15] + ['--'], BOARD[:15] + [9], BOARD[:15] + ['apple'], BOARD + ['EXTRA'],
    BOARD[:15] + ['A, B'], BOARD[:15] + ['A|B'], BOARD[:15] + ['A;B'], BOARD[:15] + ['\U0001f35e'],
])
def test_bad_boards_are_refused(tiles):
    with pytest.raises(cn.BoardError):
        cn.parse_board(tiles)


def test_a_board_is_the_same_board_in_any_order():
    assert cn.board_key(BOARD) == cn.board_key(list(reversed(BOARD)))
    assert cn.board_key(BOARD) != cn.board_key(BOARD[:15] + ['NEW'])


def test_puzzle_numbers_count_from_the_first_puzzle():
    assert cn.puzzle_number(date(2023, 6, 12)) == 1
    assert cn.puzzle_number(date(2026, 12, 16)) == 1284
    assert cn.puzzle_label(date(2026, 12, 16)) == 'Connections #1284, Wednesday, December 16'


# --- what the data says --------------------------------------------------------------

def test_words_the_data_lacks(words):
    signals = _signals(words, ['ZZZ' if t == 'DRUM' else t for t in BOARD])
    assert signals.known[signals.tiles.index('ZZZ')] is False
    tiles = ['APPLE PEAR' if t == 'APPLE' else '4X4' if t == 'PEAR' else t for t in BOARD]
    signals = _signals(words, tiles)
    assert signals.known[signals.tiles.index('APPLE PEAR')] is True
    assert signals.known[signals.tiles.index('4X4')] is False
    assert cn.solve(signals, cn.DEFAULT_WEIGHTS)['tiles'] == list(signals.tiles)


def test_a_plural_the_data_lacks_reads_as_its_singular(words):
    signals = _signals(words, ['PEARS' if t == 'PEAR' else t for t in BOARD])
    assert signals.known[signals.tiles.index('PEARS')] is True


def _group(signals, ws):
    return cn.group_index(_at(signals, ws))


def test_synonyms_and_families_count_by_pairs():
    words = FakeWords(_vectors(), synonyms={'dog': ['cat', 'horse']}, related={'oak': ['pine']})
    signals = _signals(words)
    col = cn.FEATURES.index
    assert signals.feats[_group(signals, GROUP_WORDS[1]), col('syn')] == pytest.approx(2 / 6)
    assert signals.feats[_group(signals, GROUP_WORDS[2]), col('family')] == pytest.approx(1 / 6)
    assert signals.feats[_group(signals, GROUP_WORDS[0]), col('syn')] == 0


def test_a_shared_partner_names_the_theme_but_never_on_a_guess(words):
    trees = [w.lower() for w in GROUP_WORDS[2]]
    pairs = FakePairs([(w, 'cone', 9.0) for w in trees] + [('apple', 'cone', 1.0)])
    result = cn.solve(_signals(words, pairs=pairs), cn.DEFAULT_WEIGHTS)
    themes = {frozenset(g['tiles']): g['theme'] for g in result['groups']}
    assert themes[frozenset(GROUP_WORDS[2])] == '___ CONE'
    assert themes[frozenset(GROUP_WORDS[0])] is None
    before = FakePairs([('pine', w, 9.0) for w in trees])
    result = cn.solve(_signals(words, pairs=before), cn.DEFAULT_WEIGHTS)
    assert next(g['theme'] for g in result['groups'] if 'ELM' in g['tiles']) == 'PINE ___'
    guesses = cn.solve(_signals(words, pairs=pairs), np.asarray(cn.DEFAULT_WEIGHTS) * 0.01)
    assert all(g['theme'] is None for g in guesses['groups'] if g['label'] == 'guess')


def test_a_strong_shared_partner_counts_even_far_down_each_list(words):
    # Each tree has 30 stronger partners of its own, so GLUE ranks low in all
    # four lists, but its pairs with them are strong.
    trees = [w.lower() for w in GROUP_WORDS[2]]
    others = [(w, f'{w}{k:02d}', 6.0) for w in trees for k in range(30)]
    glue = [(w, 'glue', 4.0) for w in trees] + [('dog', 'glue', 1.0), ('cat', 'glue', 2.0),
                                                ('horse', 'glue', 2.0), ('cow', 'glue', 3.0)]
    signals = _signals(words, pairs=FakePairs(others + glue))
    col = cn.FEATURES.index
    assert signals.feats[_group(signals, GROUP_WORDS[2]), col('partner')] < 0.2
    assert signals.feats[_group(signals, GROUP_WORDS[2]), col('partner_weight')] == pytest.approx(0.5)
    # The weakest of the four pairs is what counts; no shared partner, nothing.
    assert signals.feats[_group(signals, GROUP_WORDS[1]), col('partner_weight')] == pytest.approx(1 / 8)
    assert signals.feats[_group(signals, GROUP_WORDS[0]), col('partner_weight')] == 0


def _sound_words():
    """The test words, and made-up sound-alikes of three fruit and a dog that
    sit together in a direction of their own: alike in meaning only once
    swapped in."""
    vectors = {w: np.append(v, 0.0) for w, v in _vectors().items()}
    for k, w in enumerate(('appel', 'pair', 'plumb', 'dawg')):
        vectors[w] = np.eye(9)[8] + 0.1 * np.eye(9)[4 + k]
    return FakeWords(vectors)


SOUNDS = {'apple': ('appel',), 'pear': ('pair',), 'plum': ('plumb',), 'dog': ('dawg',)}


def test_sound_alikes_bring_a_group_together():
    signals = _signals(_sound_words(), sounds=SOUNDS)
    assert len(cn.DEFAULT_WEIGHTS) == cn.NF == signals.feats.shape[1]
    sound = lambda ws: signals.feats[_group(signals, ws), cn.FEATURES.index('sound')]
    assert sound(('APPLE', 'PEAR', 'PLUM', 'DOG')) > 1
    # Swaps that pull a close group apart are no gain.
    assert sound(('APPLE', 'PEAR', 'PLUM', 'GRAPE')) == 0
    # Two swaps alone are no sign, and no swap is nothing.
    assert sound(('APPLE', 'PEAR', 'CAT', 'COW')) == 0
    assert sound(('OAK', 'PINE', 'ELM', 'BIRCH')) == 0


def test_without_sound_alikes_the_signals_are_as_before():
    words = _sound_words()
    plain = _signals(words)
    assert not plain.feats[:, cn.FEATURES.index('sound')].any()
    others = [i for i, f in enumerate(cn.FEATURES) if f != 'sound']
    assert np.array_equal(_signals(words, sounds=SOUNDS).feats[:, others], plain.feats[:, others])
    assert np.array_equal(_signals(words, sounds={'yak': ('yack',)}).feats, plain.feats)


def test_weights_code_tells_weights_apart():
    assert cn.weights_code(cn.DEFAULT_WEIGHTS) == cn.weights_code(list(cn.DEFAULT_WEIGHTS))
    assert cn.weights_code(cn.DEFAULT_WEIGHTS) != cn.weights_code(np.asarray(cn.DEFAULT_WEIGHTS) * 1.01)


# --- the page -------------------------------------------------------------------------

def _faq(html):
    blocks = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]
    return next(b for b in blocks if b.get('@type') == 'FAQPage')


def _visible(html):
    text = re.sub(r'<[^>]+>', '', re.sub(r'<(script|style).*?</\1>', '', html, flags=re.S))
    return ' '.join(unescape(text).split())


def test_page_shows_the_marker_and_says_unofficial(client):
    html = client.get('/connections').get_data(as_text=True)
    # The hourly web probe expects this marker (datasets/health_web.yaml).
    assert 'id="con-data-ok"' in html
    assert 'Not affiliated with or endorsed by The New York Times' in html
    assert 'https://www.nytimes.com/games/connections' in html


def test_faq_structured_data_parses_and_matches_the_visible_faq(client):
    html = client.get('/connections').get_data(as_text=True)
    faq = _faq(html)
    visible = _visible(html)
    assert len(faq['mainEntity']) >= 8
    for q in faq['mainEntity']:
        assert q['name'] in visible
        assert ' '.join(q['acceptedAnswer']['text'].split()) in visible
    answers = ' '.join(q['acceptedAnswer']['text'] for q in faq['mainEntity'])
    assert 'midnight where you are' in answers and 'Four mistakes' in answers


def test_faq_leaves_out_shared_boards_when_they_are_off(client, monkeypatch):
    import routes.connections as rt
    on = len(_faq(client.get('/connections').get_data(as_text=True))['mainEntity'])
    monkeypatch.setattr(rt, 'CONNECTIONS_BOARDS_LIVE', False)
    html = client.get('/connections').get_data(as_text=True)
    assert len(_faq(html)['mainEntity']) == on - 1 and 'id="con-shared"' not in html


def test_the_title_has_no_date_to_go_stale(client):
    title = re.search(r'<title>(.*?)</title>', client.get('/connections').get_data(as_text=True), re.S).group(1)
    assert 'Connections' in title and not re.search(r'\d|January|February|March|April|May|June|July|August|'
                                                    r'September|October|November|December', title)


def test_the_page_never_tells_players_to_hurry(client):
    html = client.get('/connections').get_data(as_text=True).lower()
    for word in ('hurry', 'faster', 'quickly', 'speed', 'against the clock'):
        assert word not in html, f'the page mentions {word!r}'


def test_players_are_never_told_how_boards_or_answers_are_decided(client):
    lowered = client.get('/connections').get_data(as_text=True).lower()
    for hint in ('different players', 'another player', 'players agreed', 'for everyone',
                 'two players', '2 players', 'three players', '3 players', 'majority', 'networks'):
        assert hint not in lowered, f'page hints at a threshold: {hint!r}'


def test_the_public_page_never_names_the_admin_pages(client):
    html = client.get('/connections').get_data(as_text=True)
    assert 'connections_admin' not in html and 'ApproveState' not in html and 'ApprovePending' not in html


def test_the_page_is_tagged_beta_and_listed(client):
    html = client.get('/connections').get_data(as_text=True)
    h1 = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.S).group(1)
    assert 'Beta' in h1
    assert 'href="/connections"' in client.get('/').get_data(as_text=True)
    assert '/connections</loc>' in client.get('/sitemap.xml').get_data(as_text=True)


PAGE_BOARD = [w for g in GROUP_WORDS for w in g]


def test_a_solve_through_the_route(client):
    resp = client.post('/connections', json={'tiles': list(reversed(PAGE_BOARD))})
    assert resp.status_code == 200
    result = resp.get_json()
    assert result['checked'] is False and {frozenset(g['tiles']) for g in result['groups']} == TRUTH
    marked = client.post('/connections', json={'tiles': PAGE_BOARD, 'marks': [
        {'tiles': ['OAK', 'PINE', 'ELM', 'BIRCH'], 'verdict': 'right'},
        {'tiles': ['APPLE', 'PEAR', 'PLUM', 'DOG'], 'verdict': 'wrong'}]}).get_json()
    assert next(g for g in marked['groups'] if 'OAK' in g['tiles'])['label'] == 'yours'
    assert marked['mistakes'] == 1 and {frozenset(g['tiles']) for g in marked['groups']} == TRUTH


@pytest.mark.parametrize('body', [
    {}, {'tiles': PAGE_BOARD[:15]}, {'tiles': PAGE_BOARD[:15] + ['APPLE']},
    {'tiles': PAGE_BOARD[:15] + ['BAD,WORD']},
    {'tiles': PAGE_BOARD, 'marks': 'no'},
    {'tiles': PAGE_BOARD, 'marks': [{'tiles': ['APPLE', 'PEAR', 'PLUM'], 'verdict': 'right'}]},
    {'tiles': PAGE_BOARD, 'marks': [{'tiles': ['APPLE', 'PEAR', 'PLUM', 'NOPE'], 'verdict': 'right'}]},
    {'tiles': PAGE_BOARD, 'marks': [{'tiles': ['APPLE', 'PEAR', 'PLUM', 'PLUM'], 'verdict': 'right'}]},
    {'tiles': PAGE_BOARD, 'marks': [{'tiles': ['APPLE', 'PEAR', 'PLUM', 'GRAPE'], 'verdict': 'maybe'}]},
    {'tiles': PAGE_BOARD, 'marks': [{'tiles': ['APPLE', 'PEAR', 'PLUM', 'GRAPE'], 'verdict': ['right']}]},
    {'tiles': PAGE_BOARD, 'marks': [{'tiles': 'APPLE', 'verdict': 'right'}]},
    {'tiles': PAGE_BOARD, 'marks': [{'tiles': ['APPLE', 'PEAR', 'PLUM', 'GRAPE'], 'verdict': 'wrong'}] * 13},
    {'action': 'nope'},
])
def test_bad_requests_are_400s(client, body):
    assert client.post('/connections', json=body).status_code == 400


def test_without_its_word_data_the_page_says_so(client, monkeypatch):
    import routes.connections as rt
    monkeypatch.setattr(rt, 'get_words', lambda: None)
    html = client.get('/connections').get_data(as_text=True)
    assert 'The solver is unavailable right now' in html and 'id="con-data-ok"' not in html
    resp = client.post('/connections', json={'tiles': PAGE_BOARD})
    assert resp.status_code == 503 and 'unavailable' in resp.get_json()['error']


def test_without_pairs_or_sound_alikes_it_still_solves(client, monkeypatch):
    import routes.connections as rt
    monkeypatch.setattr(rt, 'get_pairs', lambda: None)
    monkeypatch.setattr(rt, 'get_sounds', lambda: None)
    result = client.post('/connections', json={'tiles': PAGE_BOARD}).get_json()
    assert {frozenset(g['tiles']) for g in result['groups']} == TRUTH


def test_the_pages_label_matches_the_servers(client):
    # The page script works the label out for the player's own date from
    # the same first puzzle's date (conLabel).
    html = client.get('/connections').get_data(as_text=True)
    assert f'const CON_PUZZLE_ZERO = "{cn.PUZZLE_ZERO.isoformat()}"' in html
