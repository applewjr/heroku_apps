"""The Contexto solver engine (functions/contexto.py).

Most tests run on made-up words with random vectors; a few check the shipped
data file loads and keeps its promises. No real puzzle is used: positions
are worked out from the data's own ranked list.
"""

import itertools
import os

import numpy as np
import pytest

from functions import contexto as cx

SYLLABLES = ('ka', 'lo', 'mi', 'nu', 'pe', 'ri', 'so', 'tu')
WORDS = [''.join(p) for p in itertools.product(SYLLABLES, repeat=3)]   # 512 made-up words
SECRET = 'kalomi'
DIMS = 32


@pytest.fixture(scope='module')
def vectors():
    rng = np.random.default_rng(7)
    vecs = {w: rng.normal(size=DIMS) for w in WORDS}
    # Some words close to the secret, at different distances (none starts
    # like it, so none is a form of it), and a form of it, never a hint.
    near = [w for w in WORDS if not w.startswith('ka')][:30]
    for k, w in enumerate(near):
        vecs[w] = vecs[SECRET] * (3.0 / (0.4 + 0.1 * k)) + rng.normal(size=DIMS)
    vecs['kalomis'] = vecs[SECRET] + rng.normal(scale=0.3, size=DIMS)
    # A word only its American spelling of is listed.
    vecs['kalor'] = rng.normal(size=DIMS)
    return vecs


# Candidates: every other word, the secret, its close words and its form.
@pytest.fixture(scope='module')
def data(vectors):
    words = sorted(vectors)
    candidates = set(words[::2]) | {SECRET, 'kalomis'} | {w for w in WORDS if not w.startswith('ka')}
    nouns = {w for w in candidates if w[-2:] in ('ka', 'mi', 'pe', 'so')}
    return cx.Data(**cx.pack(vectors, words, candidates, nouns, suggest=candidates))


def _positions(data, secret=SECRET):
    """Every word's position for this secret in our own ranked list: the
    secret is 1."""
    s = data.index(secret)
    cos = cx._cosines(data, cx._unit(data, [s]), 0, data.size)[:, 0]
    order = np.argsort(-cos, kind='stable')
    pos = np.empty(data.size, dtype=np.int64)
    pos[order] = np.arange(1, data.size + 1)
    return pos


def _rows(data, guesses, secret=SECRET):
    pos = _positions(data, secret)
    return [(data.index(g), int(pos[data.index(g)])) for g in guesses]


FAR = ('lolomi', 'nusotu', 'peripe', 'tumika')


# --- the data -----------------------------------------------------------------------

def test_pack_and_lookup(data):
    assert data.size == len(WORDS) + 2
    assert data.word(data.index(SECRET)) == SECRET
    assert data.index('zzz') == -1 and data.index('Kalomi') == -1 and data.index('') == -1
    assert data.index(None) == -1 and data.index('x' * 40) == -1
    # Candidates come first: a fit reads one block.
    flags = data.flags
    assert (flags[:data.n_cand] & cx.CANDIDATE).all() and not (flags[data.n_cand:] & cx.CANDIDATE).any()
    # The stored rows are unit length once scaled.
    unit = cx._unit(data, [0, data.size - 1])
    assert np.linalg.norm(unit, axis=1) == pytest.approx([1.0, 1.0], abs=1e-5)


def test_the_neighbour_table_runs_closest_first(data):
    q = data.q
    assert q.shape == (data.n_cand, len(data.ranks))
    assert (np.diff(q, axis=1) <= 1e-3).all()
    # Position 1 is the word itself.
    assert q[:, 0] == pytest.approx(1.0, abs=0.02)


def test_a_british_spelling_reads_as_the_american_one(data):
    assert cx.lookup(data, 'kalour') == data.index('kalor')
    assert cx.lookup(data, 'qzxqzx') == -1


def test_estimated_positions_grow_as_cosines_fall(data):
    q, logs = data.q[:1], data.log_ranks
    cos = np.array([[1.5, q[0, 3], q[0, 3] - 1e-4, (q[0, 5] + q[0, 6]) / 2, -1.5]], dtype=np.float32)
    est = cx.estimated_log_positions(q, logs, cos)[0]
    assert est[0] == 0.0                              # closer than anything: position 1
    assert est[1] == pytest.approx(logs[3], abs=1e-4)
    assert logs[5] < est[3] < logs[6]                 # between two table rows
    assert est[4] == pytest.approx(logs[-1])          # farther than the table goes: the end
    assert list(est) == sorted(est)


@pytest.mark.parametrize('text, expected', [
    ('1234', 1234), ('1,234', 1234), (' 7 ', 7), ('1', 1),
    ('0', None), ('100000', None), ('12.5', None), ('abc', None), ('', None), (None, None),
])
def test_parse_position(text, expected):
    assert cx.parse_position(text) == expected


# --- the fit -------------------------------------------------------------------------

def test_far_guesses_put_the_secret_first(data):
    order = cx.fit(data, _rows(data, FAR))
    assert int(order[0]) == data.index(SECRET)


def test_one_close_guess_narrows_it_too(data):
    order = cx.fit(data, _rows(data, FAR[:2] + ('lomika',)))
    assert data.index(SECRET) in [int(i) for i in order[:3]]


def test_guessed_and_removed_words_are_never_the_answer(data):
    rows = _rows(data, FAR)
    order = [int(i) for i in cx.fit(data, rows, removed=[SECRET])]
    assert data.index(SECRET) not in order
    assert not {i for i, _p in rows} & set(order)
    assert len(order) <= cx.TRY_POOL


def test_no_rows_fit_nothing(data):
    assert len(cx.fit(data, [])) == 0
    # Position 1 or an unknown word isn't a row to fit.
    assert len(cx.fit(data, [(data.index(SECRET), 1), (-1, 500)])) == 0


# --- words to try ---------------------------------------------------------------------

def test_words_to_try_skip_played_and_removed_words(data):
    rows = _rows(data, FAR)
    order = cx.fit(data, rows)
    first = data.word(int(order[0]))
    picked = cx.words_to_try(data, order, played=[i for i, _p in rows], removed=[first], best=500)
    assert len(picked) == cx.TRY_COUNT
    assert data.index(first) not in picked
    assert not {i for i, _p in rows} & set(picked)


def test_a_cold_start_spreads_the_words_out(data):
    order = cx.fit(data, _rows(data, FAR))
    cold = cx.words_to_try(data, order, best=cx.SPREAD_UNTIL + 1)
    warm = cx.words_to_try(data, order, best=cx.SPREAD_UNTIL)
    assert warm == [int(i) for i in order[:cx.TRY_COUNT]]
    vecs = cx._unit(data, cold)
    sims = vecs @ vecs.T
    np.fill_diagonal(sims, 0)
    spread = [i for i in cold if i not in warm]
    # Spread means fewer close pairs than the plain fit order has.
    plain = cx._unit(data, warm) @ cx._unit(data, warm).T
    np.fill_diagonal(plain, 0)
    assert spread or (sims > cx.SPREAD_COS).sum() <= (plain > cx.SPREAD_COS).sum()
    assert len(cold) == cx.TRY_COUNT


def test_close_rows_lead_with_the_best_fit(data):
    # Every position here is under SPLIT_UNTIL (the list is 514 words long).
    rows = _rows(data, FAR)
    tries, split = cx.suggest(data, rows, [i for i, _p in rows])
    assert split is False and tries[0] == int(cx.fit(data, rows)[0]) == data.index(SECRET)


def test_far_rows_lead_with_a_split_guess(data, monkeypatch):
    monkeypatch.setattr(cx, 'SPLIT_UNTIL', 0)
    rows = _rows(data, FAR[1:])
    played = [i for i, _p in rows]
    tries, split = cx.suggest(data, rows, played)
    assert split is True and len(tries) == len(set(tries)) == cx.TRY_COUNT
    assert tries[0] in [int(i) for i in cx.fit(data, rows)[:cx.SPLIT_POOL]]
    assert not set(tries) & set(played)
    # Played on, it still finds the secret.
    for _turn in range(15):
        if tries[0] == data.index(SECRET):
            break
        rows += _rows(data, [data.word(tries[0])])
        tries, _split = cx.suggest(data, rows, [i for i, _p in rows])
    assert tries[0] == data.index(SECRET)


def test_a_word_that_stands_out_is_the_split_guess(data):
    loss = np.full(data.n_cand, 10.0)
    loss[data.index(SECRET)] = 0.0
    loss[data.index('lolomi')] = np.inf
    assert cx.split_guess(data, loss) == data.index(SECRET)
    assert cx.split_guess(data, np.full(data.n_cand, np.inf)) is None


def test_openers_are_the_same_all_day():
    assert cx.opener(1554) == cx.opener(1554) == cx.OPENERS[1554 % len(cx.OPENERS)]
    assert {cx.opener(n) for n in range(len(cx.OPENERS))} == set(cx.OPENERS)


# --- hints --------------------------------------------------------------------------

def test_hints_get_closer_and_never_give_the_word_away(data):
    a = data.index(SECRET)
    played = [data.index('nusotu')]
    steps = cx.hints(data, a, played=played)['steps']
    assert len(steps) == len(cx.HINT_PICKS)
    words = [st['word'] for st in steps]
    assert SECRET not in words and 'kalomis' not in words and 'nusotu' not in words
    cos = [float(cx._unit(data, [a])[0] @ cx._unit(data, [data.index(w)])[0]) for w in words]
    assert cos == sorted(cos)


def test_hints_skip_what_the_player_has_beaten(data):
    a = data.index(SECRET)
    steps = cx.hints(data, a, best=5)['steps']
    assert len(steps) == sum(1 for k in cx.HINT_PICKS if k < 5)
    removed = cx.hints(data, a)['steps'][-1]['word']
    assert removed not in [st['word'] for st in cx.hints(data, a, removed=[removed])['steps']]


def test_a_hint_counts_the_words_the_player_played(data):
    a = data.index(SECRET)
    by_place = np.argsort(_positions(data), kind='stable')     # the secret, then closest first
    nearest, second = int(by_place[1]), data.word(int(by_place[2]))
    # The player played the nearest word, so their best is 2. The next word
    # is 3rd in our list, farther than their best: not a hint.
    assert cx.hints(data, a, played=[nearest], best=2)['steps'] == []
    # With a best of 3 it's still closer, so it is.
    assert cx.hints(data, a, played=[nearest], best=3)['steps'] == [{'word': second}]


@pytest.mark.parametrize('answer, word, close', [
    ('painting', 'paint', True), ('painting', 'paintings', True), ('garden', 'gardener', True),
    ('castle', 'castles', True), ('painting', 'party', False), ('kitchen', 'knife', False),
    ('art', 'part', False),
])
def test_forms_of_the_answer(answer, word, close):
    assert cx._shares_form(answer, word) is close


# --- pasted guesses -------------------------------------------------------------------

@pytest.mark.parametrize('text, expected', [
    ('music 1234\nriver 87\n', [('music', 1234), ('river', 87)]),
    ('music\n1,234\nriver\n87', [('music', 1234), ('river', 87)]),
    ('Game: #1554  Guesses: 2  Hints: 1\nmusic 1234\nriver 87', [('music', 1234), ('river', 87)]),
    ('1234 music\n87 river', [('music', 1234), ('river', 87)]),
    ('music 1234\nMusic 99\ngame 50', [('music', 1234), ('game', 50)]),
    ('Your guesses\nmusic 1234', [('music', 1234)]),
    ('music 0\nriver 87', [('river', 87)]),
    ('', []),
])
def test_parse_guesses(text, expected):
    assert cx.parse_guesses(text) == expected
    assert cx.parse_guesses(5) == []


# --- the shipped data -----------------------------------------------------------------

@pytest.fixture(scope='module')
def shipped():
    folder = os.path.join(os.path.dirname(__file__), os.pardir, 'datasets')
    return cx.Data.from_files(os.path.join(folder, 'contexto_words.npz'),
                              os.path.join(folder, 'contexto_vectors.npy'))


def test_the_shipped_data_loads_and_keeps_its_promises(shipped):
    assert isinstance(shipped.vec, np.memmap) and shipped.vec.dtype == np.int8
    assert shipped.vec.shape == (shipped.size, cx.DIMS)
    assert 10000 < shipped.n_cand < shipped.size
    assert list(shipped.ranks) == list(cx.RANKS)
    # Every opener is a word it knows; stopwords never are.
    assert all(shipped.index(w) >= 0 for w in cx.OPENERS)
    assert shipped.index('the') == -1 and shipped.index('and') == -1
    # Lookups agree with the word list.
    for w in ('garden', 'kitchen', 'music'):
        assert shipped.word(shipped.index(w)) == w
        assert shipped.suggestable(shipped.index(w))


def test_the_shipped_data_finds_a_word_from_its_own_positions(shipped):
    order = cx.fit(shipped, _rows(shipped, ('music', 'money', 'animal', 'machine', 'science', 'water'),
                                  secret='garden'))
    assert shipped.word(int(order[0])) == 'garden'
