"""Build the Contexto solver's word data.

Writes two files, which functions/contexto.py and routes/contexto.py load:

    datasets/contexto_vectors.npy  the word vectors, int8, one row per word
                                   (memory-mapped at run time)
    datasets/contexto_words.npz    words (candidates first), alpha and
                                   alpha_ids (for lookups), scale, flags,
                                   zipf, ranks and q (each candidate's
                                   neighbour table)

Contexto doesn't say which word model ranks its words. Of the public models
tried on four games James played (2026-12-20), GloVe trained on Common Crawl
(glove.42B.300d, uncased) ranked words most like it: rank agreement 0.46 to
0.74, against 0.27 to 0.50 for word2vec, Numberbatch, fastText's crawl
vectors and GloVe 840B. These are those vectors for our own list, never
Contexto's: the 50,000 commonest lower-case words in GloVe's own order, less
stopwords (Contexto turns those down) and the phrase blocklist.

Candidates (the words that may be the secret) are base forms WordNet knows
(not an inflection), at least CANDIDATE_ZIPF common in wordfreq, from
Chainle's data (datasets/chainle_data.npz: parts of speech and base forms),
and in the ENABLE word list, which leaves out names (WordNet lists PONTIAC
and BLAKE in lower case, and the first build suggested both).

Build-time only. It streams the start of GloVe's zip (about 120 MB of the
1.9 GB, the words in frequency order) into a cache folder outside the repo,
and the deployed app never fetches anything. Sources and licences are in
datasets/CONTEXTO_DATA.md:

    GloVe glove.42B.300d (Public Domain Dedication and License v1.0),
        Stanford NLP: Pennington, Socher and Manning (2014)
    wordfreq frequencies, via datasets/phrase_words.tsv.gz
    WordNet parts of speech and base forms, via datasets/chainle_data.npz

Run manually to regenerate:

    python scripts/build_contexto_data.py
"""

import argparse
import os
import re
import struct
import sys
import tempfile
import time
import urllib.request
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, os.pardir, 'datasets')
sys.path.insert(0, os.path.join(HERE, os.pardir))
sys.path.insert(0, HERE)

from build_chainle_data import load_enable, load_zipf  # noqa: E402
from functions import chainle  # noqa: E402
from functions import contexto  # noqa: E402
from functions.phrase_solver import blocklist_hash, load_blocklist  # noqa: E402

SOURCE_URL = 'https://downloads.cs.stanford.edu/nlp/data/glove.42B.300d.zip'
DIMS = contexto.DIMS
# GloVe's lines are in frequency order: this many hold every word we keep.
READ_LINES = 120000
# Our ranked list (a stand-in for Contexto's): this many words.
UNIVERSE = 50000
# Contexto's list is about this long (its guess bars scale to 40,000): our
# list's positions are scaled to it.
CONTEXTO_SIZE = 40000
MIN_LEN, MAX_LEN = 2, contexto.MAX_WORD
CANDIDATE_ZIPF = 3.0
CANDIDATE_MIN_LEN = 3
# The vectors file must stay under this (it ships in the repo, and is
# memory-mapped in the app).
MAX_MIB = 18
# Storage error allowed: int8 rows against the float32 originals.
MAX_COS_GAP = 0.02
WORD_BYTES = re.compile(rb'[a-z]{%d,%d}' % (MIN_LEN, MAX_LEN))

# Words Contexto turns down as too common: English function words (our own
# list). Never in the ranked list, never a candidate or a suggestion.
STOPWORDS = frozenset('''
a about above after again against all am an and any are as at be because been before being below between
both but by can cannot could did do does doing down during each few for from further had has have having
he her here hers herself him himself his how i if in into is it its itself just me more most my myself no
nor not now of off on once only or other our ours ourselves out over own same she should so some such than
that the their theirs them themselves then there these they this those through to too under until up very
was we were what when where which while who whom why will with would you your yours yourself yourselves
'''.split())


def log(*a):
    print(time.strftime('%H:%M:%S'), *a, flush=True)


def fetch(cache):
    """{word: float32 vector} for GloVe's first READ_LINES lines (a-z words
    only), streamed out of the zip once and cached."""
    path = os.path.join(cache, f'glove42b_top{READ_LINES}_f32.npz')
    if os.path.exists(path):
        with np.load(path) as z:
            return list(z['words']), z['vecs']
    log(f'streaming the first {READ_LINES:,} lines of {SOURCE_URL}...')
    words, vecs = [], []
    req = urllib.request.Request(SOURCE_URL, headers={'User-Agent': 'jjapps-build-script'})
    with urllib.request.urlopen(req, timeout=60) as resp:
        head = resp.read(30)
        sig, _ver, _flags, method = struct.unpack('<IHHH', head[:10])
        if sig != 0x04034B50 or method != 8:
            raise ValueError(f'not a deflated zip: {sig:#x} method {method}')
        name_len, extra_len = struct.unpack('<HH', head[26:30])
        resp.read(name_len + extra_len)
        dec, buf, lines = zlib.decompressobj(-15), b'', 0
        while lines < READ_LINES:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            buf += dec.decompress(chunk)
            *rows, buf = buf.split(b'\n')
            for row in rows:
                lines += 1
                sp = row.find(b' ')
                if WORD_BYTES.fullmatch(row[:sp]):
                    vals = row[sp + 1:].split()
                    if len(vals) == DIMS:
                        words.append(row[:sp].decode('ascii'))
                        vecs.append(np.array(vals, dtype=np.float32))
                if lines >= READ_LINES:
                    break
    vecs = np.array(vecs, dtype=np.float32)
    np.savez(path, words=np.array(words), vecs=vecs)
    log(f'cached {len(words):,} words at {path}')
    return words, vecs


def wordnet_info():
    """{word: (is_noun, is_base_form)} from Chainle's shipped data."""
    d = chainle.Data.from_file(os.path.join(DATA, "chainle_data.npz"))
    out = {}
    for i in range(d.size):
        w = d.vocab[i].decode('ascii') if isinstance(d.vocab[i], bytes) else str(d.vocab[i])
        bases = d.base_ids[d.base_ptr[i]:d.base_ptr[i + 1]]
        out[w.lower()] = (bool(d.pos[i] & chainle.NOUN), len(bases) == 0 or i in bases)
    return out


def self_check(data, secret, probes):
    """Our own positions for a few far words should put `secret` first: the
    pipeline (table, estimates, fit) agrees with itself."""
    s = data.index(secret)
    u = contexto._unit(data, [s])[0]
    all_cos = contexto._cosines(data, u[None, :], 0, data.size)[:, 0]
    rows = []
    for w in probes:
        i = data.index(w)
        pos = int((all_cos > all_cos[i]).sum())  # our own position, unscaled
        rows.append((i, max(2, round(pos * CONTEXTO_SIZE / UNIVERSE))))
    order = contexto.fit(data, rows)
    return len(order) and int(order[0]) == s


def build(cache, out_dir, force=False):
    words, vecs = fetch(cache)
    zipf = load_zipf()
    enable = load_enable()
    blocked = load_blocklist(os.path.join(DATA, 'phrase_blocklist.txt'))
    info = wordnet_info()

    def ok(w):
        return w not in STOPWORDS and blocklist_hash(w.upper()) not in blocked

    universe = [w for w in words if ok(w)][:UNIVERSE]
    seen = set(universe)
    candidates = [w for w in words if ok(w) and w in info and info[w][1] and w in enable
                  and len(w) >= CANDIDATE_MIN_LEN and zipf.get(w, 0.0) >= CANDIDATE_ZIPF]
    nouns = {w for w in candidates if info[w][0]}
    stored = seen | set(candidates)
    log(f'{len(universe):,} words in our ranked list (GloVe order, through '
        f'{words.index(universe[-1]) + 1:,} of its first {len(words):,}); '
        f'{len(candidates):,} candidates ({len(nouns):,} nouns), {len(stored):,} stored')

    found = {w: v for w, v in zip(words, vecs) if w in stored}
    suggest = set(candidates)
    log('packing and building the neighbour table...')
    arrays = contexto.pack(found, universe, candidates, nouns, suggest, zipf, size=CONTEXTO_SIZE)
    data = contexto.Data(**arrays)

    failed = []
    # Storage error: the int8 rows against the float32 originals.
    rng = np.random.default_rng(1)
    pick = rng.choice(data.size, size=(4000, 2))
    f32 = {w: v / np.linalg.norm(v) for w, v in found.items()}
    gaps = [abs(float(contexto._unit(data, [a])[0] @ contexto._unit(data, [b])[0])
                - float(f32[data.word(a)] @ f32[data.word(b)])) for a, b in pick]
    worst = max(gaps)
    log(f'  worst cosine gap from int8 storage: {worst:.4f}')
    if worst > MAX_COS_GAP:
        failed.append(f'storage gap {worst:.4f} over {MAX_COS_GAP}')
    for secret, probes in (('garden', ('music', 'money', 'animal', 'machine', 'science', 'water')),
                           ('kitchen', ('music', 'money', 'animal', 'food', 'house', 'science'))):
        if not self_check(data, secret, probes):
            failed.append(f'self-check: {secret} not first from its own positions')
    mib = arrays['vec'].nbytes / 2 ** 20
    if mib > MAX_MIB:
        failed.append(f'vectors {mib:.1f} MiB, over {MAX_MIB}')
    if failed and not force:
        sys.exit(f'canaries failed, nothing written: {failed}')
    if failed:
        log(f'canaries failed, written anyway (--force): {failed}')

    vec_path = os.path.join(out_dir, 'contexto_vectors.npy')
    np.save(vec_path, arrays['vec'])
    words_path = os.path.join(out_dir, 'contexto_words.npz')
    np.savez_compressed(words_path, **{k: v for k, v in arrays.items() if k != 'vec'})
    log(f'wrote {vec_path}: {os.path.getsize(vec_path) / 2 ** 20:.1f} MiB')
    log(f'wrote {words_path}: {os.path.getsize(words_path) / 2 ** 20:.2f} MiB; '
        f'{data.size:,} words, {data.n_cand:,} candidates, {len(suggest):,} suggestable')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--cache', default=os.path.join(tempfile.gettempdir(), 'contexto_data_cache'))
    ap.add_argument('--out', default=DATA)
    ap.add_argument('--force', action='store_true',
                    help='write even if canaries fail: for trial builds, never for the shipped file')
    args = ap.parse_args()
    os.makedirs(args.cache, exist_ok=True)
    build(args.cache, args.out, args.force)


if __name__ == '__main__':
    main()
