# Contexto solver data

Two files back the `/contexto` solver (`functions/contexto.py`).
`scripts/build_contexto_data.py` builds them offline. The deployed app reads
them from disk and never fetches anything.

Contexto ranks about 40,000 words by how close their meaning is to the
secret word and shows a guess's position in that list (1 is the secret). It
doesn't say which word model it ranks with. Of the public models tried on
four real games (2026-12-20, Contexto's top 500 for each answer plus a few
far guesses), GloVe's Common Crawl vectors ranked words most like it:

| Model | Rank agreement with Contexto (Spearman, per game) |
|---|---|
| GloVe glove.42B.300d (Common Crawl, uncased) | 0.72, 0.65, 0.74, 0.46 |
| GloVe glove.840B.300d (Common Crawl, cased) | 0.40 to 0.64 |
| fastText crawl-300d-2M | 0.27 to 0.49 |
| ConceptNet Numberbatch (Chainle's vectors) | 0.29 to 0.49 |
| word2vec GoogleNews (Semantle's vectors) | 0.27 to 0.46 |
| GloVe glove.6B (Wikipedia + Gigaword, 50 to 300 dimensions) | 0.10 to 0.48 |

Six more games, played later and kept out of the choice, agreed the same
way: GloVe 42B 0.50 to 0.85, Numberbatch 0.22 to 0.63, word2vec 0.13 to 0.56.

So a position can't be matched exactly the way a Semantle score can. These
files hold GloVe 42B vectors for our own list of words, and each candidate's
neighbour table, so the solver can fit the shape of a player's positions
instead (see `functions/contexto.py`).

| File | Arrays | What they hold |
|---|---|---|
| `contexto_vectors.npy` | (one array) | One row of 300 numbers per word, as int8: each word's unit vector spread over the int8 range. Memory-mapped at run time (`np.load(mmap_mode='r')`) |
| `contexto_words.npz` | `words` | The words, lower case, candidates first (a word's id is its place here) |
| | `alpha`, `alpha_ids` | The words sorted, and their ids, for lookups by bisection |
| | `scale` | What each word's stored row is multiplied by to be unit length again |
| | `flags` | Bit 1: a candidate (may be the secret). Bit 2: WordNet has it as a noun. Bit 4: fine to suggest as a word to try or a hint |
| | `zipf` | How common each word is (wordfreq Zipf; 0 if wordfreq doesn't have it) |
| | `ranks` | The positions the neighbour table holds: 1, 2, 3, 5, 8 ... 40,000 |
| | `q` | Per candidate, float16: its cosine with the word at each of those positions in our own ranked list, scaled to Contexto's length |

The current files were built on 2026-12-20. They hold 50,016 words: our
ranked list of 50,000, plus the few candidates past it. 13,570 are
candidates (9,591 of them nouns). The vectors file is 14.3 MiB, the words
file 1.16 MiB. The build stops if the vectors pass 18 MiB.

Measured by the build: the worst gap between a cosine from the stored int8
rows and from the original float32 vectors was 0.0031 (4,000 random pairs;
the build stops past 0.02). Canaries: from their own positions for six far
words, `garden` and `kitchen` each come first.

How far Contexto's positions sit from ours, on all ten games: far words
(past 500, 92 of them) typically about 0.25 on the log scale (positions a
quarter to a third off either way), now and then much more (standard
deviation 0.5); words in its top 500 more.

`scripts/backtest_contexto.py` plays 300 made-up games against our own
ranked list (no Contexto data), each position given that much noise (0.4):
every game solved, median 8 guesses, mean 7.8, 90th percentile 10, worst
17. With `--no-split` (the best fit first all game): median 9, mean 8.7, 90th
percentile 12. Without noise the best fit alone is near exact (median 3), but
Contexto isn't our model. On the real games, replayed outside the repo from
the opener and always the first word to try (real positions where known,
else ours with the same noise), the mean was 8.4 guesses on the four the
settings were tuned on (8.9 for the best fit alone) and 9.3 on the six held
out (9.9). A solve takes about 20 ms, or
about 60 ms while every guess is far (the split guess).

Memory, measured in WSL with the app's malloc settings: loading the words
file adds 2 to 4 MB of anonymous memory (what Heroku's quota counts), and
solves about 1 MB more with one BLAS thread. With all threads, numpy's
BLAS keeps buffers of its own (about 10 MB on 16 cores), which Semantle's
and Chainle's solves already hold. The mapped vectors are file pages: page
cache, which the kernel can drop and Heroku reports as `memory_cache`, not
`memory_rss`.

## Sources and licences

| Source | Licence | Used for |
|---|---|---|
| [GloVe](https://nlp.stanford.edu/projects/glove/) glove.42B.300d, Jeffrey Pennington, Richard Socher and Christopher D. Manning, Stanford NLP | [Public Domain Dedication and License v1.0](https://opendatacommons.org/licenses/pddl/1-0/) | The vectors, and which words are in our ranked list |
| `chainle_data.npz` (see [`CHAINLE_DATA.md`](CHAINLE_DATA.md)): [WordNet 3.0](https://wordnet.princeton.edu/) parts of speech and base forms | WordNet 3.0 licence | Which words are candidates, and which are nouns |
| [ENABLE](https://github.com/MagicOctopusUrn/wordListsByLength) word list (`all_words_blossom.csv`) | Public domain | Which words are candidates (it leaves out names) |
| `phrase_words.tsv.gz` (see [`PHRASE_BANK.md`](PHRASE_BANK.md)): [wordfreq](https://github.com/rspeer/wordfreq) by Robyn Speer | Data [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) | How common each word is |
| `phrase_blocklist.txt` (see [`PHRASE_BANK.md`](PHRASE_BANK.md)), from [LDNOOBW](https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words) | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) | Filter: listed words are left out |

Every source allows commercial use, so the page can carry ads. No puzzle,
answer or word list from Contexto itself is in these files, and the stopword
list is our own. The day's word players find lives in the database
(`contexto_boards`), not here.

### Licences of the files here

Neither file is covered by the repository's MIT licence.

- `contexto_vectors.npy` is a derivative of the GloVe vectors, which are
  dedicated to the public domain under the
  [PDDL v1.0](https://opendatacommons.org/licenses/pddl/1-0/). Changes: only
  the rows for the words above are kept, each scaled to unit length and
  stored as int8.
- `contexto_words.npz` is shared under
  [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/), as an
  adaptation of wordfreq material (ShareAlike), with WordNet 3.0 material
  under its licence.

### Credits the sources ask for

- **GloVe:** Jeffrey Pennington, Richard Socher and Christopher D. Manning,
  "GloVe: Global Vectors for Word Representation", EMNLP 2014.
- **WordNet:** as in `CHAINLE_DATA.md`.
- **wordfreq and LDNOOBW:** as in `PHRASE_BANK.md`.

## How the words are chosen

- Our ranked list: the first 50,000 lower-case words of 2 to 20 letters in
  GloVe's own order (its commonest first), less our own list of English
  function words (Contexto turns those down as too common) and the
  offensive-word list. Its order stands in for Contexto's list when the
  neighbour table reads positions.
- Candidates: words WordNet has as a base form (not an inflection), in
  ENABLE, 3 letters or more, at Zipf 3.0 or more. Contexto's secrets are
  common words, mostly nouns; the solver gives nouns a small edge.

To rebuild: `python scripts/build_contexto_data.py` (streams the first
120,000 lines of GloVe's 1.9 GB zip, about 120 MB, into a cache folder
outside the repo).
