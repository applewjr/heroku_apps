# Weaver solver data

The `/weaver` solver (`functions/weaver.py`, `routes/weaver.py`) climbs word
ladders over one word list, and ranks equally short ladders by how common
their words are. The deployed app reads the file from disk and never
fetches anything; it never contacts the game.

| Data | Where it comes from | What it's for |
|---|---|---|
| `weaver_words.txt` | Built by `scripts/build_weaver_words.py` from SCOWL | Every word a ladder can step on |
| Word popularity | `word_popularity.csv`, as the other solvers use it | Among the shortest ladders, the one whose rarest word is the most common |
| Offensive terms | `phrase_blocklist.txt` (hashes only) | Scored lowest, so a ladder uses one only when every shortest ladder needs it |

## `weaver_words.txt`

One word a line, after a header line starting with `#`: the lower-case a-z
words of 4 or 5 letters in SCOWL (Spell Checker Oriented Word Lists) size
60, the size SCOWL recommends for spell checking. That is the files
`english-words.N` (words common to every spelling) and `american-words.N`
for every N up to 60. Names, abbreviations, contractions and accented words
drop out.

The current file is built from the SCOWL 2020.12.07 release: 7,635 words,
2,572 of 4 letters and 5,063 of 5, 43 KB. The solver builds its neighbour
index from it once per process (about 15 ms).

Players' corrections (`weaver_invalid_words`, `weaver_added_words`, see
`mysql_tables/weaver_crowd.sql`) are applied on top in memory; the file
itself never changes at runtime.

Rebuild: download a SCOWL release from http://wordlist.aspell.net/, unpack
it, and pass its folder:

    python scripts/build_weaver_words.py <scowl folder> --check   # counts only
    python scripts/build_weaver_words.py <scowl folder>

## Sources and licences

| Source | Licence | Used for |
|---|---|---|
| [SCOWL](http://wordlist.aspell.net/) by Kevin Atkinson, release 2020.12.07 | SCOWL's permission notice: any use, provided the copyright notice is kept. In full, with the notices of the lists SCOWL is built from, in [`licenses/SCOWL-Copyright.txt`](licenses/SCOWL-Copyright.txt) | The words |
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
