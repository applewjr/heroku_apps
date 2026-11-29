"""Cube Clear solver engine. Pure functions over a word list, no Flask or DB.

Puzzmo's Cube Clear is a grid of letter tiles (6x6, 36 letters) to clear in
as few words as possible. The rules, from the game's own rules text
(checked 2026-11-28):

- A word is 3 or more tiles, each next to the last in any of the 8
  directions, no tile used twice. The path may cross itself.
- A word clears its own tiles. A word of NEIGHBOUR_MIN or more tiles also
  clears every tile next to it up, down, left or right (not diagonally).
- J, Q, X and Z are row-clear tiles: one used in a word clears its whole
  row, at the height it sits when the word is played. One cleared only as a
  neighbour, or by another row, does nothing more.
- Everything goes at once, then the tiles above fall straight down. An
  emptied column stays empty: nothing slides sideways.
- Score: every word costs 50 and every tile left 550, so a full clear comes
  first, then the fewest words.

A position is a tuple of column strings, each column's letters from the
bottom up, so falling is just dropping letters from a string. Tiles are
numbered x * STRIDE + y (column x from the left, y from the bottom), and a
move's clear is a bitmask of those numbers. Two paths that clear the same
tiles leave the same board, so they are one move; the commoner word names
it.

plan() finds a route quickly with a beam search, then spends what is left
of its time proving that no shorter route exists, word count by word count
(a count searched to the end proves it; a search the clock cuts off proves
nothing). Among routes of the fewest words it keeps the one whose rarest
word is commonest, since a rare word is the one the game may refuse.
"""

import bisect
import re
import time
from collections import Counter

# The board: the page always sends 6x6; the engine takes any grid up to
# MAX_SIDE a side (tests use small ones).
WIDTH = 6
HEIGHT = 6
MAX_SIDE = 8
# Tile numbers: x * STRIDE + y, so a mask fits MAX_SIDE x MAX_SIDE tiles.
STRIDE = MAX_SIDE

MIN_WORD = 3
# Words of this many tiles or more also clear their orthogonal neighbours.
NEIGHBOUR_MIN = 5
ROW_LETTERS = frozenset('jqxz')
EMPTY = '.'

# The game's score: per word, and per tile left on top of that.
WORD_COST = 50
TILE_COST = 550

# A word under this Zipf (or with no score) is tagged rare, as on /typeshift.
RARE_ZIPF = 2.0

# The quick route keeps this many boards at each word, those with no
# stranded tiles first (see _stranded), then the fewest tiles left. On 100
# random boards: a clear on 95, in about 0.1 s each (2026-11-28; ranking by
# tiles left alone found one on 58).
BEAM_WIDTH = 60
# Once a route's rarest word is this common, the search stops looking for a
# commoner route of the same length.
COMMON_ZIPF = 3.0
VOWELS = frozenset('aeiouy')
# No route is longer than this (a board of 36 tiles clears in 12 3-letter
# words at most, unless a tile can't be cleared at all).
MAX_WORDS = 12
# Routes of the best length kept besides the one shown.
OTHER_ROUTES = 3
# Bounds on what one plan holds: boards whose moves are kept, boards
# remembered as needing more words, and letter runs looked up. Past them
# the search still runs; it just works some things out again. Measured on
# Linux, 60 random boards at 2.5 s (2026-11-28): with these, a plan's
# memory peaks about 14 MB over the word list (19 MB with 400 boards and
# 150,000 runs), for the same share proven and a median 0.04 s slower.
MOVE_CACHE = 150
FAIL_CACHE = 60_000
LOOKED_CACHE = 40_000

_ROW = re.compile(r'[a-z.]{1,%d}' % MAX_SIDE)
_WORD = re.compile(r'[a-z]+')

# (dx, dy) to the 8 neighbours, then the 4 orthogonal ones.
# The plan's clock: a name of this module's own, so tests can drive it.
_clock = time.monotonic

_NEAR = tuple((dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy)
_ORTH = ((-1, 0), (1, 0), (0, -1), (0, 1))


class BoardError(ValueError):
    """A board or a path that can't be used as sent: the route makes it a 400."""


class OutOfTime(Exception):
    """The plan's clock ran out (caught inside plan(); never escapes it)."""


##### boards #####

def parse_board(rows):
    """The board as sent: one string per row, top row first, '.' for an
    emptied square. Returns (height, columns) with each column's letters
    from the bottom up, or BoardError. A letter over an empty square is a
    typo: tiles fall in Cube Clear."""
    if not isinstance(rows, (list, tuple)) or not 1 <= len(rows) <= MAX_SIDE:
        raise BoardError(f'a board has 1 to {MAX_SIDE} rows')
    texts = []
    for n, row in enumerate(rows, 1):
        text = row.strip().lower() if isinstance(row, str) else ''
        if not _ROW.fullmatch(text):
            raise BoardError(f'row {n} needs letters, or . for an empty square')
        texts.append(text)
    width = len(texts[0])
    if any(len(t) != width for t in texts):
        raise BoardError('every row needs the same number of squares')
    height = len(texts)
    columns = []
    for x in range(width):
        col = ''.join(texts[height - 1 - y][x] for y in range(height))
        letters = col.rstrip(EMPTY)
        if EMPTY in letters:
            y = letters.index(EMPTY)
            raise BoardError(f'row {height - y}, column {x + 1} is empty under a letter: '
                             'tiles fall in Cube Clear, so empty squares are only at the top')
        columns.append(letters)
    return height, tuple(columns)


def board_rows(height, columns):
    """The board as rows, top first, '.' for an empty square."""
    return [''.join(col[y] if y < len(col) else EMPTY for col in columns)
            for y in range(height - 1, -1, -1)]


def board_text(height, columns):
    """The board as one string, rows top first joined by '/'."""
    return '/'.join(board_rows(height, columns))


def is_start(height, columns):
    """A full starting board: every square filled, 6x6."""
    return height == HEIGHT and len(columns) == WIDTH and all(len(col) == height for col in columns)


def tiles_left(columns):
    return sum(len(col) for col in columns)


def cell(i, height):
    """Tile number -> [row from the top, column from the left], from 0."""
    x, y = divmod(i, STRIDE)
    return [height - 1 - y, x]


def apply_mask(columns, mask):
    """The board after clearing `mask`: each column drops those letters and
    falls; an emptied column stays (as '')."""
    out = []
    for x, col in enumerate(columns):
        bits = (mask >> (x * STRIDE)) & ((1 << STRIDE) - 1)
        if not bits:
            out.append(col)
        else:
            out.append(''.join(ch for y, ch in enumerate(col) if not (bits >> y) & 1))
    return tuple(out)


##### the word list #####

class Lexicon:
    """The word list as one sorted tuple: a prefix check and a lookup are
    the same binary search, so there is no trie or second set to hold. It
    shares the strings of the list it was built from (173k words: about
    1.4 MB of tuple). `bare` holds the letter counts of its words with no
    vowel (HMM, NTH, TSK: 17 in the site's list), for lower_bound."""

    __slots__ = ('words', 'bare')

    def __init__(self, words):
        self.words = words
        self.bare = tuple(Counter(w) for w in words if VOWELS.isdisjoint(w))

    @classmethod
    def build(cls, words):
        """From any iterable of words: those of MIN_WORD or more letters a-z
        are kept (a non-string, such as a stray NaN, is not)."""
        return cls(tuple(sorted({w for w in words
                                 if isinstance(w, str) and len(w) >= MIN_WORD and _WORD.fullmatch(w)})))

    def __len__(self):
        return len(self.words)

    def __contains__(self, word):
        if not isinstance(word, str):
            return False
        i = bisect.bisect_left(self.words, word)
        return i < len(self.words) and self.words[i] == word


##### moves #####

def _geometry(columns):
    """letters {tile: letter}, near {tile: 8-neighbour tiles}, orth {tile:
    mask of its orthogonal neighbours}, rows {y: mask of that row}."""
    width = len(columns)
    letters = {}
    for x, col in enumerate(columns):
        for y, ch in enumerate(col):
            letters[x * STRIDE + y] = ch
    near, orth, rows = {}, {}, {}
    for i in letters:
        x, y = divmod(i, STRIDE)
        near[i] = tuple(j for j in ((x + dx) * STRIDE + y + dy for dx, dy in _NEAR
                                    if 0 <= x + dx < width and 0 <= y + dy < STRIDE)
                        if j in letters)
        m = 0
        for dx, dy in _ORTH:
            if 0 <= x + dx < width and 0 <= y + dy < STRIDE and (x + dx) * STRIDE + y + dy in letters:
                m |= 1 << ((x + dx) * STRIDE + y + dy)
        orth[i] = m
        rows[y] = rows.get(y, 0) | (1 << i)
    return letters, near, orth, rows


def clear_mask(columns, path):
    """The tiles a word along `path` (tile numbers) clears."""
    letters, _near, orth, rows = _geometry(columns)
    return _clear(path, letters, orth, rows)


def _clear(path, letters, orth, rows):
    mask = 0
    for i in path:
        mask |= 1 << i
        if letters[i] in ROW_LETTERS:
            mask |= rows[i % STRIDE]
        if len(path) >= NEIGHBOUR_MIN:
            mask |= orth[i]
    return mask


def moves(columns, lexicon, popularity=None, exclude=frozenset(), looked=None):
    """Every word the board allows, one per distinct clear:
    {mask: (zipf, word, path)}, path a tuple of tile numbers. When two paths
    clear the same tiles, the commoner word (then the earlier) names it.

    looked -- a dict of letter strings already looked up in this lexicon (0:
              no word starts so, 1: a start only, 2: a word), shared across
              one plan's boards, which repeat most of their letter runs."""
    letters, near, orth, rows = _geometry(columns)
    words = lexicon.words
    n_words = len(words)
    bisect_left = bisect.bisect_left
    pop = popularity or {}
    if looked is None:
        looked = {}
    found = {}
    path = []

    def walk(i, s, used, row_bits, orth_bits):
        path.append(i)
        if len(s) >= MIN_WORD and looked[s] == 2 and s not in exclude:
            mask = used | row_bits | (orth_bits if len(s) >= NEIGHBOUR_MIN else 0)
            z = pop.get(s, 0.0)
            old = found.get(mask)
            if old is None or z > old[0]:
                found[mask] = (z, s, tuple(path))
        for j in near[i]:
            if not (used >> j) & 1:
                t = s + letters[j]
                r = looked.get(t)
                if r is None:
                    k = bisect_left(words, t)
                    r = (2 if words[k] == t else 1) if k < n_words and words[k].startswith(t) else 0
                    looked[t] = r
                if r:
                    walk(j, t, used | (1 << j),
                         row_bits | (rows[j % STRIDE] if letters[j] in ROW_LETTERS else 0),
                         orth_bits | orth[j])
        path.pop()

    for i, ch in letters.items():
        if ch not in looked:
            k = bisect_left(words, ch)
            looked[ch] = 1 if k < n_words and words[k].startswith(ch) else 0
        if looked[ch]:
            walk(i, ch, 1 << i, rows[i % STRIDE] if ch in ROW_LETTERS else 0, orth[i])
    return found


def path_word(columns, path):
    """The word along `path` (tile numbers), or BoardError if it isn't a
    path: tiles on the board, each next to the last, none twice, MIN_WORD
    or more."""
    letters, near, _orth, _rows = _geometry(columns)
    if not isinstance(path, (list, tuple)) or not MIN_WORD <= len(path) <= len(letters):
        raise BoardError(f'a word is {MIN_WORD} or more tiles')
    if len(set(path)) != len(path):
        raise BoardError('a word uses each tile once')
    for k, i in enumerate(path):
        if i not in letters:
            raise BoardError('that word goes off the board')
        if k and i not in near[path[k - 1]]:
            raise BoardError('each tile in a word must touch the one before it')
    return ''.join(letters[i] for i in path)


def tile_number(height, columns, rc):
    """[row from the top, column from the left] -> tile number, or
    BoardError if it isn't a tile on this board."""
    if (not isinstance(rc, (list, tuple)) or len(rc) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in rc)):
        raise BoardError('a tile is [row, column]')
    r, x = rc
    y = height - 1 - r
    if not (0 <= x < len(columns) and 0 <= y < len(columns[x])):
        raise BoardError('that tile is not on the board')
    return x * STRIDE + y


def play(height, columns, cells):
    """A word the player traced, as [row, column] cells: (word, columns
    after it). BoardError if the cells aren't a path on this board. Whether
    the word is in a list is the caller's question: the game took it."""
    if not isinstance(cells, (list, tuple)) or len(cells) > height * len(columns):
        raise BoardError('a word is a list of tiles')
    path = [tile_number(height, columns, rc) for rc in cells]
    word = path_word(columns, path)
    return word, apply_mask(columns, clear_mask(columns, path))


##### the search #####

class _Search:
    """One plan's search: its clock, the moves of boards it has met (masks
    and Zipfs only, biggest clear first) and the boards it has shown to need
    more words."""

    def __init__(self, lexicon, popularity, exclude, deadline):
        self.lexicon = lexicon
        self.popularity = popularity
        self.exclude = exclude
        self.deadline = deadline
        self.cache = {}
        # (board, words) -> the highest floor found to have no route: no
        # route within `words` words whose rarest word beats it.
        self.failed = {}
        # Letter runs looked up so far (see moves), until LOOKED_CACHE.
        self.looked = {}
        self.generated = 0
        # The beam's best partial route so far (see beam).
        self.partial = None

    def tick(self):
        if _clock() > self.deadline:
            raise OutOfTime

    def options(self, columns):
        """(masks, zipfs, sizes), biggest clear first."""
        got = self.cache.get(columns)
        if got is None:
            self.tick()
            if len(self.looked) > LOOKED_CACHE:
                self.looked = {}
            found = moves(columns, self.lexicon, self.popularity, self.exclude, self.looked)
            self.generated += 1
            order = sorted(found.items(), key=lambda kv: (-kv[0].bit_count(), -kv[1][0]))
            got = (tuple(m for m, _ in order), tuple(v[0] for _, v in order),
                   tuple(m.bit_count() for m, _ in order))
            if len(self.cache) < MOVE_CACHE:
                self.cache[columns] = got
        return got

    def beam(self, columns, n):
        """The first clear the beam finds as [(mask, zipf)] (the commonest of
        the shortest it saw), or None. As it goes, self.partial keeps the
        partial route the game would score best, (route, tiles left), over
        every board it makes, kept for the next layer or not, so a clock
        that runs out mid-beam still leaves it."""
        layer = [(columns, n, [])]
        self.partial = ([], n)
        best_rank, best_floor = 0, float('-inf')
        for words in range(1, MAX_WORDS + 1):
            nxt = {}
            done = None
            for cols, left, route in layer:
                masks, zipfs, sizes = self.options(cols)
                for m, z, size in zip(masks, zipfs, sizes):
                    step = route + [(m, z)]
                    if size == left:
                        if done is None or _floor(step) > _floor(done):
                            done = step
                        continue
                    rank = TILE_COST * (n - left + size) - WORD_COST * words
                    if rank >= best_rank:
                        floor = _floor(step)
                        if rank > best_rank or floor > best_floor:
                            best_rank, best_floor, self.partial = rank, floor, (step, left - size)
                    child = apply_mask(cols, m)
                    old = nxt.get(child)
                    if old is None or _floor(step) > _floor(old[2]):
                        nxt[child] = (child, left - size, step)
            if done is not None:
                return done
            if not nxt:
                break
            layer = sorted(nxt.values(),
                           key=lambda t: (_stranded(t[0]) > 0, t[1], -_floor(t[2])))[:BEAM_WIDTH]
        return None

    def find(self, columns, n, words, floor):
        """A route of at most `words` words that clears the board (n tiles)
        and whose rarest word's Zipf is above `floor`, as [(mask, zipf)], or
        None if there is none. Raises OutOfTime."""
        if n == 0:
            return []
        if words == 0 or lower_bound(columns, self.lexicon) > words:
            return None
        # One short string per entry: a tuple of column strings costs
        # several times the memory.
        key = f"{words}:{'/'.join(columns)}"
        bar = self.failed.get(key)
        if bar is not None and floor >= bar:
            return None
        masks, zipfs, sizes = self.options(columns)
        if words == 1:
            best = None
            for m, z, size in zip(masks, zipfs, sizes):
                if size < n:
                    break
                if z > floor and (best is None or z > best[1]):
                    best = (m, z)
            if best is not None:
                return [best]
        else:
            for m, z, size in zip(masks, zipfs, sizes):
                if z <= floor:
                    continue
                if size == n:
                    return [(m, z)]
                rest = self.find(apply_mask(columns, m), n - size, words - 1, floor)
                if rest is not None:
                    return [(m, z)] + rest
        if bar is None or floor < bar:
            if len(self.failed) < FAIL_CACHE or key in self.failed:
                self.failed[key] = floor
        return None


def _groups(columns):
    """The board's groups of touching tiles, as lists of column strings.

    Columns stand on the bottom, so two non-empty columns side by side
    always touch (their bottom tiles at least): a group is a run of
    non-empty columns, and empty columns are what part them. Clearing never
    fills a column again, so groups only ever split, never join. A word's
    path lies in one group, and so does everything it clears, except the
    rows its J/Q/X/Z clear."""
    groups, run = [], []
    for col in columns:
        if col:
            run.append(col)
        elif run:
            groups.append(run)
            run = []
    if run:
        groups.append(run)
    return groups


def _has_row_letters(columns):
    return any(ch in ROW_LETTERS for col in columns for ch in col)


def _stranded(columns):
    """How many tiles sit in a group too small for a word, or with no vowel
    (Y counts). Such tiles mostly go only by a row clear, so the beam puts
    boards with them last. Only a guess: a few words have no vowel (HMM,
    NTH), and lower_bound is what decides a board can't be cleared."""
    out = 0
    for group in _groups(columns):
        size = sum(len(col) for col in group)
        if size < MIN_WORD or not any(ch in VOWELS for col in group for ch in col):
            out += size
    return out


def _dead(group, lexicon):
    """Can no word of the group's own ever clear it? So with fewer than
    MIN_WORD tiles, and with no vowel (Y counts) when none of the list's
    vowel-free words (HMM, NTH) has letters the group holds. Without a
    list (None), only the size counts."""
    if sum(len(col) for col in group) < MIN_WORD:
        return True
    if lexicon is None or any(ch in VOWELS for col in group for ch in col):
        return False
    have = Counter(''.join(group))
    return not any(all(have[ch] >= k for ch, k in need.items()) for need in lexicon.bare)


def lower_bound(columns, lexicon=None):
    """At least this many more words clear the board (MAX_WORDS + 1: it
    can't be cleared). With no J/Q/X/Z on the board, every group needs a
    word of its own, and a group no word can clear (_dead) never goes. A
    row clear can reach across groups, so with one on the board this only
    says 1."""
    if not any(columns):
        return 0
    if _has_row_letters(columns):
        return 1
    groups = _groups(columns)
    if any(_dead(group, lexicon) for group in groups):
        return MAX_WORDS + 1
    return len(groups)


def _floor(route):
    """A route's rarest word's Zipf (higher is safer)."""
    return min(z for _m, z in route) if route else float('inf')


def _steps(height, columns, route, lexicon, popularity, exclude):
    """A route of masks as the page shows it: each word, its path, the other
    tiles it clears, and the board after it."""
    steps = []
    for mask, _z in route:
        z, word, path = moves(columns, lexicon, popularity, exclude)[mask]
        on_path = 0
        for i in path:
            on_path |= 1 << i
        extra = [cell(i, height) for i in _bits(mask & ~on_path)]
        columns = apply_mask(columns, mask)
        steps.append({'word': word, 'path': [cell(i, height) for i in path], 'clears': extra,
                      'after': board_rows(height, columns), 'zipf': round(z, 2), 'rare': z < RARE_ZIPF})
    return steps


def _bits(mask):
    while mask:
        low = mask & -mask
        yield low.bit_length() - 1
        mask ^= low


def plan(height, columns, lexicon, popularity=None, exclude=frozenset(), seconds=2.0):
    """The fewest-words route to clear the board, as the page renders it.

    status -- 'cleared': no tiles left. 'no_words': no word fits.
              'fewest': the route is proven to be the fewest words (every
              shorter count was searched to the end). 'found': a route, but
              the clock ran out before a shorter one was ruled out.
              'stuck': no full clear found; the route is the partial one
              the game would score best, and 'left' says what stays.
    words  -- how many words the route takes (None if there is no route)
    route  -- the steps (see _steps)
    others -- up to OTHER_ROUTES more routes of the same length, rarest
              word less common than the route's
    """
    start = _clock()
    n = tiles_left(columns)
    out = {'status': 'cleared', 'words': 0, 'tiles': n, 'route': [], 'others': [], 'left': 0}
    if n == 0:
        return out
    search = _Search(lexicon, popularity or {}, exclude, start + seconds)
    pop = popularity or {}
    # The first moves are worked out whatever the clock says: without them
    # there is nothing to show.
    search.deadline = float('inf')
    if not search.options(columns)[0]:
        out.update(status='no_words', words=None, left=n)
        return out
    search.deadline = start + seconds

    best = None
    proven = False
    others = []
    try:
        best = search.beam(columns, n)
        limit = len(best) - 1 if best else MAX_WORDS
        for words in range(1, limit + 1):
            found = search.find(columns, n, words, -1.0)
            if found is not None:
                best = found
                break
        proven = best is not None
        # The commonest route of that length: raise the floor until no
        # route beats it.
        while best is not None and _floor(best) < COMMON_ZIPF:
            better = search.find(columns, n, len(best), _floor(best))
            if better is None:
                break
            if len(better) < len(best):
                # Only possible when the count wasn't proven: a shorter
                # route wins outright, and the longer ones are no others.
                others = []
            else:
                others.insert(0, best)
            best = better
    except OutOfTime:
        pass

    if best is None:
        # The beam's best partial route, even if the clock stopped it.
        route, left = search.partial or ([], n)
        out.update(status='stuck', words=len(route) or None, left=left,
                   route=_steps(height, columns, route, lexicon, pop, exclude))
    else:
        out.update(status='fewest' if proven else 'found', words=len(best),
                   route=_steps(height, columns, best, lexicon, pop, exclude),
                   others=[_steps(height, columns, r, lexicon, pop, exclude) for r in others[:OTHER_ROUTES]])
    out['seconds'] = round(_clock() - start, 3)
    out['generated'] = search.generated
    return out
