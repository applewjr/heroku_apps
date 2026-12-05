"""Semantle solver engine. Pure functions over static data, no Flask or DB.

Semantle scores a guess by how close its meaning is to the secret word: the
cosine similarity of the two words' vectors in Google's word2vec model
(GoogleNews-vectors-negative300), times 100, shown to two decimals. So a
score is exact. Of the tens of thousands of words, only a few sit at exactly
that similarity to a guess, and two scores together usually leave a single
word: the secret.

This engine keeps the words whose similarity to every scored guess matches
its score (fit), suggests the guess that best splits the words still left
(next_guess), and once one is left, builds hints toward it (hints).

The data (datasets/semantle_vectors.npy and datasets/semantle_words.npz,
built by scripts/build_semantle_data.py) are those same vectors for our own
list of English words, never Semantle's: unit length, stored as 16-bit
integers with a scale per word. That keeps every similarity within a few
thousandths of a point of the game's; the build measures how far, and stores
it as `margin`. The vectors are memory-mapped: the operating system reads
them from the file as a solve needs them, so they cost the app next to no
memory of its own.
"""

import os
import re

import numpy as np

from functions.chainle import _us_spelling

DIMS = 300
# Rows per matmul block: one block's float32 copy is ~10 MB.
CHUNK = 8192

# flags bits
SUGGEST = 1   # a common word: fine to suggest as a guess or a hint

# The guesses next_guess chooses among: this many of the commonest
# suggestable words, never one still left.
GUESS_POOL = 3000
# Nor a form of one of this many likeliest words left (GARDENS for GARDEN).
FORM_CHECK = 30
# Of the words still left, the commonest this many are weighed when choosing
# the next guess (after two scores there are rarely more than a few).
SPLIT_MAX = 400
# How the words still left are weighed against each other. Semantle draws its
# secret words from a list of popular words (its FAQ), so a word this common
# or more counts in full and a rarer one less, a tenth per Zipf point.
PRIOR_FULL_ZIPF = 3.5
# Hint words are common, so a player knows them.
HINT_ZIPF = 3.3
# Stepping-stone hints: three words, at these shares of the way from the
# player's best score (or COLD_FLOOR, if better) up to the closest hint word.
HINT_STEPS = (0.45, 0.75, 1.0)
COLD_FLOOR = 15.0
# The most guesses one solve looks at.
MAX_ROWS = 60
# Opening guesses, for a player with none yet: plain, common words. Any word
# leaves only a few dozen words, so which one hardly matters.
OPENERS = ('house', 'water', 'music', 'animal', 'money', 'family', 'science', 'paper', 'river', 'energy')

MAX_WORD = 20
_WORD = re.compile(r'[a-z]{1,%d}' % MAX_WORD)
# A score as typed: up to 100 either side of zero, up to 4 decimals. The
# point may come first (.42, -.42) or last (42.), as people type them.
_SCORE = re.compile(r'-?(?:\d{1,3}(?:\.(\d{0,4}))?|\.(\d{1,4}))')


class Data:
    """The word data: vocab (sorted, as bytes), each word's wordfreq Zipf and
    flags, the vectors ((size, DIMS) int16, memory-mapped when read from
    disk) with `factor`, what each word's row is multiplied by to be unit
    length, and the margin: how far in points a similarity from these can
    sit from the original vectors'."""

    def __init__(self, vocab, zipf, flags, factor, vec, margin):
        self.vocab = vocab
        self.zipf = zipf.astype(np.float32)
        self.flags = flags
        self.factor = factor.astype(np.float32)
        self.vec = vec
        self.margin = float(margin)
        self.size = len(vocab)
        # How the words left are weighed (PRIOR_FULL_ZIPF).
        self.prior = np.power(10.0, np.minimum(self.zipf - PRIOR_FULL_ZIPF, 0.0)).astype(np.float32)
        suggest = np.flatnonzero(flags & SUGGEST)
        # Suggestable words, commonest first: the guess pool's source.
        self.by_zipf = suggest[np.argsort(-self.zipf[suggest], kind='stable')]

    @classmethod
    def from_files(cls, words_path, vec_path):
        with np.load(words_path, allow_pickle=False) as z:
            arrays = {k: z[k] for k in ('vocab', 'zipf', 'flags', 'factor', 'margin')}
        vec = np.load(vec_path, mmap_mode='r', allow_pickle=False)
        if vec.dtype != np.int16 or vec.shape != (len(arrays['vocab']), DIMS):
            raise ValueError(f'vectors are {vec.dtype} {vec.shape}, words {len(arrays["vocab"])}')
        return cls(vec=vec, **arrays)

    def index(self, word):
        """The word's id, or -1 if the list doesn't have it."""
        if not _WORD.fullmatch(word):
            return -1
        key = word.encode('ascii')
        i = int(np.searchsorted(self.vocab, key))
        return i if i < self.size and self.vocab[i] == key else -1

    def word(self, i):
        return self.vocab[i].decode('ascii')


def pack(vectors, zipf=None, suggest=(), margin=0.0):
    """The arrays Data takes, from {word: vector} (any length; stored unit
    length, as int16 with a factor per word), {word: Zipf} and the
    suggestable words. For the build script and tests."""
    zipf = zipf or {}
    suggest = set(suggest)
    words = sorted(vectors)
    unit = np.array([np.asarray(vectors[w], dtype=np.float64) for w in words]).reshape(len(words), -1)
    unit /= np.linalg.norm(unit, axis=1, keepdims=True)
    # Each row spread over the whole int16 range, then the factor that makes
    # the stored row unit length again.
    vec = np.round(unit * (32767.0 / np.abs(unit).max(axis=1, keepdims=True))).astype(np.int16)
    factor = 1.0 / np.linalg.norm(vec.astype(np.float64), axis=1)
    return {
        'vocab': np.array([w.encode('ascii') for w in words]),
        'zipf': np.array([zipf.get(w, 0.0) for w in words], dtype=np.float16),
        'flags': np.array([SUGGEST if w in suggest else 0 for w in words], dtype=np.uint8),
        'factor': factor.astype(np.float32),
        'vec': vec,
        'margin': np.float32(margin),
    }


# --- similarity -------------------------------------------------------------------

def _unit(data, ids):
    """The listed words' unit vectors, as float32 rows: (len(ids), DIMS)."""
    ids = np.asarray(ids, dtype=np.int64)
    return np.asarray(data.vec[ids], dtype=np.float32) * data.factor[ids, None]


def _scores(data, rows):
    """Every word's score (cosine x 100) against each unit row:
    (len(rows), size) float32."""
    out = np.empty((rows.shape[0], data.size), dtype=np.float32)
    cols = rows.T * 100.0
    for s in range(0, data.size, CHUNK):
        e = min(s + CHUNK, data.size)
        out[:, s:e] = (np.asarray(data.vec[s:e], dtype=np.float32) @ cols).T * data.factor[s:e]
    return out


def score(data, a, b):
    """Semantle's score for two word ids, as this data has it."""
    u = _unit(data, [a, b])
    return float(u[0] @ u[1]) * 100.0


def tolerance(data, decimals):
    """How far, in points, a word's score may sit from a score typed with
    this many decimals and still fit: half the last digit (the game rounds),
    plus the storage margin."""
    return 0.5 * 10.0 ** -min(decimals, 4) + data.margin


def lookup(data, word):
    """The id Semantle would score a typed word as: the word, or its American
    spelling if only that is in the list (the game Americanises the same
    way). -1 if neither is."""
    i = data.index(word)
    if i < 0:
        us = _us_spelling(word)
        if us != word:
            i = data.index(us)
    return i


def parse_score(text):
    """(score, decimals) from a score as typed, or None."""
    text = text.strip() if isinstance(text, str) else ''
    m = _SCORE.fullmatch(text)
    if not m:
        return None
    value = float(text)
    if not -100.0 <= value <= 100.0:
        return None
    return value, len(m.group(1) or m.group(2) or '')


# --- fitting the scores -----------------------------------------------------------

def fit(data, rows, removed=()):
    """Which words fit every scored guess.

    rows    -- [(word, score, decimals)], lower-case words
    removed -- words Semantle doesn't know (crowd corrections): never left

    Returns a dict:
      ids       the row ids (-1 for a word not in the list), row by row
      survivors the word ids that fit every scored row, likeliest first
      odd_row   when nothing fits: the row that every near fit breaks, else None
      solved_by the row whose score is 100 (its word is the secret), else None
    """
    ids = [lookup(data, w) for w, _s, _d in rows]
    used = [k for k, i in enumerate(ids) if i >= 0]
    out = {'ids': ids, 'survivors': np.empty(0, dtype=np.int64), 'odd_row': None, 'solved_by': None}
    for k in used:
        if rows[k][1] >= 100.0 - tolerance(data, rows[k][2]):
            out['solved_by'] = k
            out['survivors'] = np.array([ids[k]], dtype=np.int64)
            return out
    if not used:
        return out
    used = used[:MAX_ROWS]
    row_ids = [ids[k] for k in used]
    scores = _scores(data, _unit(data, row_ids))
    target = np.array([rows[k][1] for k in used], dtype=np.float32)[:, None]
    tol = np.array([tolerance(data, rows[k][2]) for k in used], dtype=np.float32)[:, None]
    bad = np.abs(scores - target) > tol
    broken = bad.sum(axis=0)
    # A guessed word isn't the secret (its score would be 100), and nor is a
    # word Semantle doesn't know.
    shut = set(row_ids)
    shut.update(i for i in (data.index(w) for w in removed) if i >= 0)
    if shut:
        broken[list(shut)] = len(used) + 1
    survivors = np.flatnonzero(broken == 0)
    if len(survivors):
        err = np.abs(scores[:, survivors] - target).max(axis=0)
        order = np.lexsort((err, -data.prior[survivors]))
        out['survivors'] = survivors[order]
        return out
    if len(used) >= 2:
        # Nothing fits: likely one mistyped row. The words that break only
        # one row point at it; the row whose such words include the likeliest.
        near = np.flatnonzero(broken == 1)
        if len(near):
            which = bad[:, near].argmax(axis=0)
            best = {}
            for j, w in zip(which, data.prior[near]):
                best[j] = max(best.get(j, 0.0), float(w))
            out['odd_row'] = used[max(best, key=best.get)]
    return out


# --- the next guess ---------------------------------------------------------------

def _expected_left(scores, weights, width):
    """For each guess (a row of `scores`, one column per word left), the
    weight expected to be left after it: words whose scores sit closer than
    `width` can't be told apart, so they're grouped, and a group of weight w
    is left with chance w / total."""
    n, m = scores.shape
    order = np.argsort(scores, axis=1)
    ranked = np.take_along_axis(scores, order, axis=1)
    w = weights[order]
    split = np.diff(ranked, axis=1) >= width
    group = np.concatenate([np.zeros((n, 1), dtype=np.int64), np.cumsum(split, axis=1)], axis=1)
    flat = (group + np.arange(n)[:, None] * m).ravel()
    sums = np.bincount(flat, weights=w.ravel(), minlength=n * m).reshape(n, m)
    return (sums ** 2).sum(axis=1) / weights.sum()


def next_guess(data, survivors, exclude=()):
    """The guess that best tells the words still left apart, as a word id, or
    None with fewer than two left; the commoner word wins a tie.

    Never a word still left, nor a form of one of the likeliest
    (FORM_CHECK): the page opens on Hints, and a next guess that could be the
    secret would give it away. Any other word splits a few dozen words just
    as well.

    exclude -- word ids never to suggest (the player's guesses, and words
               Semantle doesn't know)
    """
    if len(survivors) < 2:
        return None
    left = np.asarray(survivors[:SPLIT_MAX], dtype=np.int64)
    shut = set(int(i) for i in exclude) | set(int(i) for i in survivors)
    likely = [data.word(i) for i in survivors[:FORM_CHECK]]
    pool = [int(i) for i in data.by_zipf[:GUESS_POOL + len(shut)] if int(i) not in shut][:GUESS_POOL]
    if not pool:
        return None
    weights = data.prior[left].astype(np.float64)
    scores = (_unit(data, pool) @ _unit(data, left).T) * 100.0
    left_after = _expected_left(scores, weights, 2 * tolerance(data, 2))
    order = np.lexsort((-data.zipf[pool], np.round(left_after, 6)))
    # Best first; the first that isn't a form of a likely word.
    for k in order:
        word = data.word(pool[int(k)])
        if not any(_shares_form(w, word) for w in likely):
            return pool[int(k)]
    return None


def opener(day_number):
    """An opening guess for a player with none, the same all day."""
    return OPENERS[day_number % len(OPENERS)]


# --- hints ------------------------------------------------------------------------

def _shares_form(answer, word):
    """Too close to the answer to show as a hint: a form of it (TRAVELS,
    TRAVELED), a word built on it (PLANTATION, TRANSPLANT), or one it is built
    on."""
    if len(answer) >= 4 and (answer in word or word in answer and len(word) >= 4):
        return True
    shared = len(os.path.commonprefix([answer, word]))
    return shared >= min(len(answer), len(word), max(4, min(len(answer), len(word)) - 2))


def hints(data, answer, played=(), best=None, removed=()):
    """Hints toward the answer (a word id).

    played -- the player's guesses (word ids): never a hint
    best   -- the player's best score so far, or None

    Returns {'steps': [{'word', 'score'}], 'nearest': score of the closest
    hint word}: up to three stepping-stone words, each closer than the one
    before and than `best`, with the exact score Semantle gives each.
    """
    word = data.word(answer)
    scores = _scores(data, _unit(data, [answer]))[0]
    ok = (data.flags & SUGGEST).astype(bool) & (data.zipf >= HINT_ZIPF)
    ok[answer] = False
    for i in played:
        if 0 <= i < data.size:
            ok[i] = False
    for w in removed:
        i = data.index(w)
        if i >= 0:
            ok[i] = False
    # Only the top few hundred can be hints: check their forms, not every word.
    top = np.flatnonzero(ok)
    top = top[np.argsort(-scores[top])[:400]]
    top = np.array([i for i in top if not _shares_form(word, data.word(i))], dtype=np.int64)
    if not len(top):
        return {'steps': [], 'nearest': None}
    nearest = float(scores[top[0]])
    floor = max(best if best is not None else COLD_FLOOR, COLD_FLOOR)
    steps, taken = [], set()
    above = best if best is not None else -100.0
    for share in HINT_STEPS:
        target = floor + (nearest - floor) * share
        pick = [i for i in top if scores[i] > above and int(i) not in taken]
        if not pick:
            break
        i = min(pick, key=lambda j: abs(scores[j] - target))
        taken.add(int(i))
        above = float(scores[i])
        steps.append({'word': data.word(i), 'score': round(float(scores[i]), 2)})
    return {'steps': steps, 'nearest': round(nearest, 2)}


def expected(data, answer, ids):
    """The score Semantle gives each listed word id (None for -1)."""
    known = [i for i in ids if i >= 0]
    if not known:
        return [None] * len(ids)
    a = _unit(data, [answer])[0]
    got = dict(zip(known, (_unit(data, known) @ a) * 100.0))
    return [round(float(got[i]), 2) if i >= 0 else None for i in ids]


# --- pasted guesses ---------------------------------------------------------------

# The line Semantle shows above the guesses, and other numbers that aren't a
# guess's score.
_HEADER = re.compile(r'nearest\s+word\s+has\s+a\s+similarity\s+of.*?thousandth\s+nearest\s+word\s+has\s+a\s+'
                     r'similarity\s+of\s*-?\d+(?:\.\d+)?', re.I | re.S)
_NOT_SCORES = re.compile(r'#\s*\d+|\d+\s*/\s*1000|\((?:cold|tepid|far)\)|similarity\s+of\s*-?\d+(?:\.\d+)?', re.I)
# A score may be typed without its 0 (.42) or its decimals (42.), but not
# straight after a letter or another number. A whole number with no point is
# a guess number or a rank, and one with a point past 100 (no score is) is a
# number ending a sentence.
_TOKEN = re.compile(r'[A-Za-z]+|-?\d+\.\d+|(?<![\w.])-?\.\d+|(?<![\w.])-?(?:100|\d{1,2})\.(?![\w.])')
MAX_PASTED = 200


def parse_guesses(text):
    """[(word, score text)] from text pasted from Semantle's guess list: a
    row per line or a cell per line. A word pairs with the decimal number
    after it; whole numbers are guess numbers and ranks, and are skipped. A
    word with no score after it (a heading) gives way to the next. Text that
    starts with a score and ends with a word has its scores first (typed by
    hand), and pairs the other way. Each word once, the first kept."""
    if not isinstance(text, str):
        return []
    text = _NOT_SCORES.sub(' ', _HEADER.sub(' ', text[:50000]))
    tokens = _TOKEN.findall(text)
    if not tokens:
        return []
    # Semantle's own order (word, then score) starts with a word, or, when
    # the copy cut off the first row's word, still ends with a score.
    word_first = tokens[0][0].isalpha() or not tokens[-1][0].isalpha()
    out, seen = [], set()
    held = None
    for tok in tokens:
        is_word = tok[0].isalpha()
        if is_word == word_first:
            held = tok.lower() if is_word else tok
            continue
        if held is None:
            continue
        word, number = (held, tok) if word_first else (tok.lower(), held)
        held = None
        if word not in seen and len(word) <= MAX_WORD:
            seen.add(word)
            out.append((word, number))
            if len(out) >= MAX_PASTED:
                break
    return out
