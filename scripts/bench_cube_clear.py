"""Time the Cube Clear solver on made-up boards, to set the solve budget.

    python scripts/bench_cube_clear.py                      # 200 boards, 2.5 s each
    python scripts/bench_cube_clear.py --boards 50 --seconds 1.5 --seed 7
    python scripts/bench_cube_clear.py --file C:/path/boards.txt

Every board here is invented: 36 letters drawn at random by English letter
frequency, never a real puzzle's (real puzzles are built to clear in a few
words, so they come out easier than these). --file reads boards kept
outside the repo instead, one board a line as 6 rows of 6 letters
separated by '/' or spaces; anything after a '#' is a comment.

Each board is planned the way routes/cube_clear.py plans it (the plain word
list, no crowd corrections), with the budget given. The report gives how
many boards got a clear and how many of those were proven the fewest words,
the spread of word counts, plan times, and how many boards' moves were
worked out. The plan's own memory is measured with tracemalloc on the
first few boards.
"""

import argparse
import os
import random
import statistics
import sys
import time
import tracemalloc
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, os.pardir))

import data  # noqa: E402
from functions import cube_clear as cc  # noqa: E402

# Letters by rough English frequency (each letter's count out of 100).
LETTERS = ('E' * 12 + 'T' * 9 + 'A' * 8 + 'O' * 7 + 'I' * 7 + 'N' * 7 + 'S' * 6 + 'R' * 6 + 'H' * 5
           + 'L' * 4 + 'D' * 4 + 'C' * 3 + 'U' * 3 + 'M' * 3 + 'F' * 2 + 'P' * 2 + 'G' * 2 + 'W' * 2
           + 'Y' * 2 + 'B' + 'V' + 'K' + 'J' + 'X' + 'Q' + 'Z')
MEASURE_MEMORY = 5


def made_up(rng):
    return [''.join(rng.choice(LETTERS) for _ in range(cc.WIDTH)) for _ in range(cc.HEIGHT)]


def from_file(path):
    boards = []
    with open(path, encoding='utf-8') as f:
        for line in f:
            text = line.split('#')[0].replace('/', ' ').split()
            if text:
                boards.append(text)
    return boards


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--boards', type=int, default=200)
    ap.add_argument('--seconds', type=float, default=2.5)
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--file', help='boards kept outside the repo, one a line')
    args = ap.parse_args()

    lexicon = cc.Lexicon.build(data.words)
    if args.file:
        boards = from_file(args.file)
    else:
        rng = random.Random(args.seed)
        boards = [made_up(rng) for _ in range(args.boards)]

    statuses, counts, times, generated, peaks = Counter(), Counter(), [], [], []
    for k, rows in enumerate(boards):
        height, columns = cc.parse_board(rows)
        if k < MEASURE_MEMORY:
            tracemalloc.start()
        start = time.perf_counter()
        plan = cc.plan(height, columns, lexicon, data.word_pop, seconds=args.seconds)
        times.append(time.perf_counter() - start)
        if k < MEASURE_MEMORY:
            peaks.append(tracemalloc.get_traced_memory()[1] / 2 ** 20)
            tracemalloc.stop()
        statuses[plan['status']] += 1
        counts[(plan['status'], plan['words'])] += 1
        generated.append(plan.get('generated', 0))
        if args.file:
            print(f"{'/'.join(rows)}  {plan['status']:7s} {plan['words']}  "
                  f"{' + '.join(s['word'] for s in plan['route'])}  {times[-1]:.2f} s")

    n = len(boards)
    if not n:
        print('\nNo boards to time.')
        return
    cleared = statuses['fewest'] + statuses['found']
    print(f'\n{n} boards, {args.seconds} s budget each')
    print(f'  a full clear: {cleared} ({100 * cleared / n:.0f}%), proven fewest: {statuses["fewest"]} '
          f'({100 * statuses["fewest"] / n:.0f}%), no clear found: {statuses["stuck"]}, no word: {statuses["no_words"]}')
    for (status, words), c in sorted(counts.items(), key=lambda kv: (kv[0][0], kv[0][1] or 0)):
        print(f'  {status:8s} {words} words: {c}')
    # A 90th percentile of fewer than 10 times says nothing the longest doesn't.
    p90 = f'90th percentile {statistics.quantiles(times, n=10)[-1]:.2f} s, ' if n >= 10 else ''
    print(f'  plan time: median {statistics.median(times):.2f} s, {p90}longest {max(times):.2f} s')
    print(f'  boards worked out per plan: median {statistics.median(generated):.0f}, most {max(generated)}')
    if peaks:
        print(f'  plan memory (tracemalloc peak, first {len(peaks)}): most {max(peaks):.1f} MB')


if __name__ == '__main__':
    main()
