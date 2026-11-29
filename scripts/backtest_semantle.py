"""Backtest the Semantle solver on made-up games (functions/semantle.py).

Each game's secret is a common word from our own list (Semantle draws its
secrets from popular words). Its scores are worked out the way the game does:
the cosine of the original float32 vectors, times 100, rounded to two
decimals. The float32 copy is left in the build cache by
scripts/build_semantle_data.py; the solver itself uses the shipped data, as
the site does. No Semantle puzzle or answer is used.

Two kinds of player:
  guided   plays the solver's opener, then each guess it suggests, until
           it names one word;
  own      plays common words of their own choosing (random), typing each
           score in, until the solver names one word.

Reports how many scores were typed before the answer was named, any game
where the named word was wrong (should be none), and solve times.

    python scripts/backtest_semantle.py [--games 1000] [--seed 1] [--data DIR] [--cache DIR]

--data is the build to test (the build's --out; datasets/ by default) and
--cache the folder its float32 copy was left in. Every build leaves that copy
in its cache whatever --out it wrote to, so a trial build replaces the
shipped data's copy: the backtest checks the copy row by row against the
build's own vectors, and stops if they are another build's.
"""

import argparse
import os
import sys
import tempfile
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, os.pardir))

from functions import semantle as s  # noqa: E402

SECRET_ZIPF = 4.0
MAX_TURNS = 8
# A word's float32 vector and its stored int16 one point the same way to
# within storage rounding (a cosine of 1 less about 1e-8); two different
# words almost never come this close.
SAME_ROW = 0.999


def check_pairing(data, f32):
    """Stop unless the float32 copy holds this build's words, row for row."""
    if f32.ndim != 2 or f32.shape != (data.size, s.DIMS):
        sys.exit(f'the float32 copy is {f32.shape}, the build {data.size:,} words of {s.DIMS}: '
                 'pass the --data and --cache of one build, or rebuild')
    worst = 1.0
    for start in range(0, data.size, s.CHUNK):
        ids = np.arange(start, min(start + s.CHUNK, data.size))
        rows = np.asarray(f32[ids], dtype=np.float32)
        rows /= np.linalg.norm(rows, axis=1, keepdims=True)
        worst = min(worst, float(np.einsum('ij,ij->i', s._unit(data, ids), rows).min()))
    if worst < SAME_ROW:
        sys.exit(f'the float32 copy is another build\'s (a row matches its word only to {worst:.4f}): '
                 'pass the --data and --cache of one build, or rebuild')


def play(data, f32, secret, first, chooser, rng):
    """Scores typed until the solver names one word: (typed, named id or
    None, seconds per solve)."""
    rows, times = [], []
    guess = first
    for turn in range(1, MAX_TURNS + 1):
        true = round(float(f32[guess] @ f32[secret]) * 100.0, 2)
        rows.append((data.word(guess), true, 2))
        t = time.perf_counter()
        got = s.fit(data, rows)
        times.append(time.perf_counter() - t)
        left = got['survivors']
        if len(left) == 1:
            return turn, int(left[0]), times
        if len(left) == 0:
            return turn, None, times
        guessed = [i for i in got['ids'] if i >= 0]
        t = time.perf_counter()
        guess = chooser(left, guessed, rng)
        times[-1] += time.perf_counter() - t
        if guess is None:
            return turn, None, times
    return MAX_TURNS + 1, None, times


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--games', type=int, default=1000)
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--data', default=os.path.join(HERE, os.pardir, 'datasets'))
    ap.add_argument('--cache', default=os.path.join(tempfile.gettempdir(), 'semantle_data_cache'))
    args = ap.parse_args()
    data = s.Data.from_files(os.path.join(args.data, 'semantle_words.npz'),
                             os.path.join(args.data, 'semantle_vectors.npy'))
    f32 = np.load(os.path.join(args.cache, 'semantle_vectors_f32.npy'), mmap_mode='r')
    check_pairing(data, f32)
    rng = np.random.default_rng(args.seed)
    common = np.flatnonzero((data.flags & s.SUGGEST).astype(bool) & (data.zipf >= SECRET_ZIPF))
    secrets = rng.choice(common, size=args.games, replace=False)

    def guided(left, guessed, _rng):
        return s.next_guess(data, left, guessed)

    def own(left, guessed, rng_):
        while True:
            g = int(rng_.choice(common))
            if g not in guessed:
                return g

    for name, chooser in (('guided', guided), ('own', own)):
        typed, wrong, failed, times = [], 0, 0, []
        for k, secret in enumerate(secrets):
            first = data.index(s.opener(k)) if name == 'guided' else int(rng.choice(common))
            if first == secret:
                continue
            n, named, t = play(data, f32, int(secret), first, chooser, rng)
            times += t
            if named is None:
                failed += 1
            elif named != secret:
                wrong += 1
            else:
                typed.append(n)
        typed = np.array(typed)
        counts = {n: int((typed == n).sum()) for n in sorted(set(typed.tolist()))}
        print(f'{name}: {len(typed)} named right, {wrong} wrong, {failed} not named in {MAX_TURNS}')
        print(f'  scores typed before the answer: {counts}; mean {typed.mean():.2f}')
        print(f'  solve time p50 {np.percentile(times, 50) * 1000:.0f} ms, '
              f'p95 {np.percentile(times, 95) * 1000:.0f} ms, max {max(times) * 1000:.0f} ms')


if __name__ == '__main__':
    main()
