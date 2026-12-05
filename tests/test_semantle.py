"""The Semantle solver engine (functions/semantle.py).

Most tests run on made-up words with random vectors; a few check the shipped
data file loads and keeps its promises. No real puzzle is used: scores are
worked out from the data, the way Semantle works out its own.
"""

import itertools
import os

import numpy as np
import pytest

from functions import semantle as s

SYLLABLES = ('ka', 'lo', 'mi', 'nu', 'pe', 'ri', 'so', 'tu')
WORDS = [''.join(p) for p in itertools.product(SYLLABLES, repeat=3)]   # 512 made-up words
SECRET = 'kalomi'


@pytest.fixture(scope='module')
def data():
    rng = np.random.default_rng(7)
    vectors = {w: rng.normal(size=s.DIMS) for w in WORDS}
    # Random directions all score near 0 against each other, so some words
    # are made close to the secret, at scores from about 25 to 90 (none
    # starts like it, so none is a form of it).
    near = [w for w in WORDS if not w.startswith('ka')][:30]
    for k, w in enumerate(near):
        weight = 0.4 + 0.1 * k
        vectors[w] = vectors[SECRET] * (3.0 / weight) + rng.normal(size=s.DIMS)
    # Forms of the secret (never a hint), and a word only its American
    # spelling of is listed.
    vectors['kalomis'] = vectors[SECRET] + rng.normal(scale=0.3, size=s.DIMS)
    vectors['kalor'] = rng.normal(size=s.DIMS)
    zipf = {w: (4.0 if k % 3 else 2.0) for k, w in enumerate(sorted(vectors))}
    zipf[SECRET] = 4.5
    return s.Data(**s.pack(vectors, zipf, suggest=set(vectors), margin=0.002))


def _score(data, guess, secret=SECRET):
    """The score Semantle would show: two decimals."""
    return round(s.score(data, data.index(guess), data.index(secret)), 2)


def _rows(data, guesses, secret=SECRET):
    return [(g, _score(data, g, secret), 2) for g in guesses]


# --- the data -----------------------------------------------------------------------

def test_pack_and_lookup(data):
    assert data.size == len(WORDS) + 2
    assert data.word(data.index(SECRET)) == SECRET
    assert data.index('zzz') == -1 and data.index('Kalomi') == -1 and data.index('') == -1
    a, b = data.index('kaloka'), data.index('rinupe')
    assert s.score(data, a, b) == pytest.approx(s.score(data, b, a), abs=1e-4)
    assert s.score(data, a, a) == pytest.approx(100.0, abs=1e-3)
    # The stored rows are unit length once scaled.
    unit = s._unit(data, [a, b])
    assert np.linalg.norm(unit, axis=1) == pytest.approx([1.0, 1.0], abs=1e-5)


def test_lookup_reads_an_unlisted_british_spelling_as_the_american(data):
    assert s.lookup(data, 'kalour') == data.index('kalor')
    assert s.lookup(data, 'kalor') == data.index('kalor')
    assert s.lookup(data, 'zzzour') == -1


@pytest.mark.parametrize('text, want', [
    ('23.45', (23.45, 2)), ('-3.1', (-3.1, 1)), ('100', (100.0, 0)), ('7.0005', (7.0005, 4)),
    (' 12.50 ', (12.5, 2)),
    # The 0 left off, or a point with nothing after it (James, 2026-12-04:
    # ".42" was refused).
    ('.42', (0.42, 2)), ('-.42', (-0.42, 2)), ('.5', (0.5, 1)), ('12.', (12.0, 0)),
])
def test_parse_score(text, want):
    assert s.parse_score(text) == want


@pytest.mark.parametrize('text', ['', 'abc', '101', '-100.5', '1.2.3', '.', '-', '-.', '.12345',
                                  '12.34567', None, 5])
def test_parse_score_refuses(text):
    assert s.parse_score(text) is None


def test_tolerance_grows_with_fewer_decimals(data):
    assert s.tolerance(data, 2) == pytest.approx(0.005 + data.margin)
    assert s.tolerance(data, 0) > s.tolerance(data, 1) > s.tolerance(data, 2)


# --- fitting --------------------------------------------------------------------------

def test_two_scores_leave_the_secret(data):
    got = s.fit(data, _rows(data, ['rinupe', 'sotuka']))
    assert [data.word(i) for i in got['survivors']] == [SECRET]
    assert got['odd_row'] is None and got['solved_by'] is None


def test_one_score_leaves_the_secret_among_others(data):
    got = s.fit(data, _rows(data, ['rinupe']))
    assert SECRET in [data.word(i) for i in got['survivors']]
    # The guess itself is never left.
    assert data.index('rinupe') not in got['survivors']


def test_a_score_typed_short_still_fits(data):
    exact = _score(data, 'rinupe')
    short = float(f'{exact:.1f}')
    got = s.fit(data, [('rinupe', short, 1), ('sotuka', _score(data, 'sotuka'), 2)])
    assert SECRET in [data.word(i) for i in got['survivors']]


def test_a_mistyped_score_is_pointed_at(data):
    rows = _rows(data, ['rinupe', 'sotuka', 'nupeso'])
    rows[1] = ('sotuka', rows[1][1] + 3.0, 2)
    got = s.fit(data, rows)
    assert len(got['survivors']) == 0
    assert got['odd_row'] == 1


def test_a_score_of_100_is_the_secret(data):
    got = s.fit(data, [('rinupe', 12.0, 2), (SECRET, 100.0, 2)])
    assert got['solved_by'] == 1 and [data.word(i) for i in got['survivors']] == [SECRET]


def test_unknown_words_are_skipped(data):
    got = s.fit(data, [('zzz', 12.0, 2)] + _rows(data, ['rinupe', 'sotuka']))
    assert got['ids'][0] == -1
    assert [data.word(i) for i in got['survivors']] == [SECRET]
    assert s.fit(data, [('zzz', 12.0, 2)])['survivors'].size == 0


def test_removed_words_never_survive(data):
    got = s.fit(data, _rows(data, ['rinupe', 'sotuka']), removed={SECRET})
    assert SECRET not in [data.word(i) for i in got['survivors']]


def test_likelier_words_come_first(data):
    got = s.fit(data, [('rinupe', _score(data, 'rinupe'), 0)])
    prior = data.prior[got['survivors']]
    assert list(prior) == sorted(prior, reverse=True)


# --- the next guess -------------------------------------------------------------------

def test_the_next_guess_tells_the_words_left_apart(data):
    left = s.fit(data, [('rinupe', _score(data, 'rinupe'), 0)])['survivors']
    assert len(left) >= 2
    guess = s.next_guess(data, left, exclude=[data.index('rinupe')])
    assert guess is not None and guess != data.index('rinupe')
    # Never a word still left: on a page that opens on Hints, it could be the
    # secret.
    assert guess not in set(left.tolist())
    # After it, the secret is the only word left.
    rows = [('rinupe', _score(data, 'rinupe'), 0), (data.word(guess), _score(data, data.word(guess)), 2)]
    assert [data.word(i) for i in s.fit(data, rows)['survivors']] == [SECRET]


def test_the_next_guess_is_never_a_form_of_a_likely_word(data):
    left = np.array([data.index(SECRET), data.index('rinupe')])
    for _ in range(5):
        guess = s.next_guess(data, left)
        assert data.word(guess) not in (SECRET, 'kalomis', 'rinupe')
        left = np.append(left, guess)


def test_no_next_guess_with_one_word_left(data):
    assert s.next_guess(data, np.array([data.index(SECRET)])) is None


def test_the_next_guess_respects_exclusions(data):
    left = s.fit(data, [('rinupe', _score(data, 'rinupe'), 0)])['survivors']
    first = s.next_guess(data, left)
    again = s.next_guess(data, left, exclude=[first])
    assert again is not None and again != first


def test_the_opener_is_a_plain_common_word():
    assert s.opener(0) in s.OPENERS and s.opener(1765) == s.opener(1765 + len(s.OPENERS))


# --- hints ----------------------------------------------------------------------------

def test_hints_climb_from_the_players_best(data):
    best = 20.0
    h = s.hints(data, data.index(SECRET), played=[data.index('rinupe')], best=best)
    scores = [step['score'] for step in h['steps']]
    assert scores and all(x > best for x in scores) and scores == sorted(scores)
    words = [step['word'] for step in h['steps']]
    assert 'rinupe' not in words and SECRET not in words
    # A form of the secret is too close to be a hint.
    assert 'kalomis' not in words
    for step in h['steps']:
        assert step['score'] == pytest.approx(_score(data, step['word']), abs=0.01)


def test_no_word_hints_when_the_player_is_closer_than_all(data):
    h = s.hints(data, data.index(SECRET), best=99.0)
    assert h['steps'] == []


def test_expected_scores(data):
    ids = [data.index('rinupe'), -1, data.index(SECRET)]
    got = s.expected(data, data.index(SECRET), ids)
    assert got[0] == _score(data, 'rinupe') and got[1] is None and got[2] == pytest.approx(100.0)


@pytest.mark.parametrize('word, close', [('kalomis', True), ('kalomied', True), ('rinupe', False),
                                         ('kal', True), ('lom', False), ('xkalomix', True), ('kalo', True)])
def test_shares_form(word, close):
    assert s._shares_form(SECRET, word) is close


# --- pasted guesses -------------------------------------------------------------------

def test_paste_a_row_per_line():
    text = """The nearest word has a similarity of 61.20, the tenth-nearest has a similarity of 40.11
    and the thousandth nearest word has a similarity of 19.87.
    #  Guess  Similarity  Getting close?
    3  pebble  41.20  452 / 1000
    1  window  12.03  (cold)
    2  cloud   -2.50  (far)
    """
    assert s.parse_guesses(text) == [('pebble', '41.20'), ('window', '12.03'), ('cloud', '-2.50')]


def test_paste_a_cell_per_line():
    text = "Guess\nSimilarity\n1\npebble\n41.20\n452/1000\n2\nwindow\n12.03\n(tepid)\n"
    assert s.parse_guesses(text) == [('pebble', '41.20'), ('window', '12.03')]


def test_paste_keeps_each_word_once_and_a_guess_called_cold():
    text = "pebble 41.20\ncold 22.10 (tepid)\npebble 41.20\nwindow 12.03"
    assert s.parse_guesses(text) == [('pebble', '41.20'), ('cold', '22.10'), ('window', '12.03')]


def test_paste_with_the_first_word_cut_off():
    # The copy started after the first row's word: its score has no word.
    text = "41.20 452 / 1000\n2 window 12.03 (cold)\n3 cloud 9.99 (cold)"
    assert s.parse_guesses(text) == [('window', '12.03'), ('cloud', '9.99')]


def test_paste_typed_scores_first():
    assert s.parse_guesses("41.2 pebble, 12.03 window") == [('pebble', '41.2'), ('window', '12.03')]


def test_paste_scores_typed_without_their_0():
    assert s.parse_guesses("pebble .42\nwindow -.5") == [('pebble', '.42'), ('window', '-.5')]
    assert s.parse_guesses(".42 pebble, -.5 window") == [('pebble', '.42'), ('window', '-.5')]
    # Not a number of its own straight after a letter or another number.
    assert s.parse_guesses("pebble.42 window 1.5.42") == [('window', '1.5')]


def test_paste_scores_typed_without_their_decimals():
    assert s.parse_guesses("pebble 42.\nwindow -5.") == [('pebble', '42.'), ('window', '-5.')]
    assert s.parse_guesses("42. pebble, -5. window") == [('pebble', '42.'), ('window', '-5.')]
    # A guess number or rank is still never a score, nor a number past 100.
    assert s.parse_guesses("1 pebble 42.\n2 window 12.03 452/1000") == [('pebble', '42.'), ('window', '12.03')]
    assert s.parse_guesses("puzzle 812. pebble 41.20") == [('pebble', '41.20')]


def test_paste_junk():
    assert s.parse_guesses('') == [] and s.parse_guesses(None) == []
    assert s.parse_guesses('no numbers here at all') == []
    assert s.parse_guesses('1 2 3 4') == []


# --- the shipped data -----------------------------------------------------------------

DATASETS = os.path.join(os.path.dirname(__file__), os.pardir, 'datasets')


@pytest.fixture(scope='module')
def shipped():
    return s.Data.from_files(os.path.join(DATASETS, 'semantle_words.npz'),
                             os.path.join(DATASETS, 'semantle_vectors.npy'))


def test_the_shipped_data(shipped):
    assert shipped.vec.dtype == np.int16 and shipped.vec.shape == (shipped.size, s.DIMS)
    assert isinstance(shipped.vec, np.memmap)
    assert 30000 <= shipped.size <= 50000
    # The build's measured margin keeps a score's fit tight.
    assert 0 < shipped.margin < 0.01
    # Sorted, for lookups, and every opener is a word it can suggest.
    assert list(shipped.vocab[:1000]) == sorted(shipped.vocab[:1000])
    for w in s.OPENERS:
        assert shipped.flags[shipped.index(w)] & s.SUGGEST
    # gensim's documentation shows this similarity for these vectors.
    assert s.score(shipped, shipped.index('woman'), shipped.index('man')) == pytest.approx(76.640123, abs=0.01)


def test_the_shipped_data_names_a_word_from_two_scores(shipped):
    secret = shipped.index('garden')
    rows = [(w, round(s.score(shipped, shipped.index(w), secret), 2), 2) for w in ('music', 'bridge')]
    got = s.fit(shipped, rows)
    assert [shipped.word(i) for i in got['survivors']] == ['garden']
