"""Build Circuits' phrase units: datasets/circuits_units.npz.

A tile of several words often starts or finishes a longer phrase (OVER THE
+ MOON). scripts/build_circuits_data.py makes units of two-word phrases
only, and of three-word ones split around a two-word phrase it also has.
This file holds the rest: every phrase bank entry (datasets/
phrase_bank.tsv.gz) of 3 to 6 words gives two units, its words but the
last with the last word after them, and its words but the first with the
first word before them. functions/circuits.py (Units) reads it, and a solve
adds the units of a board's multi-word tiles under James's added pairs.

Kept: units whose text fits a tile (circuits.MAX_CELL_LEN) and whose word
the pair data (datasets/circuits_data.npz) knows as a possible answer,
weighted as bank_phrases weights the phrase (BANK_BASE and its kinds). The
words are the pair data's ids, so rebuild this file after a new
circuits_data.npz: the file records the vocabulary it was built on, and the
app won't use it with another.

Build-time only, from the repo's own phrase bank (its sources and licences
are in datasets/PHRASE_BANK.md, as for circuits_data.npz's bank pairs); it
downloads nothing.

    python scripts/build_circuits_units.py
"""

import argparse
import gzip
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, os.pardir, 'datasets')
sys.path.insert(0, os.path.join(HERE, os.pardir))
sys.path.insert(0, HERE)

import build_circuits_data as bcd  # noqa: E402  (its bank weights and word rule)
from functions import circuits as cz  # noqa: E402

MIN_WORDS, MAX_WORDS = 3, 6
OUT = 'circuits_units.npz'


def units(lines, data):
    """{(text, after, word id): weight} from the phrase bank's lines (its
    header first)."""
    kinds = [(sum(bcd.TAG_BIT[t] for t in tags), bonus) for tags, bonus in bcd.BANK_KINDS]

    def weight(mask):
        listed = [bonus for bits, bonus in kinds if mask & bits]
        return bcd.BANK_BASE + sum(listed) if listed else bcd.BANK_NAMES_ONLY

    out = {}
    for line in lines[1:]:
        key, mask = line.split('\t', 2)[:2]
        ws = key.lower().split(' ')
        if not MIN_WORDS <= len(ws) <= MAX_WORDS or not all(bcd.WORD.fullmatch(w) for w in ws):
            continue
        w = weight(int(mask))
        for text, word, after in ((' '.join(ws[:-1]), ws[-1], 1), (' '.join(ws[1:]), ws[0], 0)):
            i = data.id(word)
            if len(text) <= cz.MAX_CELL_LEN and i >= 0 and data.can_answer(i):
                k = (text, after, i)
                out[k] = max(w, out.get(k, 0.0))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--out', default=DATA)
    args = ap.parse_args()
    data = cz.Data.from_file(os.path.join(DATA, 'circuits_data.npz'))
    with gzip.open(os.path.join(DATA, 'phrase_bank.tsv.gz'), 'rt', encoding='utf-8') as fh:
        entries = units(fh.read().splitlines(), data)
    arrays = cz.pack_units(entries, data)
    path = os.path.join(args.out, OUT)
    np.savez_compressed(path, **arrays)
    print(f"{len(arrays['ids'])} units over {len(arrays['text'])} tile texts (longest "
          f"{arrays['text'].dtype.itemsize}) -> {path} ({os.path.getsize(path) / 2 ** 20:.1f} MiB)")


if __name__ == '__main__':
    main()
