"""Build the Weaver solver's word list: datasets/weaver_words.txt.

The /weaver solver (functions/weaver.py) climbs word ladders: four- and
five-letter words, one letter changed per step. Its words come from SCOWL
(Spell Checker Oriented Word Lists, by Kevin Atkinson), size 60, the size
SCOWL recommends for spell checking: the files `english-words.N` and
`american-words.N` for every N up to 60. Only lower-case a-z words of 4 or 5
letters are kept, so names, abbreviations, contractions and accented words
all drop out. See datasets/WEAVER_DATA.md.

Build-time only. SCOWL isn't in the repo: download a release (the build in
use is 2020.12.07, from http://wordlist.aspell.net/), unpack it, and pass
its folder:

    python scripts/build_weaver_words.py <scowl folder> --check   # counts only
    python scripts/build_weaver_words.py <scowl folder>
"""

import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, os.pardir, 'datasets', 'weaver_words.txt')

# The SCOWL size, and the spellings: words common to every spelling, then
# the American ones.
MAX_SIZE = 60
SPELLINGS = ('english', 'american')
WORD = re.compile(r'[a-z]{4,5}')
FILE = re.compile(r'([a-z]+)-words\.(\d+)')


def read_words(folder, pattern=WORD, max_size=MAX_SIZE):
    """{word} from the release's final/ word files up to max_size
    (scripts/build_bongo_common.py reads others with it)."""
    final = os.path.join(folder, 'final')
    if not os.path.isdir(final):
        raise SystemExit(f'no final/ folder in {folder}: pass the unpacked SCOWL release')
    found, files = set(), 0
    for name in sorted(os.listdir(final)):
        m = FILE.fullmatch(name)
        if not m or m.group(1) not in SPELLINGS or int(m.group(2)) > max_size:
            continue
        files += 1
        # SCOWL's files are ISO-8859-1.
        with open(os.path.join(final, name), encoding='latin-1') as fh:
            for line in fh:
                word = line.strip()
                if pattern.fullmatch(word):
                    found.add(word)
    if not files:
        raise SystemExit(f'no english-words or american-words files in {final}')
    return found


def release_name(folder):
    """The release's name from its folder (scowl-2020.12.07), for the header.
    Escaped to plain ASCII on one line, so an odd folder name can neither fail
    the write (after the old file is already emptied) nor split the header."""
    return os.path.basename(os.path.normpath(folder)).encode('unicode_escape').decode('ascii')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('scowl', help='the unpacked SCOWL release folder (it holds final/)')
    parser.add_argument('--check', action='store_true', help='print the counts, write nothing')
    args = parser.parse_args(argv)
    words = sorted(read_words(args.scowl))
    fours = sum(1 for w in words if len(w) == 4)
    print(f'{len(words)} words: {fours} of 4 letters, {len(words) - fours} of 5')
    if args.check:
        return 0
    header = (f'# {release_name(args.scowl)}, size {MAX_SIZE}, {" + ".join(SPELLINGS)}: '
              'lower-case a-z words of 4-5 letters. See WEAVER_DATA.md.\n')
    # newline='\n' and a plain write: one word a line, the same bytes on any
    # machine.
    with open(OUT, 'w', encoding='ascii', newline='\n') as fh:
        fh.write(header)
        fh.write('\n'.join(words) + '\n')
    print(f'wrote {os.path.normpath(OUT)}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
