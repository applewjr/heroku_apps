# Bongo solver data

The `/bongo` solver (`functions/bongo.py`, `routes/bongo.py`) picks five row
words and a bonus word from the day's tiles. The deployed app reads its files
from disk and never fetches anything; it never contacts Puzzmo.

| Data | Where it comes from | What it's for |
|---|---|---|
| Word list | The main list (`data.words`), cut to 3, 4 and 5 letters | Every word a row or the bonus line can hold |
| `bongo_common.txt` | Built by `scripts/build_bongo_common.py` from SCOWL | Which words are likely to get the game's +30% for a commonly known word |
| Word popularity | `word_popularity.csv`, as the other solvers use it | The "rare" tag, and choosing between boards worth the same |
| Offensive terms | `phrase_blocklist.txt` (hashes only) | Never put up as an answer |

Players' corrections (`bongo_invalid_words`, `bongo_added_words`, see
`mysql_tables/bongo_crowd.sql`) are applied on top of the main list in
memory; the files never change at runtime.

## `bongo_common.txt`

Bongo gives a commonly known word 30% more points, and its list of those
words is its own, so it isn't used here. This file is a stand-in: one word a
line, after a header line starting with `#`, the lower-case a-z words of 3 to
5 letters in SCOWL (Spell Checker Oriented Word Lists) up to size 50. That is
the files `english-words.N` (words common to every spelling) and
`american-words.N` for every N up to 50. Names, abbreviations, contractions
and accented words drop out.

The current file is built from the SCOWL 2020.12.07 release: 7,331 words,
586 of 3 letters, 2,302 of 4 and 4,443 of 5, 41 KB.

How good a stand-in: 188 words of the main list, common and rare, were played
on the game on 2027-01-01. The game took all 188. SCOWL 50 said the right
thing about the +30% for 178 of them; the best popularity cutoff managed 150.
A wrong one moves a board's score by a few points, and a player can set it
right on the page for their own solve.

Rebuild: download a SCOWL release from http://wordlist.aspell.net/, unpack
it, and pass its folder:

    python scripts/build_bongo_common.py <scowl folder> --check   # counts only
    python scripts/build_bongo_common.py <scowl folder>

## Sources and licences

| Source | Licence | Used for |
|---|---|---|
| ENABLE, through the main word list | Public domain | The words |
| [SCOWL](http://wordlist.aspell.net/) by Kevin Atkinson, release 2020.12.07 | SCOWL's permission notice: any use, provided the copyright notice is kept. In full, with the notices of the lists SCOWL is built from, in [`licenses/SCOWL-Copyright.txt`](licenses/SCOWL-Copyright.txt) | `bongo_common.txt` |
| Peter Norvig's English word counts, gaps filled from [wordfreq](https://github.com/rspeer/wordfreq) by Robyn Speer, through `word_popularity.csv` | Data [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | Word popularity |
| [LDNOOBW](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words), as hashes | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Offensive terms |

SCOWL notice: Copyright 2000-2018 by Kevin Atkinson. Permission to use,
copy, modify, distribute and sell these word lists, the associated scripts,
the output created from the scripts, and its documentation for any purpose
is hereby granted without fee, provided that the above copyright notice
appears in all copies and that both that copyright notice and this
permission notice appear in supporting documentation. Kevin Atkinson makes
no representations about the suitability of this array for any purpose. It
is provided "as is" without express or implied warranty.
