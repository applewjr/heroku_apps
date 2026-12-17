# Strands solver data

The `/strands` solver (`functions/strands.py`, `routes/strands.py`) traces
words through the 6x8 letter grid from two word lists, and ranks them with
word vectors. The deployed app reads them from disk and never fetches
anything; it never contacts the game.

| Data | Where it comes from | What it's for |
|---|---|---|
| Single words, 4-15 letters | `all_words_blossom.csv` (ENABLE), already in memory as `data.words` | The theme words and the hint words |
| `strands_lexicon.npz` | Built by `scripts/build_strands_lexicon.py` from `phrase_bank.tsv.gz` (see `PHRASE_BANK.md`) | Phrases and names ENABLE lacks: a spangram is often several words run together |
| Word vectors | Chainle's Numberbatch file (`chainle_data.npz`, see `CHAINLE_DATA.md`), shared with /chainle, /firsts and /connections | How close each word is to the theme, to the spangram and to the other theme words |
| Word popularity | `word_popularity.csv`, as the other solvers use it | The common words that earn the game's hints, and a small nudge between ties |
| Offensive terms | `phrase_blocklist.txt` (hashes only) | Kept out of the hint words |

## `strands_lexicon.npz`

| Array | What it holds |
|---|---|
| `keys` | Lower-case letters only (`icecream`), sorted, as fixed-width bytes (`S16`), memory-mapped and searched by bisection |
| `kind` | 1 a single name or term ENABLE lacks; 2 an everyday phrase (the bank's PHRASE and THING tags), or the made-up plural of one; 3 a name or title of more than one word |
| `spaces` | A bit for each letter a space follows, so `icecream` shows as ICE CREAM |
| `pop` | The phrase bank's popularity byte |
| `version` | The build's label |

Kept: phrases of 2-3 words and 6-16 letters, single keys of 4-15 letters.
Everyday phrases are all kept, each with a plural (HAND TOOL, HAND TOOLS),
since a spangram usually names a category. Names need some fame (popularity
22 and up) and titles more (30 and up), because each extra key is a chance
for the grid to spell a stray match. A made-up plural never replaces a real
key.

The current file (version `2026-12-16b`) holds 490,398 keys: 51,606 single
names, 339,477 everyday phrases (162,846 of them made-up plurals) and 99,315
names and titles of more than one word. It is 2.6 MB on disk; mapped, it
costs the process about the pages a solve touches.

Rebuild, from files already in the repo:

    python scripts/build_strands_lexicon.py --check   # counts only
    python scripts/build_strands_lexicon.py

The solver's version code (`routes/strands.py` `solver_version`), which the
Accuracy tab shows against each first pass, comes from the build's label
(`VERSION` in the script) and its number of keys, not from the file's
bytes. Change `VERSION` with any change to what the build keeps; a rebuild
of the same data keeps the same code.

## Sources and licences

| Source | Licence | Used for |
|---|---|---|
| [ENABLE](https://github.com/MagicOctopusUrn/wordListsByLength) word list | Public domain | Single words |
| [Wiktionary](https://en.wiktionary.org), by Wiktionary contributors, through the phrase bank | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | Everyday phrases |
| [WordNet 3.0](https://wordnet.princeton.edu), through the phrase bank | WordNet 3.0 licence ([`licenses/WordNet-3.0-LICENSE.txt`](licenses/WordNet-3.0-LICENSE.txt)) | Everyday phrases |
| [Wikidata](https://www.wikidata.org), through the phrase bank | [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) | Names and titles |
| [wordfreq](https://github.com/rspeer/wordfreq) by Robyn Speer, through the phrase bank | Data [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | The phrases' popularity |
| [ConceptNet Numberbatch](https://github.com/commonsense/conceptnet-numberbatch) 19.08, through Chainle's file | [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | Word vectors |
| [LDNOOBW](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words), as hashes | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Offensive terms |

`strands_lexicon.npz` is derived from CC BY-SA 4.0 data, so it is shared
under CC BY-SA 4.0 too. The page's "Data sources and licences" section gives
the same credits. No puzzle, answer or word list of the game is used
anywhere, in the data or in the tests.
