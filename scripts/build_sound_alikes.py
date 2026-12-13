"""Build the 4x3 solver's sound-alikes: datasets/sound_alikes.tsv.gz.

A line per word: the word, a tab, and the words that sound the same but are
spelled differently, space-separated, all lower case. functions/
four_by_three.py (load_sound_alikes) reads it for its `sound` feature.

Build-time only. It downloads the CMU Pronouncing Dictionary (CMUdict,
BSD-style licence: datasets/licenses/CMUdict-LICENSE.txt) into a cache
folder outside the repo, and the deployed app never fetches anything. Two
words sound the same when a pronunciation of each matches with the stress
marks left out and an r-coloured vowel read the same however CMUdict writes
it (EH R, AH R, UH R and IH R as ER). Only words the solver's word data
(datasets/chainle_data.npz) knows are kept, on both sides: the solver needs
a word's vector to use it. Rebuild after a new chainle_data.npz.

    python scripts/build_sound_alikes.py
"""

import argparse
import gzip
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, os.pardir, 'datasets')
sys.path.insert(0, os.path.join(HERE, os.pardir))
sys.path.insert(0, HERE)

import build_phrase_bank as bpb  # noqa: E402  (its download cache)
from functions import chainle as ch  # noqa: E402

CMUDICT = 'https://raw.githubusercontent.com/cmusphinx/cmudict/master/cmudict.dict'
OUT = 'sound_alikes.tsv.gz'


def pron_key(phones):
    """A pronunciation without its stress marks, r-coloured vowels written
    one way."""
    text = ' '.join(re.sub(r'\d', '', p) for p in phones)
    return re.sub(r'\b(EH|AH|UH|IH) R\b', 'ER', text)


def sound_alikes(lines, known):
    """{word: sorted words that sound the same}, from CMUdict's lines, for
    the words known(word) accepts."""
    by_pron, prons = {}, {}
    for line in lines:
        parts = line.split('#')[0].split()
        if len(parts) < 2:
            continue
        word = re.sub(r'\(\d+\)$', '', parts[0])
        if not (word.isascii() and word.isalpha()) or not known(word):
            continue
        key = pron_key(parts[1:])
        by_pron.setdefault(key, set()).add(word)
        prons.setdefault(word, set()).add(key)
    out = {}
    for word, keys in prons.items():
        alikes = set().union(*(by_pron[k] for k in keys)) - {word}
        if alikes:
            out[word] = sorted(alikes)
    return out


def write(table, path):
    """The table as gzipped TSV, sorted, with no timestamp in the gzip
    header: the same input gives the same bytes."""
    body = ''.join(f"{w}\t{' '.join(a)}\n" for w, a in sorted(table.items())).encode('utf-8')
    with open(path, 'wb') as raw:
        with gzip.GzipFile(filename='', mode='wb', fileobj=raw, mtime=0) as fh:
            fh.write(body)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--cache', default=os.path.join(tempfile.gettempdir(), 'chainle_data_cache'))
    ap.add_argument('--out', default=DATA)
    args = ap.parse_args()
    os.makedirs(args.cache, exist_ok=True)
    bpb.CACHE = args.cache
    bpb.UA = 'jj-apps-sound-alikes-build/1.0 (offline dataset build)'
    words = ch.Data.from_file(os.path.join(DATA, 'chainle_data.npz'))
    body = bpb.fetch(CMUDICT, 'cmudict.dict').decode('utf-8')
    table = sound_alikes(body.splitlines(), lambda w: words.id(w) >= 0)
    path = os.path.join(args.out, OUT)
    write(table, path)
    print(f'{len(table)} words with a sound-alike -> {path} ({os.path.getsize(path) / 1024:.0f} KiB)')


if __name__ == '__main__':
    main()
