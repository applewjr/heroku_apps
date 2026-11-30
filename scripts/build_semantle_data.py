"""Build the Semantle solver's word data.

Writes two files, which functions/semantle.py and routes/semantle.py load:

    datasets/semantle_vectors.npy  the word vectors, int16, one row per word
                                   (memory-mapped at run time)
    datasets/semantle_words.npz    vocab (sorted), zipf, flags, factor (what
                                   makes each row unit length) and margin (the
                                   storage error, in points, measured here)

Semantle's scores are the cosine similarity of Google's word2vec vectors
(GoogleNews-vectors-negative300, per Semantle's FAQ), times 100. These are
those vectors, for our own word list: lower-case words in the ENABLE list or
common in wordfreq, never Semantle's list.

Build-time only. It downloads the vectors (about 1.7 GB, gzip) into a cache
folder outside the repo, and the deployed app never fetches anything. It
also leaves a float32 copy of the chosen vectors in the cache, for
scripts/backtest_semantle.py. Sources and licences are in
datasets/SEMANTLE_DATA.md:

    word2vec GoogleNews-vectors-negative300 (Apache License 2.0), Google
    ENABLE word list (public domain), via datasets/all_words_blossom.csv
    wordfreq frequencies, via datasets/phrase_words.tsv.gz (see
        datasets/PHRASE_BANK.md)

Run manually to regenerate:

    python scripts/build_semantle_data.py
"""

import argparse
import gzip
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.request

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, os.pardir, 'datasets')
sys.path.insert(0, os.path.join(HERE, os.pardir))
sys.path.insert(0, HERE)

from build_chainle_data import load_enable, load_zipf  # noqa: E402
from functions import semantle  # noqa: E402
from functions.phrase_solver import blocklist_hash, load_blocklist  # noqa: E402

# The original file is on Google Drive (linked from the word2vec project
# page, https://code.google.com/archive/p/word2vec/); gensim-data's release
# is the same binary, gzipped again, and downloads without a confirm page.
SOURCE_URL = ('https://github.com/RaRe-Technologies/gensim-data/releases/download/'
              'word2vec-google-news-300/word2vec-google-news-300.gz')
SOURCE_FILE = 'GoogleNews-vectors-negative300.bin.gz'
WORDS, DIMS = 3000000, semantle.DIMS

# Our word list: lower-case words of 2-20 letters, in ENABLE or at least this
# common in wordfreq, and not on the phrase blocklist.
MIN_LEN, MAX_LEN = 2, 20
VOCAB_ZIPF = 2.5
# Every word at least this common is kept; the rest fill up to SIZE in the
# vectors' own order (Google News frequency).
KEEP_ZIPF = 3.0
SIZE = 40000
# Words the solver may suggest, as a guess or a hint: ENABLE words of 3+
# letters at least this common.
SUGGEST_ZIPF = 3.0
# The vectors file must stay under this (it ships in the repo).
MAX_MIB = 26

# Canary: gensim's documentation shows this similarity for these vectors.
CANARY = ('woman', 'man', 0.76640123)
WORD_BYTES = re.compile(rb'[a-z]{%d,%d}' % (MIN_LEN, MAX_LEN))


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def fetch(cache):
    path = os.path.join(cache, SOURCE_FILE)
    if os.path.exists(path):
        return path
    log(f'downloading {SOURCE_URL} (about 1.7 GB)...')
    part = path + '.part'
    req = urllib.request.Request(SOURCE_URL, headers={'User-Agent': 'jj-apps-semantle-data-build/1.0'})
    with urllib.request.urlopen(req) as r, open(part, 'wb') as out:
        shutil.copyfileobj(r, out, 1 << 22)
    os.replace(part, path)
    return path


def read_vectors(path, keep):
    """{word: float32 vector} for each entry `keep(word)` accepts, and the
    words in file order. Reads the binary word2vec format a block at a time."""
    width = DIMS * 4
    found, order = {}, []
    with gzip.open(path, 'rb') as fh:
        header = fh.readline().split()
        if (int(header[0]), int(header[1])) != (WORDS, DIMS):
            sys.exit(f'not the GoogleNews vectors: header {header}')
        buf, pos, n = b'', 0, 0
        started = time.time()
        while n < WORDS:
            if len(buf) - pos < 4096 + width:
                more = fh.read(1 << 22)
                buf = buf[pos:] + more
                pos = 0
                if not more and len(buf) < width:
                    break
            if buf[pos] == 10:
                pos += 1
            sp = buf.index(b' ', pos)
            word = buf[pos:sp]
            start = sp + 1
            pos = start + width
            n += 1
            if WORD_BYTES.fullmatch(word):
                w = word.decode('ascii')
                if w not in found and keep(w):
                    found[w] = np.frombuffer(buf, dtype='<f4', count=DIMS, offset=start).copy()
                    order.append(w)
            if n % 500000 == 0:
                log(f'  {n:,} read, {len(found):,} kept, {time.time() - started:.0f}s')
    return found, order


def margin_of(f32, arrays, rng, pairs=2000000):
    """The largest gap, in points, between a similarity from the stored
    int16 vectors and from the originals: over random pairs, and over each
    of 1,000 words' nearest neighbours (high similarities)."""
    n = len(f32)
    half = arrays['vec'].astype(np.float32) * arrays['factor'][:, None]
    worst = 0.0
    a = rng.integers(0, n, pairs)
    b = rng.integers(0, n, pairs)
    for s in range(0, pairs, 200000):
        sa, sb = a[s:s + 200000], b[s:s + 200000]
        gap = np.abs(np.einsum('ij,ij->i', half[sa], half[sb]) - np.einsum('ij,ij->i', f32[sa], f32[sb]))
        worst = max(worst, float(gap.max()))
    for i in rng.integers(0, n, 1000):
        full = f32 @ f32[i]
        near = np.argsort(-full)[:100]
        gap = np.abs(half[near] @ half[i] - full[near])
        worst = max(worst, float(gap.max()))
    return worst * 100.0


def build(cache, out_dir, size, force=False):
    enable = load_enable()
    zipf = load_zipf()
    blocked = load_blocklist(os.path.join(DATA, 'phrase_blocklist.txt'))

    def keep(w):
        return ((w in enable or zipf.get(w, 0.0) >= VOCAB_ZIPF)
                and blocklist_hash(w.upper()) not in blocked)

    log('reading the vectors...')
    found, order = read_vectors(fetch(cache), keep)
    log(f'{len(found):,} words of ours have vectors')
    must = [w for w in order if zipf.get(w, 0.0) >= KEEP_ZIPF]
    chosen = set(must)
    for w in order:
        if len(chosen) >= size:
            break
        chosen.add(w)
    log(f'kept {len(chosen):,}: {len(must):,} at Zipf {KEEP_ZIPF}+, the rest in Google News order')

    suggest = {w for w in chosen if w in enable and len(w) >= 3 and zipf.get(w, 0.0) >= SUGGEST_ZIPF}
    arrays = semantle.pack({w: found[w] for w in chosen}, zipf, suggest)
    vocab = [v.decode('ascii') for v in arrays['vocab']]
    f32 = np.array([found[w] for w in vocab], dtype=np.float32)
    f32 /= np.linalg.norm(f32, axis=1, keepdims=True)

    log('measuring the storage margin...')
    worst = margin_of(f32, arrays, np.random.default_rng(1))
    # Rounded up, with room: a pair this run didn't sample can be a little worse.
    margin = float(np.ceil(worst * 1.5 * 10000) / 10000)
    arrays['margin'] = np.float32(margin)
    log(f'  worst gap {worst:.5f} points; margin stored {margin:.4f}')

    data = semantle.Data(**arrays)
    a, b, want = CANARY
    got = semantle.score(data, data.index(a), data.index(b)) / 100.0
    failed = [] if abs(got - want) < 0.0005 else [f'{a}/{b} {got:.6f}, expected {want}']
    vec_path = os.path.join(out_dir, 'semantle_vectors.npy')
    mib = arrays['vec'].nbytes / 2 ** 20
    if mib > MAX_MIB:
        failed.append(f'vectors {mib:.1f} MiB, over {MAX_MIB}')
    if failed and not force:
        sys.exit(f'canaries failed, nothing written: {failed}')
    if failed:
        log(f'canaries failed, written anyway (--force): {failed}')

    np.save(vec_path, arrays['vec'])
    words_path = os.path.join(out_dir, 'semantle_words.npz')
    np.savez_compressed(words_path, **{k: v for k, v in arrays.items() if k != 'vec'})
    np.save(os.path.join(cache, 'semantle_vectors_f32.npy'), f32)
    log(f'wrote {vec_path}: {os.path.getsize(vec_path) / 2 ** 20:.1f} MiB')
    log(f'wrote {words_path}: {os.path.getsize(words_path) / 2 ** 20:.2f} MiB; '
        f'{len(vocab):,} words, {len(suggest):,} suggestable')
    log(f'canary {a}/{b}: {got:.6f}')


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--cache', default=os.path.join(tempfile.gettempdir(), 'semantle_data_cache'))
    ap.add_argument('--out', default=DATA)
    ap.add_argument('--size', type=int, default=SIZE)
    ap.add_argument('--force', action='store_true',
                    help='write even if canaries fail: for trial builds, never for the shipped file')
    args = ap.parse_args()
    os.makedirs(args.cache, exist_ok=True)
    build(args.cache, args.out, args.size, args.force)


if __name__ == '__main__':
    main()
