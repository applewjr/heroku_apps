"""Build the Strands solver's extra words: datasets/strands_lexicon.npz.

The Strands solver (functions/strands.py) traces words through the letter
grid. Its single words come from the site's ENABLE list (data.words, already
in memory). This file adds what ENABLE lacks, taken from the Guess The Phrase
bank (datasets/phrase_bank.tsv.gz, see datasets/PHRASE_BANK.md):

- phrases of 2-3 words, 6-16 letters (MAIL CARRIER, WIND INSTRUMENT): a
  Strands spangram is often several words run together. Everyday phrases
  also get a plural (HAND TOOL -> HAND TOOLS), since a spangram usually
  names a category;
- single names and terms ENABLE doesn't have (JUPITER, CHRISTMAS), 4-15
  letters, since theme words are sometimes proper nouns.

Everyday terms (the bank's PHRASE and THING tags, from WordNet and
Wiktionary) are all kept. Names (people, places, foods, animals) need some
fame, and titles of films, songs and books a lot of it, because each extra
key is a chance for the grid to spell a stray match. See STRANDS_DATA.md.

Build-time only and offline: it reads files already in the repo.

    python scripts/build_strands_lexicon.py --check   # counts only
    python scripts/build_strands_lexicon.py
"""

import argparse
import csv
import gzip
import os
import sys
import tempfile

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, os.pardir, 'datasets')
sys.path.insert(0, os.path.join(HERE, os.pardir))

from functions.phrase_solver import TAG_BIT  # noqa: E402

OUT = 'strands_lexicon.npz'
VERSION = '2026-12-16b'

# Letters in a key, by kind (a single key is matched as one run of tiles).
SINGLE_LEN = (4, 15)
PHRASE_LEN = (6, 16)
PHRASE_WORDS = (2, 3)
KEY_WIDTH = 16

# Popularity floors on the bank's scale (Wikidata: ~20 * log10(sitelinks);
# WordNet and Wiktionary terms are kept whatever their score).
NAME_MIN_POP = 22.0
TITLE_MIN_POP = 30.0

EVERYDAY = TAG_BIT['PHRASE'] | TAG_BIT['THING']
TITLES = sum(TAG_BIT[t] for t in ('MOVIE', 'SONG', 'TV', 'BOOK', 'TITLE', 'GAME', 'ART',
                                  'BAND', 'EVENT', 'PROVERB'))

# Kinds stored per key (functions/strands.py reads the same numbers).
KIND_NAME = 1         # one word ENABLE lacks
KIND_PHRASE = 2       # an everyday phrase (WordNet, Wiktionary), or its plural
KIND_NAME_PHRASE = 3  # a name or title of several words


def enable_words():
    with open(os.path.join(DATA, 'all_words_blossom.csv'), newline='', encoding='utf8') as f:
        rows = csv.reader(f)
        next(rows)
        return {r[0].strip().lower() for r in rows if r}


def keep(tags, pop):
    """Whether a bank entry is worth a key, by its tags and popularity."""
    if tags & EVERYDAY:
        return True
    if not tags & ~TITLES:
        return pop >= TITLE_MIN_POP
    return pop >= NAME_MIN_POP


def entries(enable):
    """{key: (kind, spaces, pop, made)}: key lower-case letters, spaces a
    bitmask (bit k: a word starts at letter k, k >= 1), made True for a
    plural this script made up; the best entry per key."""
    out = {}
    with gzip.open(os.path.join(DATA, 'phrase_bank.tsv.gz'), 'rt', encoding='utf8') as f:
        next(f)
        for line in f:
            text, tags, pop, _display = line.rstrip('\n').split('\t')
            words = text.lower().split(' ')
            key = ''.join(words)
            if not (key.isascii() and key.isalpha()) or key in enable:
                continue
            tags, pop = int(tags), float(pop)
            if len(words) == 1:
                if not SINGLE_LEN[0] <= len(key) <= SINGLE_LEN[1]:
                    continue
                kind, spaces = KIND_NAME, 0
            else:
                if not (PHRASE_WORDS[0] <= len(words) <= PHRASE_WORDS[1]
                        and PHRASE_LEN[0] <= len(key) <= PHRASE_LEN[1]):
                    continue
                kind = KIND_PHRASE if tags & EVERYDAY else KIND_NAME_PHRASE
                spaces = _spaces(words)
            if not keep(tags, pop):
                continue
            _put(out, key, kind, spaces, pop)
            if kind == KIND_PHRASE:
                more = words[:-1] + [plural(words[-1])]
                more_key = ''.join(more)
                if len(more_key) <= PHRASE_LEN[1] and more_key not in enable:
                    _put(out, more_key, kind, _spaces(more), pop, keep_old=True)
    return out


def _spaces(words):
    spaces, at = 0, 0
    for w in words[:-1]:
        at += len(w)
        spaces |= 1 << at
    return spaces


def _put(out, key, kind, spaces, pop, keep_old=False):
    """Keep the best entry per key; a made-up plural never replaces a
    phrase the bank has."""
    old = out.get(key)
    if old is None or (not keep_old and (pop > old[2] or old[3])):
        out[key] = (kind, spaces, pop, keep_old)


def plural(word):
    """An English plural by the usual rules (no irregulars but -man)."""
    if word.endswith('man'):
        return word[:-3] + 'men'
    if word.endswith(('s', 'x', 'z', 'ch', 'sh')):
        return word + 'es'
    if word.endswith('y') and len(word) > 1 and word[-2] not in 'aeiou':
        return word[:-1] + 'ies'
    return word + 's'


def pack(found):
    keys = sorted(found)
    return {
        'keys': np.array([k.encode('ascii') for k in keys], dtype=f'S{KEY_WIDTH}'),
        'kind': np.array([found[k][0] for k in keys], dtype=np.uint8),
        'spaces': np.array([found[k][1] for k in keys], dtype=np.uint16),
        'pop': np.array([min(255, round(found[k][2] * 4)) for k in keys], dtype=np.uint8),
        'version': np.array(VERSION),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--check', action='store_true', help='print counts, write nothing')
    args = ap.parse_args()
    found = entries(enable_words())
    by_kind = [sum(1 for v in found.values() if v[0] == k) for k in (KIND_NAME, KIND_PHRASE, KIND_NAME_PHRASE)]
    plurals = sum(1 for v in found.values() if v[3])
    print(f'{len(found):,} keys: {by_kind[0]:,} single names, {by_kind[1]:,} phrases '
          f'({plurals:,} of them made plurals), {by_kind[2]:,} names of several words')
    if args.check:
        return
    path = os.path.join(DATA, OUT)
    write(pack(found), path)
    print(f'wrote {path} ({os.path.getsize(path) / 1e6:.1f} MB)')


def write(arrays, path):
    """The arrays to `path` at once: written to a temporary file of this
    build's own beside it, closed, then moved into place; removed if
    anything fails."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=os.path.basename(path) + '.', suffix='.part')
    try:
        with os.fdopen(fd, 'wb') as fh:
            np.savez_compressed(fh, **arrays)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


if __name__ == '__main__':
    main()
