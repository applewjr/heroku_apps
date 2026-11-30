# Semantle solver data

Two files back the `/semantle` solver (`functions/semantle.py`).
`scripts/build_semantle_data.py` builds them offline. The deployed app reads
them from disk and never fetches anything.

Semantle's score for a guess is the cosine similarity of two words' vectors
in Google's word2vec model (GoogleNews-vectors-negative300, per Semantle's
FAQ), times 100, shown to two decimals. These files hold those same vectors
for our own list of words, so the solver can work out any word's score
against a player's guesses.

| File | Arrays | What they hold |
|---|---|---|
| `semantle_vectors.npy` | (one array) | One row of 300 numbers per word, as int16: each word's unit vector spread over the whole int16 range. Memory-mapped at run time (`np.load(mmap_mode='r')`), so the operating system reads it from the file as solves need it |
| `semantle_words.npz` | `vocab` | The words, lower case, sorted (a word's id is its place here, searched by bisection) |
| | `zipf` | How common each word is (wordfreq Zipf; 0 if wordfreq doesn't have it) |
| | `flags` | Bit 1: a word the solver may suggest, as a guess or a hint (an ENABLE word of 3+ letters at Zipf 3 or more) |
| | `factor` | What each word's stored row is multiplied by to be unit length again |
| | `margin` | The largest gap the build measured between a score from these files and from the original float32 vectors, plus room, in points |

The current files were built on 2026-11-28. They hold 40,000 words (22,403
suggestable): every word of ours at Zipf 3.0 or more (26,037), and the rest
in the vectors' own order (Google News frequency). The vectors file is 22.9
MiB, the words file 0.3 MiB. The build stops if the vectors pass 26 MiB.

Measured by the build: the worst gap between a stored score and the original
was 0.0014 points (over 2 million random pairs and 100,000 nearest-neighbour
pairs); `margin` is 0.0021. int16 with a factor per word is 7 times tighter
than float16 (0.0098 points, tried first) at the same size. Canary: woman /
man scores 76.6401, as gensim's documentation shows for these vectors.

`scripts/backtest_semantle.py` plays 1,000 made-up games (a common word as
the secret, its scores worked out from the original vectors, rounded to two
decimals). On these files: every game named the right word, none wrong;
following the solver's suggestions, 2 typed scores named it in 98.5% of
games and 1 in 1.5%; with a player's own random guesses, 2 scores in 96.7%,
3 in 1.8%. A solve takes about 10 ms. (A suggested next guess is never a
word still in the running, so it can't give the answer away.)

Memory, measured in WSL with the app's malloc settings: loading the words
file adds 2.8 MB of anonymous memory (what Heroku's quota counts), solves
another 3.7 MB of working space. The mapped vectors show up as about 29 MB
of file pages once solves have read them: page cache, which the kernel can
drop and Heroku reports as `memory_cache`, not `memory_rss`.

## Sources and licences

| Source | Licence | Used for |
|---|---|---|
| [word2vec](https://code.google.com/archive/p/word2vec/) GoogleNews-vectors-negative300, Tomas Mikolov and Google | [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) (`licenses/Apache-2.0.txt`) | The vectors |
| [ENABLE](https://github.com/MagicOctopusUrn/wordListsByLength) word list (`all_words_blossom.csv`) | Public domain | Which words are kept and suggested |
| `phrase_words.tsv.gz` (see [`PHRASE_BANK.md`](PHRASE_BANK.md)): [wordfreq](https://github.com/rspeer/wordfreq) by Robyn Speer | Data [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | Which words are kept, and how common each is |
| `phrase_blocklist.txt` (see [`PHRASE_BANK.md`](PHRASE_BANK.md)), from [LDNOOBW](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Filter: listed words are left out |

Every source allows commercial use, so the page can carry ads. No puzzle,
answer or word list from Semantle itself is in these files. The day's word
players' scores name lives in the database (`semantle_boards`), not here.

### Licences of the files here

Neither file is covered by the repository's MIT licence.

- `semantle_vectors.npy` is a derivative of the word2vec vectors and keeps
  their [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0)
  (`licenses/Apache-2.0.txt`). Changes: only the rows for the words above are
  kept, each scaled to unit length and stored as int16.
- `semantle_words.npz` is shared under
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), as an
  adaptation of wordfreq material (ShareAlike).

### Credits the sources ask for

- **word2vec:** Tomas Mikolov, Kai Chen, Greg Corrado and Jeffrey Dean,
  "Efficient Estimation of Word Representations in Vector Space", 2013.
- **wordfreq and LDNOOBW:** as in `PHRASE_BANK.md`.

## How the words are chosen

- Lower-case words of 2 to 20 letters that the vectors have, in ENABLE or at
  Zipf 2.5 or more in wordfreq, and not on the offensive-word list. Names and
  other capitalised words are left out, as Semantle leaves them out of its
  secret words.
- Of those (96,681 in this build), every word at Zipf 3.0 or more is kept,
  then the rest in Google News frequency order, up to 40,000. Inflected forms
  stay: Semantle's own closest words are often plurals and past tenses.

To rebuild: `python scripts/build_semantle_data.py` (downloads the 1.7 GB
vectors into a cache folder outside the repo, and leaves a float32 copy of
the chosen vectors there for `scripts/backtest_semantle.py`).
