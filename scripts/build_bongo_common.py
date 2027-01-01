"""Build the Bongo solver's common words: datasets/bongo_common.txt.

Bongo scores a "commonly known" word 30% higher. Its list of those is its own
and not ours to copy, so the /bongo solver (functions/bongo.py) takes the
lower-case words of 3 to 5 letters in SCOWL (Spell Checker Oriented Word
Lists, by Kevin Atkinson) up to size 50 instead. Size 50 came closest to what
the game does: see datasets/BONGO_DATA.md.

Build-time only, from the same release as scripts/build_weaver_words.py
(2020.12.07, from http://wordlist.aspell.net/), unpacked:

    python scripts/build_bongo_common.py <scowl folder> --check   # counts only
    python scripts/build_bongo_common.py <scowl folder>
"""

import argparse
import os
import re
import sys
from collections import Counter

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from build_weaver_words import SPELLINGS, read_words, release_name  # noqa: E402

OUT = os.path.join(HERE, os.pardir, 'datasets', 'bongo_common.txt')
MAX_SIZE = 50
WORD = re.compile(r'[a-z]{3,5}')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('scowl', help='the unpacked SCOWL release folder (it holds final/)')
    parser.add_argument('--check', action='store_true', help='print the counts, write nothing')
    args = parser.parse_args(argv)
    words = sorted(read_words(args.scowl, WORD, MAX_SIZE))
    lengths = Counter(map(len, words))
    print(f'{len(words)} words: ' + ', '.join(f'{lengths[n]} of {n} letters' for n in sorted(lengths)))
    if args.check:
        return 0
    header = (f'# {release_name(args.scowl)}, size {MAX_SIZE}, {" + ".join(SPELLINGS)}: '
              'lower-case a-z words of 3-5 letters. See BONGO_DATA.md.\n')
    # The same bytes on any machine, as build_weaver_words.py writes its own.
    with open(OUT, 'w', encoding='ascii', newline='\n') as fh:
        fh.write(header)
        fh.write('\n'.join(words) + '\n')
    print(f'wrote {os.path.normpath(OUT)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
