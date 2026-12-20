"""Contexto solver engine. Pure functions over static data, no Flask or DB.

Contexto ranks about 40,000 words by how close their meaning is to the
secret word, and shows a guess's position in that list: 1 is the secret.
It doesn't say which word model it ranks with. GloVe vectors trained on
Common Crawl web text (glove.42B.300d) rank words most like it of the public
models we tried (2026-12-20), though not exactly, so a position can't be
matched exactly the way Semantle's scores can.

What fits instead is the shape of the positions. For each candidate secret
word, the build stores where its neighbours sit in our own ranked list: the
cosine at position 1, 2, 3, 5 ... 40,000 (RANKS). A guess's cosine to the
candidate then reads off as an estimated position, and the candidate whose
estimates sit closest to the positions Contexto gave, on a log scale, fits
best (fit). Far guesses count as much as close ones: a guess at 5,000 says
as much about where the secret is as one at 50.

On four real games James played (2026-12-20), a few far guesses plus two or
three closer ones put the secret first among 13,570 candidates; the plain
rule "words nearest my best guess" put it 20th to 300th.

The first word to try is the best fit once any guess is close. While every
guess is still far, it is the guess that best tells the likely words apart
instead (split_guess): far positions say little each, so the best fit is a
long shot then, and a guess that splits the field gains more. With
positions as noisy as Contexto's are against ours, that took about one
guess off a game (scripts/backtest_contexto.py: mean 8.7 to 7.8).

The data (datasets/contexto_vectors.npy and datasets/contexto_words.npz,
built by scripts/build_contexto_data.py) are those GloVe vectors for our own
list of the 50,000 commonest words in them, never Contexto's list: unit
length, stored as 8-bit integers with a scale per word, and memory-mapped,
so the operating system reads them from the file as a solve needs them.
"""

import os
import re

import numpy as np

from functions.chainle import _us_spelling

DIMS = 300
# Rows per matmul block: one block's float32 copy is ~5 MB.
CHUNK = 4096
MAX_WORD = 20
# The highest position a player can type. Contexto's list is about 40,000
# long; anything up to this is taken, a typo past it is refused.
MAX_POSITION = 99999

# flags bits
CANDIDATE = 1   # may be the secret: a base form (not an inflection), common enough
NOUN = 2        # WordNet has it as a noun
SUGGEST = 4     # fine to suggest as a word to try or a hint: common, not offensive

# How far an estimate can sit from a real position, on the log scale,
# before it counts less: past this, errors count linearly (a Huber loss), so
# one row from a mistype or the model's odd disagreement can't sink the
# right word.
HUBER = 1.0
# Contexto's secret words are mostly nouns. A noun wins over another word
# with this much more loss (about one row off by a factor of 4): on James's
# four games this put the secret as high as a nouns-only list did, while a
# verb or adjective secret can still come first.
NOUN_BONUS = 1.0
# The rows one fit reads: the closest this many (closer rows say most).
MAX_ROWS = 60
# Words to try shown at once.
TRY_COUNT = 8
# While the best position is past this (Contexto's own "far" colour), the
# words to try are spread out: one too close in meaning to a word already
# listed is skipped, so a cold start covers more ground.
SPREAD_UNTIL = 1500
SPREAD_COS = 0.55
# The candidates words_to_try looks through.
TRY_POOL = 200
# While the best position is past this, the first word to try is the one
# that best tells the likely words apart (split_guess), not the best fit.
# Tried at 100, 300, 1000 and 3000 on noisy self-play and James's games
# (2026-12-20): 1000 did best on both.
SPLIT_UNTIL = 1000
# The likeliest words split_guess weighs, as secrets and as guesses.
SPLIT_POOL = 200
# How far apart (log scale) two predicted positions must be to tell two
# words apart: Contexto's positions for far words sit about 0.3-0.4 from
# ours. Neither 0.35 nor 0.8 did better.
SPLIT_SIGMA = 0.5
# How fast a word's weight falls with its loss: exp(-loss / SPLIT_TEMP).
# 0.25 and 1.0 did no better.
SPLIT_TEMP = 0.5
# Guesses scored at once: one block holds SPLIT_POOL^2 x this float32s.
SPLIT_CHUNK = 8
# Hint words: the closest words to the secret that aren't a form of it, at
# these positions in our own list (the last the closest), skipping any no
# closer than the player's best.
HINT_PICKS = (20, 8, 1)
# Opening guesses for a player with none: broad, common nouns from different
# corners of meaning. Far guesses still narrow the secret down (see above).
OPENERS = ('animal', 'music', 'money', 'food', 'machine', 'water', 'family', 'science', 'house', 'game')


class Data:
    """The word data. Word ids run candidates first (0 .. n_cand-1, the rows
    of `q`), so a fit reads one contiguous block of the vectors.

    words     each id's word (bytes)
    alpha     the words sorted, and alpha_ids their ids, for lookups
    vec       (size, DIMS) int8, memory-mapped when read from disk
    scale     what each row is multiplied by to be unit length
    flags     CANDIDATE | NOUN | SUGGEST
    zipf      wordfreq Zipf frequency (float16)
    ranks     the positions q holds cosines for
    q         (n_cand, len(ranks)) float16: each candidate's cosine with the
              word at each of those positions in our ranked list, scaled to
              Contexto's length
    """

    def __init__(self, words, alpha, alpha_ids, vec, scale, flags, zipf, ranks, q):
        self.words = words
        self.alpha = alpha
        self.alpha_ids = alpha_ids
        self.vec = vec
        self.scale = scale.astype(np.float32)
        self.flags = flags
        self.zipf = zipf.astype(np.float32)
        self.ranks = ranks.astype(np.float64)
        self.q = q.astype(np.float32)
        self.size = len(words)
        self.n_cand = len(q)
        self.log_ranks = np.log(self.ranks)

    @classmethod
    def from_files(cls, words_path, vec_path):
        with np.load(words_path, allow_pickle=False) as z:
            arrays = {k: z[k] for k in ('words', 'alpha', 'alpha_ids', 'scale', 'flags', 'zipf', 'ranks', 'q')}
        vec = np.load(vec_path, mmap_mode='r', allow_pickle=False)
        if vec.dtype != np.int8 or vec.shape != (len(arrays['words']), DIMS):
            raise ValueError(f'vectors are {vec.dtype} {vec.shape}, words {len(arrays["words"])}')
        return cls(vec=vec, **arrays)

    def index(self, word):
        """The word's id, or -1 if the list doesn't have it."""
        if not isinstance(word, str) or not _WORD.fullmatch(word):
            return -1
        key = word.encode('ascii')
        k = int(np.searchsorted(self.alpha, key))
        return int(self.alpha_ids[k]) if k < self.size and self.alpha[k] == key else -1

    def word(self, i):
        return self.words[i].decode('ascii')

    def suggestable(self, i):
        return bool(self.flags[i] & SUGGEST)


_WORD = re.compile(r'[a-z]{1,%d}' % MAX_WORD)


def pack(vectors, universe, candidates=(), nouns=(), suggest=(), zipf=None, ranks=None, size=None):
    """The arrays Data takes, for the build script and tests.

    vectors    {word: vector}, any length
    universe   our ranked list: the words, commonest first, whose order the
               neighbour table reads positions from (a stand-in for
               Contexto's list)
    candidates the words that may be the secret
    size       the length of Contexto's list the positions are scaled to
               (default: the universe's own length)
    """
    zipf = zipf or {}
    cand = sorted(w for w in set(candidates) if w in vectors)
    rest = sorted(w for w in vectors if w not in set(cand))
    words = cand + rest
    unit = np.array([np.asarray(vectors[w], dtype=np.float64) for w in words]).reshape(len(words), -1)
    unit /= np.linalg.norm(unit, axis=1, keepdims=True)
    # Each row spread over the int8 range, then the factor that makes the
    # stored row unit length again.
    vec = np.round(unit * (127.0 / np.abs(unit).max(axis=1, keepdims=True))).astype(np.int8)
    scale = (1.0 / np.linalg.norm(vec.astype(np.float64), axis=1)).astype(np.float32)
    stored = vec.astype(np.float32) * scale[:, None]
    ids = {w: i for i, w in enumerate(words)}
    uni = np.array([ids[w] for w in universe if w in ids], dtype=np.int64)
    size = size or len(uni)
    ranks = np.asarray(ranks if ranks is not None else RANKS, dtype=np.float64)
    ranks = ranks[ranks <= size]
    # Each position, as an index in our own list scaled to Contexto's length.
    at = np.clip(np.round(ranks * len(uni) / size).astype(np.int64), 1, len(uni)) - 1
    q = np.empty((len(cand), len(ranks)), dtype=np.float32)
    U = stored[uni]
    for s in range(0, len(cand), 2048):
        e = min(s + 2048, len(cand))
        sims = stored[s:e] @ U.T
        q[s:e] = -np.partition(-sims, at, axis=1)[:, at]
    nouns, suggest = set(nouns), set(suggest)
    flags = np.zeros(len(words), dtype=np.uint8)
    for w, i in ids.items():
        flags[i] = ((CANDIDATE if i < len(cand) else 0) | (NOUN if w in nouns else 0)
                    | (SUGGEST if w in suggest else 0))
    alpha_order = np.argsort(np.array(words, dtype=object), kind='stable')
    return {
        'words': np.array([w.encode('ascii') for w in words]),
        'alpha': np.array([words[i].encode('ascii') for i in alpha_order]),
        'alpha_ids': alpha_order.astype(np.int32),
        'vec': vec,
        'scale': scale,
        'flags': flags,
        'zipf': np.array([zipf.get(w, 0.0) for w in words], dtype=np.float16),
        'ranks': ranks,
        'q': q.astype(np.float16),
    }


# The positions the neighbour table holds, in Contexto's list.
RANKS = (1, 2, 3, 5, 8, 12, 20, 30, 50, 80, 120, 200, 300, 500, 800, 1200, 2000, 3000,
         5000, 8000, 12000, 20000, 30000, 40000)


# --- similarity -------------------------------------------------------------------

def _unit(data, ids):
    """The listed words' unit vectors, as float32 rows: (len(ids), DIMS)."""
    ids = np.asarray(ids, dtype=np.int64)
    return np.asarray(data.vec[ids], dtype=np.float32) * data.scale[ids, None]


def _cosines(data, rows, first, last):
    """Cosines of words first..last-1 with each unit row: (last-first, len(rows))."""
    out = np.empty((last - first, rows.shape[0]), dtype=np.float32)
    for s in range(first, last, CHUNK):
        e = min(s + CHUNK, last)
        out[s - first:e - first] = (np.asarray(data.vec[s:e], dtype=np.float32) @ rows.T) * data.scale[s:e, None]
    return out


def estimated_log_positions(q, log_ranks, cos):
    """Each candidate's estimated position (natural log) for each guess, from
    its neighbour table: q is (n, R) descending, cos is (n, k)."""
    n, k = cos.shape
    r = len(log_ranks)
    above = (q[:, None, :] > cos[:, :, None]).sum(axis=2)          # (n, k): table values closer than the guess
    lo = np.clip(above - 1, 0, r - 1)
    hi = np.clip(above, 0, r - 1)
    qlo = np.take_along_axis(q, lo, axis=1)
    qhi = np.take_along_axis(q, hi, axis=1)
    gap = qlo - qhi
    t = np.where(gap > 0, (qlo - cos) / np.where(gap > 0, gap, 1.0), 0.0).clip(0.0, 1.0)
    est = log_ranks[lo] + t * (log_ranks[hi] - log_ranks[lo])
    est = np.where(above == 0, 0.0, est)               # closer than its nearest neighbour: position 1
    return np.where(above == r, log_ranks[-1], est)    # farther than the table goes: the end


# --- fitting the positions --------------------------------------------------------

def lookup(data, word):
    """The id a typed word is read as: the word, or its American spelling if
    only that is in the list. -1 if neither is."""
    i = data.index(word)
    if i < 0:
        us = _us_spelling(word)
        if us != word:
            i = data.index(us)
    return i


def parse_position(text):
    """A position as typed (digits, commas allowed: 1,234), or None."""
    text = text.strip().replace(',', '') if isinstance(text, str) else ''
    if not re.fullmatch(r'\d{1,6}', text):
        return None
    value = int(text)
    return value if 1 <= value <= MAX_POSITION else None


def fit(data, rows, removed=()):
    """How well each candidate fits the positions.

    rows    -- [(word id, position)], known words with positions over 1
    removed -- words Contexto turns down (crowd corrections): never the answer

    Returns the candidate ids, best fit first (at most TRY_POOL), as an int
    array. Guessed words are never among them: their position wasn't 1.
    """
    loss = losses(data, rows, removed)
    return np.empty(0, dtype=np.int64) if loss is None else _ranked(loss)


def _ranked(loss):
    """The candidate ids with a finite loss, lowest first, at most TRY_POOL."""
    keep = min(TRY_POOL, int(np.isfinite(loss).sum()))
    if not keep:
        return np.empty(0, dtype=np.int64)
    top = np.argpartition(loss, keep - 1)[:keep]
    return top[np.lexsort((top, loss[top]))].astype(np.int64)


def losses(data, rows, removed=()):
    """Each candidate's loss for these rows (see fit), lower fitting better:
    inf for a word guessed or removed. None when no row can be fitted."""
    rows = sorted(((int(i), int(p)) for i, p in rows if i >= 0 and p > 1), key=lambda r: r[1])[:MAX_ROWS]
    if not rows or not data.n_cand:
        return None
    guesses = _unit(data, [i for i, _p in rows])
    target = np.log(np.array([p for _i, p in rows], dtype=np.float64))
    loss = np.empty(data.n_cand, dtype=np.float64)
    for s in range(0, data.n_cand, CHUNK):
        e = min(s + CHUNK, data.n_cand)
        cos = _cosines(data, guesses, s, e)
        err = np.abs(estimated_log_positions(data.q[s:e], data.log_ranks, cos) - target[None, :])
        loss[s:e] = np.where(err <= HUBER, 0.5 * err * err, HUBER * (err - 0.5 * HUBER)).sum(axis=1)
    loss -= NOUN_BONUS * ((data.flags[:data.n_cand] & NOUN) > 0)
    for i, _p in rows:
        if i < data.n_cand:
            loss[i] = np.inf
    for w in removed:
        i = data.index(w)
        if 0 <= i < data.n_cand:
            loss[i] = np.inf
    return loss


def split_guess(data, loss):
    """The guess that best tells the likely words apart, as an id, or None.

    While every guess is far (past SPLIT_UNTIL), even the best-fitting word
    is a long shot, and a guess that sorts the likely words into different
    positions gains more. The SPLIT_POOL likeliest words (weights from their
    losses) are both the possible secrets and the guesses: for each guess,
    each secret's neighbour table says where the guess would land, and the
    guess whose predicted positions overlap least, weighted, wins. Guessing
    the secret itself ends the game, so a word that stands out wins on its
    own. Measured on noisy self-play and James's games (2026-12-20): about
    one guess fewer while far, the same once close.
    """
    pool = _ranked(loss)[:SPLIT_POOL]
    if len(pool) < 2:
        return int(pool[0]) if len(pool) else None
    w = np.exp(-(loss[pool] - loss[pool[0]]) / SPLIT_TEMP)
    w /= w.sum()
    vecs = _unit(data, pool)
    mu = estimated_log_positions(data.q[pool], data.log_ranks, vecs @ vecs.T).astype(np.float32)
    n = len(pool)
    scores = np.empty(n)
    for a in range(0, n, SPLIT_CHUNK):
        b = min(a + SPLIT_CHUNK, n)
        m = mu[:, a:b]                                      # where guesses a..b land, per secret
        diff = m[:, None, :] - m[None, :, :]
        overlap = np.exp(diff * diff * np.float32(-1.0 / (4 * SPLIT_SIGMA * SPLIT_SIGMA)))
        weights = np.repeat(w[:, None], b - a, axis=1).astype(np.float32)
        weights[np.arange(a, b), np.arange(b - a)] = 0.0    # guessing the secret ends the game
        scores[a:b] = np.einsum('ic,ijc,jc->c', weights, overlap, weights)
    return int(pool[int(np.argmin(scores))])


def suggest(data, rows, played=(), removed=()):
    """Words to try next for these rows, as ids (see words_to_try), and
    whether the first is a split guess (split_guess) rather than the best
    fit. ([], False) when no row can be fitted."""
    loss = losses(data, rows, removed)
    if loss is None:
        return [], False
    best = min(int(p) for i, p in rows if i >= 0 and p > 1)
    first = split_guess(data, loss) if best > SPLIT_UNTIL else None
    picked = words_to_try(data, _ranked(loss), played, removed, best, first)
    return picked, first is not None and bool(picked) and picked[0] == first


def words_to_try(data, order, played=(), removed=(), best=None, first=None):
    """Up to TRY_COUNT words to try next, best fit first (or `first`, a split
    guess, then the rest), as ids: never a word already played or removed.
    While the best position is past SPREAD_UNTIL, a word too close to one
    already listed is skipped."""
    shut = {int(i) for i in played}
    shut.update(i for i in (data.index(w) for w in removed) if i >= 0)
    pool = [int(i) for i in order if int(i) not in shut]
    if first is not None and int(first) not in shut:
        pool = [int(first)] + [i for i in pool if i != int(first)]
    spread = best is None or best > SPREAD_UNTIL
    picked, at = [], []
    vecs = _unit(data, pool) if spread and pool else None
    for k, i in enumerate(pool):
        if len(picked) >= TRY_COUNT:
            break
        if spread and at and float((vecs[at] @ vecs[k]).max()) > SPREAD_COS:
            continue
        picked.append(i)
        at.append(k)
    # Spread too thin to fill the list: the rest in fit order.
    for i in pool:
        if len(picked) >= TRY_COUNT:
            break
        if i not in picked:
            picked.append(i)
    return picked


def opener(game_number):
    """An opening guess for a player with none, the same all day."""
    return OPENERS[game_number % len(OPENERS)]


# --- hints ------------------------------------------------------------------------

def _shares_form(answer, word):
    """Too close to the answer to show as a hint: a form of it (PAINT,
    PAINTS for PAINTING), a word built on it, or one it is built on."""
    if len(answer) >= 4 and (answer in word or word in answer and len(word) >= 4):
        return True
    shared = len(os.path.commonprefix([answer, word]))
    return shared >= min(len(answer), len(word), max(4, min(len(answer), len(word)) - 2))


def hints(data, answer, played=(), best=None, removed=()):
    """Hints toward the answer (a word id).

    played -- the player's guesses (word ids): never a hint
    best   -- the player's best position so far (over 1), or None

    Returns {'steps': [{'word'}]}: up to three words close to the answer in
    our list, each closer than the one before (HINT_PICKS), none that our
    list puts no closer than `best`. No positions: ours aren't Contexto's.
    Hint words come from the candidates (common base forms), so a hint
    reads the same block of vectors a fit does.

    A hint's place in our list counts the words the player played and the
    forms of the answer, which hold places in Contexto's list too, so a
    player whose best is 2 gets no word hint at 3. Removed words don't
    count: Contexto refuses them.
    """
    word = data.word(answer)
    n = data.n_cand
    ok = (data.flags[:n] & SUGGEST).astype(bool)
    if answer < n:
        ok[answer] = False
    for w in removed:
        i = data.index(w)
        if 0 <= i < n:
            ok[i] = False
    shut = {int(i) for i in played}
    cos = _cosines(data, _unit(data, [answer]), 0, n)[:, 0]
    ids = np.flatnonzero(ok)
    near = []       # (word id, its place in our list), closest first
    for place, i in enumerate(ids[np.argsort(-cos[ids], kind='stable')], 1):
        if len(near) >= max(HINT_PICKS):
            break
        i = int(i)
        if i not in shut and not _shares_form(word, data.word(i)):
            near.append((i, place))
    steps = []
    for k in HINT_PICKS:
        if k > len(near):
            continue
        i, place = near[k - 1]
        if best is not None and place >= best:
            continue
        steps.append({'word': data.word(i)})
    return {'steps': steps}


# --- pasted guesses ---------------------------------------------------------------

# Contexto's header ("Game: #1554  Guesses: 12  Hints: 1"): numbers that
# aren't a guess's position. Only with the colon, so a guess of GAME isn't
# dropped.
_HEADER = re.compile(r'\b(?:game|guesses|hints?|tips?|attempts?)\s*:\s*#?\s*[\d,]*', re.I)
_TOKEN = re.compile(r'[A-Za-z]+|\d{1,3}(?:,\d{3})+|\d+')
MAX_PASTED = 200


def parse_guesses(text):
    """[(word, position)] from text pasted from Contexto's guess list: a row
    per line (word, then its position) or a cell per line. A word with no
    position after it (a heading) gives way to the next. Text that starts
    with a number and ends with a word has its positions first (typed by
    hand), and pairs the other way. Each word once, the first kept."""
    if not isinstance(text, str):
        return []
    text = _HEADER.sub(' ', re.sub(r'#\s*\d+', ' ', text[:50000]))
    tokens = _TOKEN.findall(text)
    if not tokens:
        return []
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
        pos = parse_position(number)
        if pos is not None and word not in seen and len(word) <= MAX_WORD:
            seen.add(word)
            out.append((word, pos))
            if len(out) >= MAX_PASTED:
                break
    return out
