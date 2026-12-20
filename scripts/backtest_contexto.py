"""Backtest the Contexto solver against itself: no Contexto data.

Our own word data plays the game: a secret is a random common noun from the
candidates, and a guess's position is its place in our own ranked list
(the 50,000 words the neighbour table was built from), scaled to Contexto's
length. The player types the day's opener, then always the first word in
Words to try, until the secret comes up.

Contexto ranks with a model close to ours, not ours, so each position gets
log-normal noise (--noise): on four games James played (2026-12-20), far
words sat about 0.3-0.4 from our positions on the log scale. --no-split
plays the best fit first all game, the rule before the split guess.

    python scripts/backtest_contexto.py [--games 300] [--noise 0.4] [--no-split]
"""

import argparse
import os
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, os.pardir))

from build_contexto_data import CONTEXTO_SIZE, UNIVERSE  # noqa: E402
from functions import contexto as cx  # noqa: E402

DATA = os.path.join(HERE, os.pardir, 'datasets')
MAX_GUESSES = 60


def positions_for(d, secret):
    """Every word's position for this secret in our own list, scaled to
    Contexto's length: the secret is 1."""
    cos = cx._cosines(d, cx._unit(d, [secret]), 0, d.size)[:, 0]
    order = np.argsort(-cos, kind='stable')
    pos = np.empty(d.size, dtype=np.int64)
    pos[order] = np.arange(d.size)
    return np.maximum(1, np.round(pos * CONTEXTO_SIZE / UNIVERSE).astype(np.int64) + (pos > 0))


def play(d, secret, game_number, noise):
    pos = positions_for(d, secret)
    if noise:
        jitter = np.random.default_rng(1000 + game_number).normal(0, noise, d.size)
        pos = np.where(pos > 1, np.maximum(2, np.round(pos * np.exp(jitter))), 1).astype(np.int64)
    rows = []
    guess = cx.lookup(d, cx.opener(game_number))
    for n in range(1, MAX_GUESSES + 1):
        p = 1 if guess == secret else int(pos[guess])
        rows.append((guess, p))
        if p == 1:
            return n
        tries, _split = cx.suggest(d, rows, [i for i, _p in rows])
        if not tries:
            return None
        guess = tries[0]
    return None


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--games', type=int, default=300)
    ap.add_argument('--noise', type=float, default=0.4)
    ap.add_argument('--no-split', action='store_true')
    args = ap.parse_args()
    if args.no_split:
        cx.SPLIT_UNTIL = float('inf')
    d = cx.Data.from_files(os.path.join(DATA, 'contexto_words.npz'), os.path.join(DATA, 'contexto_vectors.npy'))
    nouns = np.flatnonzero((d.flags[:d.n_cand] & cx.NOUN) > 0)
    common = nouns[d.zipf[nouns] >= 3.5]
    rng = np.random.default_rng(7)
    secrets = rng.choice(common, size=min(args.games, len(common)), replace=False)
    t0 = time.time()
    counts = [play(d, int(s), k, args.noise) for k, s in enumerate(secrets)]
    solved = [c for c in counts if c]
    print(f'{len(counts)} games, noise {args.noise}{", no split" if args.no_split else ""}, '
          f'{time.time() - t0:.0f}s: solved {len(solved)} '
          f'({len(solved) / len(counts):.1%}) within {MAX_GUESSES}; guesses median {np.median(solved):.0f}, '
          f'mean {np.mean(solved):.2f}, 90th percentile {np.percentile(solved, 90):.0f}, worst {max(solved)}')


if __name__ == '__main__':
    main()
