"""NYT Strands solver: trace every word in the 6x8 grid, then find the theme
words that tile it.

A Strands board is 48 letters, 6 across and 8 down. Theme words are traced
through touching tiles (diagonals too), no tile twice in a word; together
they use every tile exactly once. One of them, the spangram, touches two
opposite sides and names the theme, and may be several words run together.

How the solver works (no AI service, nothing fetched):

1. trace(): every word or phrase the lexicon has along some path of 4+
   tiles. A board holds about 1,000 words on 1,500 paths. The lexicon is the
   site's ENABLE list plus strands_lexicon.npz (phrases for spangrams, names
   ENABLE lacks; scripts/build_strands_lexicon.py).
2. Spangram candidates are the paths touching rows 0 and 7 or columns 0 and
   5. Each gets a prior: its closeness to the theme clue and to the strongest
   words on the rest of the board (Numberbatch vectors).
3. For the best few, an exact cover of the remaining tiles: branch on the
   free tile with the fewest fitting words, try words closest to the
   spangram first, drop any region too small for a word, and bound by the
   best covers kept. One region the lists can't fill may stand as a word we
   don't know ("leftover"). A theme-word count, when the player gives it,
   fixes how many words.
4. Covers are scored by how well their words fit the spangram, the clue and
   each other, weighting each word by its tiles (so BLUEBELL beats BLUE +
   BELL). Each word's label comes from its share of the best covers.

Clues are puns, so the clue alone ranks words poorly; theme words agree
with each other and with the spangram far more than stray words do, which is
what the cover score leans on.

Tiles are numbered row * 6 + column from the top left. A mask is an int
with bit i set for tile i.
"""

import bisect
import heapq
import math
import re
import time
from collections import Counter, namedtuple

import numpy as np

from functions import mapped

WIDTH, HEIGHT = 6, 8
SIZE = WIDTH * HEIGHT
FULL = (1 << SIZE) - 1
MIN_WORD = 4
MAX_SINGLE = 15
MAX_KEY = 16

TOP = (1 << WIDTH) - 1
BOTTOM = TOP << (WIDTH * (HEIGHT - 1))
LEFT = sum(1 << (r * WIDTH) for r in range(HEIGHT))
RIGHT = LEFT << (WIDTH - 1)
_NOT_LEFT = FULL & ~LEFT
_NOT_RIGHT = FULL & ~RIGHT

NEAR = tuple(
    tuple((r + dr) * WIDTH + c + dc
          for dr in (-1, 0, 1) for dc in (-1, 0, 1)
          if (dr or dc) and 0 <= r + dr < HEIGHT and 0 <= c + dc < WIDTH)
    for r in range(HEIGHT) for c in range(WIDTH))

# Kinds of a traced key (the lexicon file uses 1 to 3).
WORD, NAME, PHRASE, NAME_PHRASE = 0, 1, 2, 3

# The search.
SPANGRAMS_SEARCHED = 8
DEADLINE_SECONDS = 1.5
NODE_BUDGET = 8000           # per spangram and width
TOP_COVERS = 24
LEFT_MAX = 14                # tiles in a leftover region
NEIGH_K = 4                  # words averaged for a spangram's neighbourhood
TYPICAL_COUNT = (6, 8)       # theme words (spangram included) most boards have
TEMPERATURE = 0.03           # softmax over cover scores, for labels
MARGIN = 0.1                 # covers further below the best barely move a label
FITS_MAX = 10                # words tried on the branching tile, best first
WIDTHS = (40, 100, 250, None)  # placements tried per spangram, widened if none fit
SURE, LIKELY = 0.9, 0.6

# Hints: common words the game should take, for its hint meter.
HINT_MIN_ZIPF = 4.0
HINT_WORDS = 9

DEFAULT_WEIGHTS = {
    'sp_clue': 1.0,    # spangram: cosine to the clue
    'sp_neigh': 1.0,   # spangram: mean cosine to its closest words on the board
    'w_sp': 1.0,       # word: cosine to the spangram
    'w_clue': 0.5,     # word: cosine to the clue
    'w_pop': 0.03,     # word: Zipf popularity
    'pair': 0.5,       # cover: mean cosine between its theme words
    'left': 0.04,      # a leftover tile's score (an unknown word)
    'novec': -0.05,    # a word with no vector
    'name': -0.03,     # a name ENABLE lacks
    'phrase': -0.06,   # a phrase as a theme word (spangrams are often phrases)
    'count': 0.05,     # per word outside TYPICAL_COUNT, when no count is given
}

STOPWORDS = frozenset(
    'a an and are as at be but by for from had has have he her his i in is it its me my of on or our '
    'she so that the their them these they this those to was we were what when which who with you your'.split())

_GRID_JUNK = re.compile(r'[\s/,|.\-]+')
_LETTERS = re.compile(r'[A-Z]{%d}' % SIZE)


class BoardError(ValueError):
    """A grid, path or answer that can't be used; the message says why."""


class SearchLimit(BoardError):
    """A search that ran out of steps before it could say."""


Placement = namedtuple('Placement', 'key mask path kind extra')


##### the grid #####

def parse_grid(text):
    """The 48 letters, upper case, rows top first. Spaces, newlines, '/',
    ',' and '|' between letters are ignored."""
    if not isinstance(text, str):
        raise BoardError('the board needs 48 letters')
    letters = _GRID_JUNK.sub('', text).upper()
    if not _LETTERS.fullmatch(letters):
        n = sum(ch.isalpha() for ch in letters)
        if len(letters) != n:
            raise BoardError('the board takes letters A to Z only')
        raise BoardError(f'the board needs {SIZE} letters (6 across, 8 down); this has {n}')
    return letters


def rows(letters):
    return [letters[r * WIDTH:(r + 1) * WIDTH] for r in range(HEIGHT)]


def mask_of(path):
    m = 0
    for i in path:
        m |= 1 << i
    return m


def tiles_of(mask):
    return [i for i in range(SIZE) if (mask >> i) & 1]


def span(mask):
    """'tb' if the tiles touch the top and bottom rows, 'lr' if the left and
    right columns, else None."""
    if mask & TOP and mask & BOTTOM:
        return 'tb'
    if mask & LEFT and mask & RIGHT:
        return 'lr'
    return None


def check_path(path, min_len=MIN_WORD):
    """The path as a tuple of tile numbers, or BoardError: tiles on the
    board, each touching the last, none twice."""
    if not isinstance(path, (list, tuple)) or not min_len <= len(path) <= SIZE:
        raise BoardError(f'a word takes {min_len} or more tiles')
    out = []
    for i in path:
        if not isinstance(i, int) or isinstance(i, bool) or not 0 <= i < SIZE:
            raise BoardError('a path names tiles 0 to 47')
        if out and i not in NEAR[out[-1]]:
            raise BoardError('each tile in a word must touch the one before')
        if i in out:
            raise BoardError('a word uses each tile once')
        out.append(i)
    return tuple(out)


def parse_path(text, min_len=MIN_WORD):
    """'3-4-10-17' -> (3, 4, 10, 17), checked."""
    if not isinstance(text, str) or not re.fullmatch(r'\d{1,2}(-\d{1,2}){0,47}', text):
        raise BoardError('a path is tile numbers joined by -')
    return check_path([int(x) for x in text.split('-')], min_len)


def path_key(path):
    return '-'.join(map(str, path))


def word_on(letters, path):
    return ''.join(letters[i] for i in path)


def _grow(m):
    h = m | ((m << 1) & _NOT_LEFT) | ((m >> 1) & _NOT_RIGHT)
    return (h | (h << WIDTH) | (h >> WIDTH)) & FULL


def regions(free):
    """The free tiles split into touching groups (masks)."""
    out = []
    while free:
        r = free & -free
        while True:
            g = _grow(r) & free
            if g == r:
                break
            r = g
        out.append(r)
        free &= ~r
    return out


def one_path(region, steps=200000):
    """A path through every tile of the region, or None (also when the
    search runs out of steps)."""
    cells = tiles_of(region)
    n = len(cells)
    budget = [steps]
    path = []

    def go(i, used):
        budget[0] -= 1
        if budget[0] < 0:
            return False
        path.append(i)
        if len(path) == n:
            return True
        for j in NEAR[i]:
            if (region >> j) & 1 and not (used >> j) & 1 and go(j, used | (1 << j)):
                return True
        path.pop()
        return False

    # Start from tiles with the fewest neighbours in the region: a path has
    # to begin or end at a dead end.
    order = sorted(cells, key=lambda c: sum(1 for j in NEAR[c] if (region >> j) & 1))
    for c in order:
        if go(c, 1 << c):
            return tuple(path)
        if budget[0] < 0:
            return None
    return None


##### the lexicon #####

class Lexicon:
    """ENABLE words (lower case, a sorted tuple sharing data.words'
    strings: a prefix check and a lookup are one binary search) plus the
    extra keys of strands_lexicon.npz (a sorted, memory-mapped S16 array)."""

    __slots__ = ('words', 'keys', 'kind', 'spaces', 'version')

    def __init__(self, words, keys=None, kind=None, spaces=None, version=''):
        self.words = words
        self.keys = keys if keys is not None else np.array([], dtype='S16')
        self.kind = kind if kind is not None else np.array([], dtype=np.uint8)
        self.spaces = spaces if spaces is not None else np.array([], dtype=np.uint16)
        self.version = version

    @classmethod
    def build(cls, words, extra=None):
        """From any iterable of words (those of 4-15 letters a-z are kept)
        and the arrays of strands_lexicon.npz (or None)."""
        kept = tuple(sorted({w for w in words
                             if isinstance(w, str) and MIN_WORD <= len(w) <= MAX_SINGLE
                             and w.isascii() and w.isalpha() and w.islower()}))
        if extra is None:
            return cls(kept)
        return cls(kept, extra['keys'], extra['kind'], extra['spaces'], str(extra['version']))

    @classmethod
    def from_file(cls, words, path):
        return cls.build(words, mapped.load_npz(path, ('keys', 'kind', 'spaces', 'version')))

    def look(self, s):
        """(prefix, word, extra): whether any key starts with s, whether s
        is an ENABLE word, and s's index among the extra keys (or -1)."""
        words = self.words
        k = bisect.bisect_left(words, s)
        pre = k < len(words) and words[k].startswith(s)
        word = pre and words[k] == s
        extra = -1
        keys = self.keys
        if len(keys):
            b = s.encode('ascii')
            j = int(np.searchsorted(keys, b))
            if j < len(keys):
                kj = keys[j]
                if kj.startswith(b):
                    pre = True
                    if kj == b:
                        extra = j
        return pre, word, extra

    def display(self, key, kind, extra):
        """The key as shown: upper case, with its word breaks."""
        if kind not in (PHRASE, NAME_PHRASE) or extra < 0:
            return key.upper()
        spaces = int(self.spaces[extra])
        out = []
        for i, ch in enumerate(key):
            if i and (spaces >> i) & 1:
                out.append(' ')
            out.append(ch)
        return ''.join(out).upper()

    def words_of(self, key, kind, extra):
        return self.display(key, kind, extra).lower().split(' ')


##### tracing #####

def trace(letters, lex):
    """Every key along some path of the grid: a list of Placements, one
    per distinct (key, tiles), with the first path found."""
    low = letters.lower()
    looked = {}
    found = {}
    path = []

    def walk(i, s, used):
        path.append(i)
        hit = looked[s]
        if len(s) >= MIN_WORD and (hit[1] or hit[2] >= 0):
            k = (s, used)
            if k not in found:
                if hit[1]:
                    kind, extra = WORD, -1
                else:
                    kind, extra = int(lex.kind[hit[2]]), hit[2]
                found[k] = Placement(s, used, tuple(path), kind, extra)
        if len(s) < MAX_KEY:
            for j in NEAR[i]:
                if not (used >> j) & 1:
                    t = s + low[j]
                    h = looked.get(t)
                    if h is None:
                        h = looked[t] = lex.look(t)
                    if h[0]:
                        walk(j, t, used | (1 << j))
        path.pop()

    for i in range(SIZE):
        s = low[i]
        if s not in looked:
            looked[s] = lex.look(s)
        if looked[s][0]:
            walk(i, s, 1 << i)
    return list(found.values())


# Steps paths_of may take on one word: a board of repeated letters has
# millions of partial paths for a long word.
PATH_STEPS = 200000


def paths_of(letters, word, limit=500, steps=PATH_STEPS):
    """Every path (up to limit) spelling `word` (letters only, any case).
    SearchLimit if tracing it takes more than `steps` steps."""
    w = word.upper()
    out = []
    if Counter(w) - Counter(letters):
        return out      # more of some letter than the board has
    budget = [steps]

    def go(i, k, used, path):
        if len(out) >= limit:
            return
        budget[0] -= 1
        if budget[0] < 0:
            raise SearchLimit(f'{w}: too many ways across this board to check')
        if k == len(w):
            out.append(tuple(path))
            return
        for j in NEAR[i]:
            if not (used >> j) & 1 and letters[j] == w[k]:
                path.append(j)
                go(j, k + 1, used | (1 << j), path)
                path.pop()

    if not w:
        return out
    for i in range(SIZE):
        if letters[i] == w[0]:
            go(i, 1, 1 << i, [i])
    return out


##### answers James types #####

def tiling(letters, answers):
    """James's answers placed on the grid: [(word, path, is_spangram)].

    answers -- words or phrases (spaces kept for display), the spangram
               marked with a trailing '*' or else found as the only one
               touching two opposite sides.
    They must fill every tile exactly once; BoardError names the problem."""
    items = []
    starred = 0
    for raw in answers:
        text = raw.strip().upper()
        star = text.endswith('*')
        text = re.sub(r'\s+', ' ', text.rstrip('*').strip())
        key = text.replace(' ', '')
        if not key:
            continue
        if not key.isalpha() or not key.isascii():
            raise BoardError(f'{text}: an answer takes letters A to Z and spaces only')
        if len(key) < MIN_WORD:
            raise BoardError(f'{text}: a theme word has {MIN_WORD} or more letters')
        starred += star
        try:
            paths = paths_of(letters, key)
        except SearchLimit:
            raise BoardError(f'{text}: too many ways across this board to check it in time') from None
        if not paths:
            raise BoardError(f"{text} isn't on the board")
        items.append([text, key, star, paths])
    if not items:
        raise BoardError('no answers')
    if starred > 1:
        raise BoardError('mark only one spangram with *')
    if sum(len(it[1]) for it in items) != SIZE:
        raise BoardError(f'the answers have {sum(len(it[1]) for it in items)} letters; the board has {SIZE}')
    order = sorted(range(len(items)), key=lambda k: len(items[k][3]))
    found = []
    why = []

    def spangram_problem(chosen):
        """None when this cover's spangram is as the answers say: the starred
        one touches two opposite sides, or, none starred, exactly one does."""
        if starred:
            k, p = next((k, p) for k, p in chosen if items[k][2])
            return None if span(mask_of(p)) else f'{items[k][0]} is marked * but touches no two opposite sides'
        spanning = sum(1 for _k, p in chosen if span(mask_of(p)))
        if spanning == 1:
            return None
        return 'mark the spangram with a * after it' if spanning else 'no answer touches two opposite sides'

    def go(n, used, chosen):
        if n == len(order):
            # A cover whose spangram is wrong doesn't end the search: the
            # same answers may fill the board another way.
            problem = spangram_problem(chosen)
            if problem is None:
                found.append(list(chosen))
                return True
            why.append(problem)
            return False
        k = order[n]
        for p in items[k][3]:
            m = mask_of(p)
            if not m & used:
                chosen.append((k, p))
                if go(n + 1, used | m, chosen):
                    return True
                chosen.pop()
        return False

    go(0, 0, [])
    if not found:
        raise BoardError(why[0] if why else "these answers don't fill the board exactly")
    placed = sorted(found[0], key=lambda kp: kp[0])
    if starred:
        sp = next(k for k, _ in placed if items[k][2])
    else:
        sp = next(k for k, p in placed if span(mask_of(p)))
    return [(items[k][0], p, k == sp) for k, p in placed]


##### marks #####

def apply_marks(letters, marks, fixed=()):
    """The player's marks that hold together, in order.

    marks -- [(path, kind)]: kind 'f' found (a theme word), 's' found
             spangram, 'x' not a theme word (the word, any path).
    fixed -- [(path, is_spangram)] already known (James's answer, the
             crowd's); a mark clashing with one is dropped.
    Returns (found [(path, is_spangram)], wrong {key}, dropped [index])."""
    used = 0
    has_sp = False
    keys_found = set()
    for path, is_sp in fixed:
        used |= mask_of(path)
        has_sp |= is_sp
        keys_found.add(word_on(letters, path).lower())
    found, wrong, dropped = [], set(), []
    for n, (path, kind) in enumerate(marks):
        key = word_on(letters, path).lower()
        m = mask_of(path)
        if kind == 'x':
            if key in keys_found:
                dropped.append(n)
            else:
                wrong.add(key)
            continue
        is_sp = kind == 's'
        if m & used or key in wrong or (is_sp and (has_sp or not span(m))):
            dropped.append(n)
            continue
        used |= m
        has_sp |= is_sp
        keys_found.add(key)
        found.append((path, is_sp))
    return found, wrong, dropped


##### scoring #####

def _cos(a, b):
    if a is None or b is None:
        return 0.0
    return float(a @ b)


def clue_words(theme):
    if not theme:
        return []
    seen = []
    for w in re.findall(r'[a-z]+', theme.lower()):
        if w not in STOPWORDS and w not in seen:
            seen.append(w)
    return seen


class _Board:
    """One solve's placements, vectors and scores."""

    def __init__(self, letters, lex, vectors, theme, popularity, weights):
        self.letters = letters
        self.lex = lex
        self.w = weights
        self.pop = popularity or {}
        self.vectors = vectors
        self.places = trace(letters, lex)
        self._vec = {}
        self.cands = {}
        words = clue_words(theme)
        self.clue = vectors.unit(words) if (vectors is not None and words) else None

    def vec(self, key, kind, extra):
        if key not in self._vec:
            v = None
            if self.vectors is not None:
                v = self.vectors.unit(self.lex.words_of(key, kind, extra))
            self._vec[key] = v
        return self._vec[key]

    def word_score(self, p, sp_vec):
        w = self.w
        v = self.vec(p.key, p.kind, p.extra)
        s = w['w_sp'] * _cos(v, sp_vec) + w['w_clue'] * _cos(v, self.clue)
        s += w['w_pop'] * self.pop.get(p.key, 0.0)
        if v is None:
            s += w['novec']
        if p.kind in (NAME, NAME_PHRASE):
            s += w['name']
        if p.kind in (PHRASE, NAME_PHRASE):
            s += w['phrase']
        return s


def _spangram_priors(board, cands):
    """{placement: prior} for spangram candidates: closeness to the clue and
    to the NEIGH_K closest words that fit beside it."""
    w = board.w
    words = [p for p in board.places if p.kind in (WORD, NAME)]
    keys = sorted({p.key for p in words})
    index = {k: n for n, k in enumerate(keys)}
    vecs = [board.vec(k, WORD, -1) for k in keys]
    have = np.array([v is not None for v in vecs], dtype=bool)
    dim = next((len(v) for v in vecs if v is not None), 0)
    mat = np.zeros((len(keys), dim), dtype=np.float32)
    for n, v in enumerate(vecs):
        if v is not None:
            mat[n] = v
    masks = np.array([p.mask for p in words], dtype=np.uint64)
    owner = np.array([index[p.key] for p in words], dtype=np.int64)
    out = {}
    for sp in cands:
        v = board.vec(sp.key, sp.kind, sp.extra)
        prior = w['sp_clue'] * _cos(v, board.clue)
        if sp.kind in (NAME, NAME_PHRASE):
            prior += w['name']
        if v is not None and dim and len(words):
            ok = np.zeros(len(keys), dtype=bool)
            np.logical_or.at(ok, owner[(masks & np.uint64(sp.mask)) == 0], True)
            ok &= have
            for k in board.lex.words_of(sp.key, sp.kind, sp.extra) + [sp.key]:
                if k in index:
                    ok[index[k]] = False
            if ok.any():
                sims = mat[ok] @ v
                top = np.sort(sims)[-NEIGH_K:]
                prior += w['sp_neigh'] * float(top.mean())
        else:
            prior += w['novec']
        out[sp] = prior
    return out


class _Stop(Exception):
    pass


def _cover(board, sp, sp_prior, fixed, wrong, count, deadline, keep, width=None):
    """Covers of the tiles left beside spangram `sp` (a Placement, or None
    for "the leftover is the spangram") and the fixed strands, from the
    `width` words that fit the spangram best (None: all). Pushes (score,
    tiebreak, strands, left_mask, sp) into `keep` (a min-heap of
    TOP_COVERS). Returns (nodes searched, whether every word was tried).

    Every word on a real board is a theme word, so only the words that fit
    this spangram best are tried; the rest of the board must be the one
    leftover. solve() widens the lists only while nothing fits.

    Each step takes the free tile with the fewest fitting words and either
    puts one of them on it or reserves it for the one leftover region (a
    word the lists don't have). Reserved tiles must end up as one region of
    4 to LEFT_MAX tiles with a path through all of them."""
    w = board.w
    fixed_mask = 0
    for p in fixed:
        fixed_mask |= p.mask
    taken = fixed_mask | (sp.mask if sp is not None else 0)
    free0 = FULL & ~taken
    sp_vec = board.vec(sp.key, sp.kind, sp.extra) if sp is not None else None
    if sp_vec is None and sp is None:
        # No spangram word: lean on the clue alone.
        sp_vec = board.clue
    memo_key = (sp.key, sp.mask) if sp is not None else None
    cands = board.cands.get(memo_key)
    if cands is None:
        cands = [(board.word_score(p, sp_vec), p) for p in board.places
                 if not p.mask & taken and p.key not in wrong]
        cands.sort(key=lambda c: -c[0])
        board.cands[memo_key] = cands
    top = cands if width is None else cands[:width]
    by_cell = [[] for _ in range(SIZE)]
    for c in top:
        for i in tiles_of(c[1].mask):
            by_cell[i].append(c)
    cell_max = [max([c[0] for c in by_cell[i]] + [w['left']]) for i in range(SIZE)]
    fixed_n = len(fixed) + 1   # the spangram counts, leftover or not
    fixed_sum = sum(len(p.path) * board.word_score(p, sp_vec) for p in fixed)
    # Tiles the score averages over (the spangram's own are in its prior).
    denom = max(1, free0.bit_count() + fixed_mask.bit_count())
    nodes = [0]
    dead = set()
    path_memo = {}
    best = [max([c[0] for c in keep] + [-math.inf])]

    def has_path(region):
        if region not in path_memo:
            path_memo[region] = one_path(region) is not None
        return path_memo[region]

    def leaf(chosen, csum, left):
        n = fixed_n + len(chosen) + (1 if left and sp is not None else 0)
        if count and n != count:
            return
        vecs = [board.vec(p.key, p.kind, p.extra) for p in list(fixed) + [c[1] for c in chosen]]
        vecs = [v for v in vecs if v is not None]
        pair = 0.0
        if len(vecs) > 1:
            m = np.vstack(vecs)
            g = m @ m.T
            k = len(vecs)
            pair = float((g.sum() - np.trace(g)) / (k * (k - 1)))
        score = sp_prior + (csum + fixed_sum + w['left'] * left.bit_count()) / denom + w['pair'] * pair
        if not count:
            lo, hi = TYPICAL_COUNT
            score -= w['count'] * max(0, lo - n, n - hi)
        item = (score, -nodes[0], tuple(c[1] for c in chosen), left, sp)
        best[0] = max(best[0], score)
        if len(keep) < TOP_COVERS:
            heapq.heappush(keep, item)
        elif score > keep[0][0]:
            heapq.heapreplace(keep, item)

    def rec(free, chosen, csum, res):
        """True if some cover exists below (for the dead memo).
        res -- tiles reserved for the leftover so far."""
        nodes[0] += 1
        if nodes[0] > NODE_BUDGET or time.monotonic() > deadline:
            raise _Stop
        if not free:
            if res:
                if not (MIN_WORD <= res.bit_count() <= LEFT_MAX and len(regions(res)) == 1
                        and (sp is not None or span(res)) and has_path(res)):
                    return False
            elif sp is None:
                return False
            leaf(chosen, csum, res)
            return True
        used_n = fixed_n + len(chosen) + (1 if res and sp is not None else 0)
        key = (free, res, used_n if count else 0)
        if key in dead:
            return False
        # Regions of what's still open: one may hold the leftover, every
        # other one needs words of MIN_WORD or more.
        open_regions = 0
        with_res = 0
        for r in regions(free | res):
            if r & res:
                with_res += 1
            elif r.bit_count() < MIN_WORD:
                dead.add(key)
                return False
            else:
                open_regions += 1
        if with_res > 1:
            dead.add(key)
            return False
        if count:
            # Fewest strands still to come. Tiles the leftover can still take
            # cost none: it is counted already (in used_n), or it is the
            # spangram (sp None), which fixed_n counts; and with sp None and
            # nothing reserved yet, one open region may be that leftover.
            spare = LEFT_MAX - res.bit_count() if (res or sp is None) else 0
            words = -(-max(0, free.bit_count() - spare) // MAX_KEY)
            regions_left = open_regions - (1 if sp is None and not res and open_regions else 0)
            if used_n + regions_left > count or used_n + words > count:
                dead.add(key)
                return False
        if keep:
            floor = best[0] - MARGIN
            if len(keep) >= TOP_COVERS:
                floor = max(floor, keep[0][0])
            bound = sum(cell_max[i] for i in tiles_of(free))
            bound = sp_prior + (csum + fixed_sum + w['left'] * res.bit_count() + bound) / denom + w['pair']
            if bound <= floor:
                return True   # can't beat what's kept; not dead
        pivot, fits = -1, None
        for i in tiles_of(free):
            f = [c for c in by_cell[i] if c[1].mask & free == c[1].mask]
            if fits is None or len(f) < len(fits):
                pivot, fits = i, f
                if len(f) <= 1:
                    break
        any_cover = False
        for c in fits[:FITS_MAX]:
            chosen.append(c)
            if rec(free & ~c[1].mask, chosen, csum + len(c[1].path) * c[0], res):
                any_cover = True
            chosen.pop()
        if res.bit_count() < LEFT_MAX:
            if rec(free & ~(1 << pivot), chosen, csum, res | (1 << pivot)):
                any_cover = True
        if not any_cover:
            dead.add(key)
        return any_cover

    try:
        rec(free0, [], 0.0, 0)
    except _Stop:
        pass
    return nodes[0], len(top) == len(cands)


##### solving #####

def solve(letters, lex, vectors=None, theme=None, count=None, marks=(), known=(),
          refused=(), popularity=None, weights=None, deadline_s=DEADLINE_SECONDS):
    """The answer for a grid.

    letters -- 48 upper-case letters (parse_grid)
    vectors -- an object with unit(words) -> unit vector or None (or None)
    theme   -- the clue text, or None
    count   -- theme words including the spangram (the game's "of N"), or None
    marks   -- the player's [(path, 'f'|'s'|'x')], see apply_marks
    known   -- [(path, is_spangram, label)] from James or the crowd
    refused -- lower-case words players say the game refused as theme words;
               the player's own found marks and `known` win over them
    Returns a dict (see _result)."""
    t0 = time.monotonic()
    w = dict(DEFAULT_WEIGHTS, **(weights or {}))
    board = _Board(letters, lex, vectors, theme, popularity, w)
    # A word the player found that James or the crowd already settled (the
    # same spelling on the same tiles) is the player's own find. It stays
    # fixed as settled, labelled 'found', and skips apply_marks, where it
    # would clash with itself or lose to an earlier mark. Anything else on
    # those tiles (the word traced backwards, "not a theme word") is a mark
    # apply_marks drops.
    marks = list(marks)
    known = list(known)
    place = {(word_on(letters, p), mask_of(p)): i for i, (p, _sp, _label) in enumerate(known)}
    mine = {}           # mark index -> known index
    for n, (p, k) in enumerate(marks):
        i = place.get((word_on(letters, p), mask_of(p))) if k != 'x' else None
        if i is not None and i not in mine.values():
            mine[n] = i
    rest = [n for n in range(len(marks)) if n not in mine]
    fixed_in = [(p, sp) for p, sp, _ in known]
    found, wrong, dropped = apply_marks(letters, [marks[n] for n in rest], fixed_in)
    dropped = [rest[d] for d in dropped]
    own_found = [(known[i][0], known[i][1]) for i in mine.values()]
    known = [(p, sp, 'found' if i in mine.values() else label) for i, (p, sp, label) in enumerate(known)]
    label_of = {}
    fixed = []
    sp_fixed = None
    for path, is_sp, label in list(known) + [(p, sp, 'found') for p, sp in found]:
        key = word_on(letters, path).lower()
        pl = _placement_for(board, key, path)
        label_of[(pl.key, pl.mask)] = label
        if is_sp:
            sp_fixed = pl
        else:
            fixed.append(pl)
    wrong |= {w for w in refused if isinstance(w, str)} - {key for key, _mask in label_of}
    if count is not None and not (1 <= count <= SIZE // MIN_WORD):
        count = None
    keep = []
    fixed_mask = 0
    for p in fixed + ([sp_fixed] if sp_fixed else []):
        fixed_mask |= p.mask
    deadline = t0 + deadline_s
    searched = 0
    if fixed_mask == FULL:
        if sp_fixed is not None:
            keep.append((0.0, 0, (), 0, sp_fixed))
    else:
        if sp_fixed is not None:
            spans_ = [(sp_fixed, 0.0)]
        else:
            cands = [p for p in board.places
                     if span(p.mask) and not p.mask & fixed_mask and p.key not in wrong]
            priors = _spangram_priors(board, cands)
            ranked = sorted(cands, key=lambda p: -priors[p])
            seen, spans_ = set(), []
            for p in ranked:
                if (p.key, p.mask) in seen:
                    continue
                seen.add((p.key, p.mask))
                spans_.append((p, priors[p]))
                if len(spans_) >= SPANGRAMS_SEARCHED:
                    break
        # Each round gives every spangram the same width of words, so a
        # wrong first spangram can't use up the time on wider lists.
        for width in WIDTHS:
            tried_all = True
            for sp, prior in spans_:
                if time.monotonic() > deadline:
                    break
                n, every = _cover(board, sp, prior, fixed, wrong, count, deadline, keep, width)
                searched += n
                tried_all &= every
            if keep or tried_all or time.monotonic() > deadline:
                break
        if not keep and sp_fixed is None and time.monotonic() < deadline:
            # No listed spangram fits: let the leftover be the spangram.
            searched += _cover(board, None, 0.0, fixed, wrong, count, deadline, keep)[0]
    return _result(board, keep, fixed, sp_fixed, label_of, found + own_found, dropped, wrong,
                   searched, time.monotonic() - t0)


def _placement_for(board, key, path):
    mask = mask_of(path)
    for p in board.places:
        if p.key == key and p.mask == mask:
            return p._replace(path=tuple(path))
    return Placement(key, mask, tuple(path), WORD, -1)


def _strand(board, p, kind, label):
    return {'word': board.lex.display(p.key, p.kind, p.extra), 'path': list(p.path),
            'kind': kind, 'label': label}


def _result(board, keep, fixed, sp_fixed, label_of, found, dropped, wrong, nodes, seconds):
    covers = sorted(keep, key=lambda c: -c[0])
    answer = []
    complete = bool(covers)
    if covers:
        top = covers[0][0]
        weights = [math.exp((c[0] - top) / TEMPERATURE) for c in covers]
        total = sum(weights)
        share = {}
        for wt, c in zip(weights, covers):
            strands = list(c[2]) + ([c[4]] if c[4] is not None else [])
            for p in strands:
                share[(p.key, p.mask)] = share.get((p.key, p.mask), 0.0) + wt / total
            if c[3]:
                share[('?', c[3])] = share.get(('?', c[3]), 0.0) + wt / total
        best = covers[0]
        sp = best[4]

        def label(p):
            k = (p.key, p.mask)
            if k in label_of:
                return label_of[k]
            s = share.get(k, 0.0)
            return 'sure' if s >= SURE else 'likely' if s >= LIKELY else 'guess'

        if sp is not None:
            answer.append(_strand(board, sp, 'spangram', label(sp)))
        for p in list(fixed) + list(best[2]):
            answer.append(_strand(board, p, 'theme', label(p)))
        if best[3]:
            s = share.get(('?', best[3]), 0.0)
            answer.append({'word': None, 'path': tiles_of(best[3]),
                           'kind': 'spangram' if sp is None else 'left',
                           'label': 'sure' if s >= SURE else 'likely' if s >= LIKELY else 'guess'})
    else:
        # No full cover in time: still show what's certain.
        if sp_fixed is not None:
            answer.append(_strand(board, sp_fixed, 'spangram', label_of.get((sp_fixed.key, sp_fixed.mask), 'found')))
        for p in fixed:
            answer.append(_strand(board, p, 'theme', label_of.get((p.key, p.mask), 'found')))
    answer.sort(key=lambda s: (s['kind'] != 'spangram', min(s['path']) if s['kind'] == 'left' else s['path'][0]))
    found_mask = 0
    for path, _sp in found:
        found_mask |= mask_of(path)
    return {
        'answer': answer,
        'complete': complete,
        'count': len(answer) if complete else None,
        'dropped': dropped,
        'found_tiles': tiles_of(found_mask),
        'nodes': nodes,
        'ms': round(seconds * 1000),
        '_places': board.places,
        '_wrong': wrong,
    }


##### hint words #####

def hint_words(result, popularity, blocked=None, limit=HINT_WORDS):
    """Common words on the board that aren't theme words, avoiding the
    tiles the player has found: [{'word', 'path'}], commonest first.

    blocked -- a function word -> True to leave it out (offensive terms)."""
    pop = popularity or {}
    theme = {(s['word'] or '').replace(' ', '').lower() for s in result['answer']}
    # A word lying inside one theme word (BLUE in BLUEBELL) would give it away.
    inside = [mask_of(s['path']) for s in result['answer']]
    found = mask_of(result['found_tiles'])
    best = {}
    for p in result['_places']:
        if p.kind != WORD or p.mask & found or p.key in theme:
            continue
        if any(p.mask & m == p.mask for m in inside):
            continue
        z = pop.get(p.key, 0.0)
        if z < HINT_MIN_ZIPF or (blocked and blocked(p.key)):
            continue
        if p.key not in best:
            best[p.key] = (z, p)
    ranked = sorted(best.values(), key=lambda zp: (-zp[0], zp[1].key))[:limit]
    return [{'word': p.key.upper(), 'path': list(p.path)} for _z, p in ranked]


def public(result):
    """The result without its internal fields, for JSON."""
    return {k: v for k, v in result.items() if not k.startswith('_')}


def first_pass(result):
    """What the solver said before any answer, compactly, for the Accuracy
    tab: {'answer': [[word, path, kind, label], ...]}."""
    return {'answer': [[s['word'], path_key(s['path']), s['kind'][0], s['label']] for s in result['answer']]}


##### the puzzle number #####

PUZZLE_ZERO_ORDINAL = 738948   # 2024-03-03: Strands #1 is 2024-03-04


def puzzle_number(day):
    return day.toordinal() - PUZZLE_ZERO_ORDINAL


def puzzle_label(day):
    """'Strands #1018, Wednesday, December 16' (English, like the game)."""
    return f'Strands #{puzzle_number(day)}, {day.strftime("%A")}, {day.strftime("%B")} {day.day}'
