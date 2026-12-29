"""The short meaning under each Chainle answer (functions/chainle_meanings.py,
get_meanings in routes/chainle.py)."""

import os

import numpy as np
import pytest

from functions import chainle as ch
from functions import chainle_meanings as cm
from test_chainle import tiny  # noqa: F401  (the page on the tiny word set)
from test_chainle_solver import _arrays

DATASETS = os.path.join(os.path.dirname(__file__), os.pardir, 'datasets')


def _meanings(data, **changes):
    """BALL, a game's or a dance's, and FOOT: made-up definitions."""
    senses = [('ball', 'a dance', ['room'], False), ('ball', 'a round toy', ['basket'], False),
              ('foot', 'the end of a leg', ['doctor'], False)]
    texts = [t.encode() for _, t, _, _ in senses]
    ptr = np.zeros(data.size + 1, dtype=np.uint32)
    for word, *_ in senses:
        ptr[data.id(word) + 1:] += 1
    arrays = {
        'vocab_crc': np.array([cm.vocab_crc(data)], dtype=np.uint32), 'ptr': ptr,
        'senses': np.arange(3, dtype=np.uint32), 'text_no': np.arange(3, dtype=np.uint32),
        'verb': np.array([v for *_, v in senses]),
        'text_off': np.cumsum([0] + [len(t) for t in texts], dtype=np.uint32),
        'text_blob': np.frombuffer(b''.join(texts), dtype=np.uint8),
        'tok_ptr': np.arange(4, dtype=np.uint32),
        'tok_ids': np.array([data.id(w) for _, _, ws, _ in senses for w in ws], dtype=np.uint32),
    }
    return cm.Meanings(data, {**arrays, **changes})


@pytest.fixture
def data():
    return ch.Data(**_arrays())


def test_the_meaning_fits_the_clues(data):
    m = _meanings(data)
    assert m.of('ball', ['basket']) == 'a round toy'
    assert m.of('ball', ['phone']) == 'a dance'
    assert m.of('BALL', []) == 'a dance'                    # no clue to go by: the most used


def test_a_word_form_says_which_word_it_comes_from(data):
    assert _meanings(data).of('feet', ['snow']) == 'form of foot: the end of a leg'


def test_a_word_without_a_meaning_gets_none(data):
    m = _meanings(data)
    assert m.of('cat', ['snow']) == m.of('notaword', ['snow']) == ''


def test_a_file_built_on_other_word_data_is_refused(data):
    # Its word ids would name other words.
    with pytest.raises(ValueError):
        _meanings(data, vocab_crc=np.array([1], dtype=np.uint32))


def test_each_answer_comes_with_its_meaning(client, tiny, monkeypatch):  # noqa: F811
    import routes.chainle as rc
    monkeypatch.setattr(rc, '_solved', {})
    monkeypatch.setitem(rc._static, 'meanings', _meanings(rc._static['data']))
    reply = client.post('/chainle', json={'clues': ['snow', 'basket'], 'kind': 'bridge'}).get_json()
    said = {s['word']: s['meaning'] for s in reply['suggestions']}
    assert said['BALL'] == 'a round toy' and said['BOARD'] == ''


def test_answers_still_come_when_the_meanings_will_not_load(client, tiny, monkeypatch):  # noqa: F811
    # The shipped file doesn't fit the tiny word set, so it's refused.
    import routes.chainle as rc
    monkeypatch.setattr(rc, '_solved', {})
    monkeypatch.delitem(rc._static, 'meanings')
    alerted = []
    monkeypatch.setattr(rc.alerts, 'alert_throttled', lambda event, **kw: alerted.append(event))
    for _ in range(2):
        monkeypatch.setattr(rc, '_solved', {})
        reply = client.post('/chainle', json={'clues': ['snow', 'foot'], 'kind': 'bridge'})
        assert reply.status_code == 200 and reply.get_json()['suggestions']
    assert alerted == ['chainle_meanings_failed']           # tried once, not on every solve


def test_the_shipped_file_fits_the_shipped_word_data():
    data = ch.Data.from_file(os.path.join(DATASETS, 'chainle_data.npz'))
    m = cm.Meanings.from_file(data, os.path.join(DATASETS, 'chainle_meanings.npz'))
    assert 'shore' in m.of('undertow', ['ocean', 'wave'])
    assert m.of('bank', ['river']) != m.of('bank', ['money'])
    answers = np.flatnonzero(((data.flags & ch.ANSWER) != 0) & (data.zipf >= ch.MIN_ANSWER_ZIPF))
    said = [m.of(data.word(i), []) for i in answers.tolist()]
    assert sum(map(bool, said)) > 0.95 * len(said)
    assert max(map(len, said)) <= 120                       # a line or two on a phone
