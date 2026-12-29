"""A short meaning for each Chainle answer, picked to fit the round's clues.

A word often has several meanings, and WordNet's first one is only its most
used: UNDERTOW's is "an inclination contrary to the strongest or prevailing
feeling", which is no help beside OCEAN and WAVE. So each sense's own words
(its definition, synonyms and parent term) are compared with the clues, using
the vectors the solver already has in memory, and the closest sense is shown.

The meanings are WordNet 3.0's (datasets/chainle_meanings.npz, built by
scripts/build_chainle_meanings.py; sources in datasets/CHAINLE_DATA.md). They
never change which words are suggested, or their order.
"""

import zlib

import numpy as np

from functions import mapped

FIELDS = ('vocab_crc', 'ptr', 'senses', 'text_no', 'verb', 'text_off', 'text_blob', 'tok_ptr', 'tok_ids')
# What each step down WordNet's most-used order costs a sense, as closeness
# (0 to 1). It keeps a rare sense from winning by a hair.
RARER = 0.03
# What a verb's sense costs beside a noun's or an adjective's. Chainle's answers
# are mostly things: without it TIDE beside OCEAN and WAVE was "rise or move
# forward", and WATER "supply with water".
VERB_COST = 0.08


def vocab_crc(data):
    """Which vocabulary a file's word ids belong to."""
    return zlib.crc32(np.ascontiguousarray(data.vocab).tobytes())


class Meanings:
    def __init__(self, data, arrays):
        for name in FIELDS:
            setattr(self, name, arrays[name])
        if int(self.vocab_crc[0]) != vocab_crc(data):
            raise ValueError('chainle_meanings.npz was built on another chainle_data.npz')
        self.data = data

    @classmethod
    def from_file(cls, data, path):
        """The big arrays are memory-mapped (functions/mapped.py)."""
        return cls(data, mapped.load_npz(path, FIELDS))

    def _senses(self, i):
        return self.senses[self.ptr[i]:self.ptr[i + 1]].tolist()

    def _text(self, sense):
        t = int(self.text_no[sense])
        return bytes(self.text_blob[self.text_off[t]:self.text_off[t + 1]]).decode('utf-8')

    def _direction(self, ids):
        """The average direction of some words, rarer words counting more."""
        d = self.data
        weights = np.maximum(7.0 - d.zipf[ids].astype(np.float32), 0.5)
        total = (d.vec[ids].astype(np.float32).T * d.scale[ids]) @ weights
        return total / (np.linalg.norm(total) or 1.0)

    def of(self, word, clues):
        """The meaning of `word` that fits the clue words best, or '' when
        WordNet doesn't list it. An inflected form WordNet has no entry of
        its own for says which word it comes from."""
        d = self.data
        i = d.id(word)
        if i < 0:
            return ''
        senses, lead = self._senses(i), ''
        if not senses:
            bases = [b for b in d.bases(i) if b != i and self.ptr[b + 1] > self.ptr[b]]
            if not bases:
                return ''
            base = max(bases, key=lambda b: (float(d.zipf[b]), b))
            senses, lead = self._senses(base), f'form of {d.word(base)}: '
        best = senses[0]
        ids = [c for c in map(d.id, clues) if c >= 0]
        if len(senses) > 1 and ids:
            clue_dirs = np.stack([self._direction([c]) for c in ids])
            scores = []
            for n, s in enumerate(senses):
                # Not the word itself: every one of its senses has it.
                about = [t for t in self.tok_ids[self.tok_ptr[s]:self.tok_ptr[s + 1]].tolist() if t != i]
                fit = float((clue_dirs @ self._direction(about)).mean()) if about else 0.0
                scores.append(fit - RARER * n - VERB_COST * bool(self.verb[s]))
            best = senses[int(np.argmax(scores))]
        return lead + self._text(best)
