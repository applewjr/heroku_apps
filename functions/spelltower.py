"""SpellTower solver engine. Pure functions over a word list, no Flask or DB.

Puzzmo's SpellTower is a tower of letter tiles (9 columns, 13 rows) played
for points. The rules, from the game's own help text and how it behaves
(checked 2026-12-31; Yahoo's SpellTower is the same game with its own daily
board):

- A word is 3 or more tiles, each next to the last in any of the 8
  directions, no tile used twice. The path may cross itself.
- A word clears its own tiles, and every blank (grey) tile directly above,
  below, left or right of one of them. A word of NEIGHBOUR_MIN or more tiles
  clears every tile next to it that way, letters too. Blanks can't be part
  of a word.
- J, Q, X and Z are row tiles: one used in a word clears its whole row, at
  the height it sits when the word is played. One cleared only as a
  neighbour, or by another row, does nothing more.
- Everything goes at once, then the tiles above fall straight down. An
  emptied column stays empty: nothing slides sideways.
- A word scores (the values of every tile it clears, its own included) x
  (its length) x (1 + the star tiles in it). A star that is cleared but not
  in the word multiplies nothing.
- At the end, CLEAR_BONUS if no column is higher than LOW_ROWS tiles (blanks
  count), and CLEAR_BONUS again if the board is empty.

A board is an array of CELLS tile codes: 0 for an empty square, 1-26 for a
letter, BLANK_CODE for a blank, and STAR added to a letter with a star. Tile
x * HEIGHT + y is column x from the left, y from the bottom. As text (from
the page, a paste, the database) a board is its rows, top first: a capital
letter, a small letter for a star tile, BLANK, or EMPTY.

plan() looks for the route with the most points. It is a beam search: it
keeps the best boards after each word, ranked by the points so far plus a
guess at what the tiles left are worth, and runs again with other weights and
wider beams (PASSES) until its time is up. It finds a good route, never a
proven best one: a full tower has thousands of words, and each leaves a
different board. What makes it quick enough is that the words of several
boards are found at once, in numpy, over the word list packed into two flat
arrays (Lexicon), which can sit in a file. BATCH keeps the memory of that
small: the web process has 512 MB for the whole site.
"""

import os
import tempfile
import time

import numpy as np

WIDTH = 9
HEIGHT = 13
CELLS = WIDTH * HEIGHT

MIN_WORD = 3
# Longer words are left out of the packed list.
MAX_WORD = 20
# Words of this many tiles or more clear every tile next to them.
NEIGHBOUR_MIN = 5
ROW_LETTERS = 'JQXZ'
BLANK = '_'
EMPTY = '.'
BLANK_CODE = 27
STAR = 32

# What each letter is worth, as the game shows while a word is traced.
LETTER_VALUES = dict(zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ',
                         (1, 4, 4, 3, 1, 5, 3, 5, 1, 9, 6, 2, 4, 2, 1, 4, 12, 2, 1, 2, 1, 5, 5, 9, 5, 11)))
CLEAR_BONUS = 1000
LOW_ROWS = 2

# A word under this Zipf (or with no score) is tagged rare, as on /cube_clear,
# and counts RARE_KEEP of its points when routes are compared: the game is
# likelier to refuse it.
RARE_ZIPF = 2.0
RARE_KEEP = 0.9

# The search's runs, in order, each (boards kept at each word, what a point of
# tile value left on the board is worth). Below 0, tiles left cost points, so
# that run goes for the full clear. No one weight suits every tower: on 36
# made-up ones (2026-12-31) the best of three runs beat any single one by 5%,
# and playing the biggest word each time by about half.
PASSES = ((40, 4.0), (40, -12.0), (120, 4.0), (120, -12.0), (120, 2.0), (300, 4.0), (300, -12.0), (300, 7.0),
          (500, 4.0), (500, -12.0))
# What a star left on the board is worth, and a tile in a column with nothing
# either side of it (which only its own column can clear).
STAR_WORTH = 150.0
LONE_COST = 8.0
# Boards whose words are found at once. More is a little faster and takes more
# memory: on Linux (2026-12-31) a solve's own peak is about 2 MB at 2, 3 at 6.
BATCH = 2
# The most paths _find_words follows at once. Real-looking towers need up to
# 6,000 a board and ones of only seven common letters 11,000, so this never
# touches a real one. A made-up board of a few repeated letters has millions,
# and took 470 MB before this cap (2026-12-31).
MAX_PATHS = 24000
# The first run may go on this long when its time is up sooner.
FIRST_RUN_SECONDS = 5.0
# No route is longer than this.
MAX_WORDS = CELLS // MIN_WORD
# How many of the biggest single words plan() lists for each board.
TOP_WORDS = 5


class BoardError(ValueError):
    """A board or a path that can't be used as sent: the route makes it a 400."""


# The plan's clock: a name of this module's own, so tests can drive it.
_clock = time.monotonic


##### the grid, worked out once #####

def _split(masks):
    """Python ints of CELLS bits as two uint64 arrays: tiles 0-63, and the rest."""
    low = (1 << 64) - 1
    return (np.array([m & low for m in masks], np.uint64), np.array([m >> 64 for m in masks], np.uint64))


def _grid():
    near = np.full((CELLS + 1, 8), CELLS, np.int16)
    orth, row = [0] * CELLS, [0] * CELLS
    for t in range(CELLS):
        x, y = divmod(t, HEIGHT)
        steps = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy]
        for k, (dx, dy) in enumerate(steps):
            if 0 <= x + dx < WIDTH and 0 <= y + dy < HEIGHT:
                near[t, k] = (x + dx) * HEIGHT + y + dy
                if not (dx and dy):
                    orth[t] |= 1 << int(near[t, k])
        row[t] = sum(1 << (c * HEIGHT + y) for c in range(WIDTH))
    return near, orth, row


# _NEAR: each tile's 8 neighbours, CELLS (no tile) where the board ends.
# _ORTH_BITS, _ROW_BITS: its orthogonal neighbours and its row, as bits.
_NEAR, _ORTH_BITS, _ROW_BITS = _grid()
_ORTH = _split(_ORTH_BITS)
_ROW = _split(_ROW_BITS)
_BIT = _split([1 << t for t in range(CELLS)] + [0])

# By tile code: its value, and whether it's a row tile.
_VALUES = np.zeros(64, np.uint8)
_IS_ROW = np.zeros(64, bool)
for _ch, _v in LETTER_VALUES.items():
    for _code in (ord(_ch) - 64, ord(_ch) - 64 + STAR):
        _VALUES[_code] = _v
        _IS_ROW[_code] = _ch in ROW_LETTERS


##### boards #####

def _code(ch):
    if ch == EMPTY:
        return 0
    if ch == BLANK:
        return BLANK_CODE
    if 'A' <= ch <= 'Z':
        return ord(ch) - 64
    if 'a' <= ch <= 'z':
        # A row tile never carries a star.
        return ord(ch) - 96 + (0 if ch.upper() in ROW_LETTERS else STAR)
    raise ValueError(ch)


def _char(code):
    if code == 0:
        return EMPTY
    if code == BLANK_CODE:
        return BLANK
    return chr(code + 64) if code < STAR else chr(code - STAR + 96)


def parse_board(rows):
    """The board as sent (HEIGHT strings of WIDTH squares, top row first; see
    the module docstring) as an array of tile codes, or BoardError. A tile
    over an empty square is a typo: tiles fall in SpellTower."""
    if not isinstance(rows, (list, tuple)) or len(rows) != HEIGHT:
        raise BoardError(f'a board has {HEIGHT} rows')
    board = np.zeros(CELLS, np.uint8)
    for r, row in enumerate(rows):
        if not isinstance(row, str) or len(row) != WIDTH:
            raise BoardError(f'row {r + 1} needs {WIDTH} squares')
        for x, ch in enumerate(row):
            try:
                board[x * HEIGHT + HEIGHT - 1 - r] = _code(ch)
            except ValueError:
                raise BoardError(f'row {r + 1} needs letters, {BLANK} for a blank tile or {EMPTY} for an empty square')
    for x in range(WIDTH):
        column = board[x * HEIGHT:(x + 1) * HEIGHT]
        height = int((column > 0).sum())
        if (column[height:] > 0).any():
            y = int(np.flatnonzero(column == 0)[0])
            raise BoardError(f'row {HEIGHT - y}, column {x + 1} is empty under a tile: '
                             'tiles fall in SpellTower, so empty squares are only at the top')
    return board


def board_rows(board):
    """The board as rows, top first."""
    return [''.join(_char(int(board[x * HEIGHT + y])) for x in range(WIDTH)) for y in range(HEIGHT - 1, -1, -1)]


def board_text(board):
    """The board as one string, its rows joined by '/'."""
    return '/'.join(board_rows(board))


def is_start(board):
    """A full starting board: every square filled."""
    return bool((board > 0).all())


def tiles_left(board):
    return int((board > 0).sum())


def end_bonus(board):
    """The points the game adds if play stops at this board."""
    heights = (board.reshape(WIDTH, HEIGHT) > 0).sum(1)
    return CLEAR_BONUS * (int(heights.max() <= LOW_ROWS) + int(heights.max() == 0))


def cell(t):
    """Tile number -> [row from the top, column from the left], from 0."""
    x, y = divmod(int(t), HEIGHT)
    return [HEIGHT - 1 - y, x]


def tile_number(board, rc):
    """[row from the top, column from the left] -> tile number, or BoardError
    if there's no letter there."""
    if (not isinstance(rc, (list, tuple)) or len(rc) != 2
            or not all(isinstance(v, int) and not isinstance(v, bool) for v in rc)):
        raise BoardError('a tile is [row, column]')
    r, x = rc
    if not (0 <= x < WIDTH and 0 <= r < HEIGHT):
        raise BoardError('that tile is not on the board')
    t = x * HEIGHT + HEIGHT - 1 - r
    if board[t] in (0, BLANK_CODE):
        raise BoardError('a word can only use letters')
    return t


def _spell(board, path):
    return ''.join(chr((int(board[t]) & 31) + 96) for t in path)


def score(board, path):
    """What the word along `path` (tile numbers) does: (points, the tiles it
    clears, its own first)."""
    big = len(path) >= NEIGHBOUR_MIN
    mask = 0
    for t in path:
        mask |= 1 << t
        if _IS_ROW[board[t]]:
            mask |= _ROW_BITS[t]
        for u in _bits(_ORTH_BITS[t]):
            if big or board[u] == BLANK_CODE:
                mask |= 1 << u
    on_path = set(path)
    cleared = list(path) + [t for t in _bits(mask) if board[t] and t not in on_path]
    stars = sum(1 for t in path if board[t] & STAR)
    return sum(int(_VALUES[board[t]]) for t in cleared) * len(path) * (1 + stars), cleared


def _bits(mask):
    while mask:
        low = mask & -mask
        yield low.bit_length() - 1
        mask ^= low


def _fall(boards):
    """Boards (N x CELLS) with their emptied squares closed up."""
    b = boards.reshape(-1, WIDTH, HEIGHT)
    order = np.argsort(b == 0, axis=2, kind='stable')
    return np.take_along_axis(b, order, axis=2).reshape(-1, CELLS)


def after(board, cleared):
    """The board once these tiles are gone."""
    left = board.copy()
    left[cleared] = 0
    return _fall(left)[0]


def play(board, cells):
    """A word the player traced, as [row, column] cells: (word, points, the
    board after it). BoardError if the cells aren't a path on this board.
    Whether the word is in a list is the caller's question: the game took it."""
    if not isinstance(cells, (list, tuple)) or not MIN_WORD <= len(cells) <= CELLS:
        raise BoardError(f'a word is {MIN_WORD} or more tiles')
    path = [tile_number(board, rc) for rc in cells]
    if len(set(path)) != len(path):
        raise BoardError('a word uses each tile once')
    for a, b in zip(path, path[1:]):
        if b not in _NEAR[a]:
            raise BoardError('each tile in a word must touch the one before it')
    points, cleared = score(board, path)
    return _spell(board, path), points, after(board, cleared)


##### the word list #####

class Lexicon:
    """The word list as a tree of letters packed in two arrays, about 3 MB for
    the site's 173,000 words. Node 0 is the root, and a node's children sit
    together, in letter order. `mask`: bit 1-26 for each letter that can come
    next, WORD if the letters so far are a word, RARE if a rare one. `first`:
    the node's first child, so a child is first + how many smaller letters
    can also come next."""

    __slots__ = ('mask', 'first')

    WORD = np.uint32(1 << 30)
    RARE = np.uint32(1 << 31)

    def __init__(self, mask, first):
        self.mask = mask
        self.first = first

    @classmethod
    def build(cls, words, popularity=None):
        """From any iterable of words: those of MIN_WORD to MAX_WORD letters
        a-z are kept (a non-string, such as a stray NaN, is not)."""
        pop = popularity or {}
        # A word listed twice does no harm here, and a set to drop it would be
        # the biggest thing in the build.
        kept = [w for w in words if isinstance(w, str) and MIN_WORD <= len(w) <= MAX_WORD
                and w.isascii() and w.isalpha() and w.islower()]
        kept.sort()
        if not kept:
            return cls(np.zeros(1, np.uint32), np.zeros(1, np.int32))
        n = len(kept)
        rare = np.fromiter((pop.get(w, 0.0) < RARE_ZIPF for w in kept), bool, n)
        letters = np.array(kept, f'S{MAX_WORD}').view(np.uint8).reshape(n, MAX_WORD)
        del kept
        masks, firsts = [], []
        # One letter further at a time: `node` is each word's node in the
        # level above (counted from 0 there), `new` marks the words whose
        # letters so far differ from the word before.
        node = np.zeros(n, np.int32)
        new = np.zeros(n, bool)
        new[0] = True
        level = np.zeros(1, np.uint32)
        total = 1
        for d in range(MAX_WORD + 1):
            col = letters[:, d] if d < MAX_WORD else np.zeros(n, np.uint8)
            new[1:] |= col[1:] != col[:-1]
            starts = np.flatnonzero(new & (col > 0))
            first = np.zeros(len(level), np.int32)
            if len(starts):
                parents = node[starts]
                np.bitwise_or.at(level, parents, np.uint32(1) << (col[starts] - 96).astype(np.uint32))
                parents, at = np.unique(parents, return_index=True)
                first[parents] = total + at
            masks.append(level)
            firsts.append(first)
            if not len(starts):
                break
            total += len(starts)
            node = (np.cumsum(new & (col > 0), dtype=np.int32) - 1).astype(np.int32)
            level = np.zeros(len(starts), np.uint32)
            ends = np.flatnonzero((col > 0) & ((letters[:, d + 1] == 0) if d + 1 < MAX_WORD else True))
            level[node[ends]] = cls.WORD
            level[node[ends[rare[ends]]]] |= cls.RARE
        del letters, node, new
        mask = np.concatenate(masks)
        del masks
        return cls(mask, np.concatenate(firsts))

    def on_disk(self, folder):
        """The same list with its arrays read from a file in `folder`, so they
        aren't the process's own memory (functions/mapped.py says why, and
        why not the temp folder). The file has no name to clean up: it goes
        when the arrays do. Raises OSError if it can't be written."""
        os.makedirs(folder, exist_ok=True)
        arrays = []
        for array in (self.mask, self.first):
            with tempfile.TemporaryFile(dir=folder) as f:
                array.tofile(f)
                f.flush()
                arrays.append(np.memmap(f, array.dtype, 'r', shape=array.shape))
        return type(self)(*arrays)

    def child(self, node, code):
        """The child nodes for these letters (1-26), which must exist."""
        below = self.mask[node] & ((np.uint32(1) << code) - np.uint32(1))
        return self.first[node] + np.bitwise_count(below).astype(np.int32)

    def find(self, word):
        """The word's node, or None if it isn't in the list."""
        if not isinstance(word, str) or not word:
            return None
        node = 0
        for ch in word:
            code = ord(ch) - 96
            if not 1 <= code <= 26 or not (int(self.mask[node]) >> code) & 1:
                return None
            node = int(self.child(node, np.uint32(code)))
        return node if self.mask[node] & self.WORD else None

    def __contains__(self, word):
        return self.find(word) is not None

    def __len__(self):
        return int(np.count_nonzero(self.mask & self.WORD))


##### every word on a batch of boards #####

def _pack(flags):
    """Flags (N x CELLS) as two uint64 arrays of bits."""
    return ((flags[:, :64] * _BIT[0][:64]).sum(1, dtype=np.uint64),
            (flags[:, 64:] * _BIT[1][64:CELLS]).sum(1, dtype=np.uint64))


def _count(pair, bits, at):
    """How many of each row's tiles (pair) are among its board's `bits`."""
    return (np.bitwise_count(pair[0] & bits[0][at]).astype(np.int32)
            + np.bitwise_count(pair[1] & bits[1][at]))


def _find_words(boards, lexicon, banned=None):
    """Every way to trace every word on these boards (N x CELLS), as a list of
    one dict per word length: `at` (which board), `node` (the word's, in the
    list), `path` (tile numbers), `low`
    and `high` (the bits of the tiles it clears), `value` (what those are
    worth together), `points`, `stars` (how many it clears) and `rare`.

    All the boards' paths grow together, a letter at a time, each step one
    numpy pass over every path so far. Past MAX_PATHS, an even spread of them
    goes on, so the words of a board made to have millions aren't all found."""
    n = len(boards)
    codes = boards & 31
    letters = np.zeros((n, CELLS + 1), np.uint8)
    letters[:, :CELLS] = np.where(codes == BLANK_CODE, 0, codes)
    filled = _pack(boards > 0)
    blanks = _pack(codes == BLANK_CODE)
    stars = _pack((boards & STAR) > 0)
    values = _VALUES[boards]
    # The values' binary digits, so that adding up a word's cleared tiles is
    # four bit counts.
    digits = [_pack((values >> k) & 1 > 0) for k in range(4)]
    # What each tile clears if used: in a short word (blanks beside it, and a
    # row tile's row) and in a long one (everything beside it).
    is_row = _IS_ROW[boards]
    short, long = [], []
    for half in (0, 1):
        row = np.where(is_row, _ROW[half], np.uint64(0)) & filled[half][:, None]
        short.append(row | (_ORTH[half] & blanks[half][:, None]))
        long.append(row | (_ORTH[half] & filled[half][:, None]))

    at, tile = np.nonzero(letters[:, :CELLS])
    code = letters[at, tile].astype(np.uint32)
    starts = (lexicon.mask[0] >> code) & np.uint32(1) > 0
    at, tile, code = at[starts].astype(np.int32), tile[starts].astype(np.int16), code[starts]
    node = lexicon.child(np.zeros(len(at), np.int32), code)
    low, high = _BIT[0][tile], _BIT[1][tile]
    letters = letters.ravel()
    steps = [(None, tile)]
    found = []
    while len(tile):
        near = _NEAR[tile]
        code = letters[at[:, None] * (CELLS + 1) + near]
        nexts = lexicon.mask[node]
        go = np.flatnonzero((nexts[:, None] >> code) & np.uint32(1))
        came = (go >> 3).astype(np.int32)
        tile = near.ravel()[go]
        code = code.ravel()[go].astype(np.uint32)
        free = ((low[came] & _BIT[0][tile]) | (high[came] & _BIT[1][tile])) == 0
        came, tile, code = came[free], tile[free], code[free]
        if len(tile) > MAX_PATHS:
            some = np.linspace(0, len(tile) - 1, MAX_PATHS).astype(np.int64)
            came, tile, code = came[some], tile[some], code[some]
        node = lexicon.child(node[came], code)
        at = at[came]
        low, high = low[came] | _BIT[0][tile], high[came] | _BIT[1][tile]
        steps.append((came, tile))
        length = len(steps)
        if length < MIN_WORD:
            continue
        ends = np.flatnonzero(lexicon.mask[node] & Lexicon.WORD)
        if banned is not None and len(ends):
            ends = ends[~np.isin(node[ends], banned)]
        if not len(ends):
            continue
        path = np.empty((len(ends), length), np.int16)
        k = ends
        for d in range(length - 1, -1, -1):
            path[:, d] = steps[d][1][k]
            if d:
                k = steps[d][0][k]
        on = at[ends]
        clears = long if length >= NEIGHBOUR_MIN else short
        cleared = tuple(np.bitwise_or.reduce(clears[half][on[:, None], path], axis=1) | used[ends]
                        for half, used in ((0, low), (1, high)))
        value = sum(_count(cleared, digits[k], on) << k for k in range(4))
        in_word = _count((low[ends], high[ends]), stars, on)
        found.append({'at': on, 'node': node[ends], 'path': path, 'low': cleared[0], 'high': cleared[1], 'value': value,
                      'points': value * length * (1 + in_word), 'stars': _count(cleared, stars, on),
                      'rare': (lexicon.mask[node[ends]] & Lexicon.RARE) > 0})
    return found


def _pick(found, key):
    """One column of _find_words' output, every length together."""
    return np.concatenate([group[key] for group in found])


def _path_of(found, i):
    """The path of the i-th word, counting through every length."""
    for group in found:
        if i < len(group['at']):
            return tuple(group['path'][i].tolist())
        i -= len(group['at'])
    raise IndexError(i)


##### the search #####

def rank(scored, bonus, popularity):
    """What routes are compared by: the points of its words, `scored` as
    (word, points), a rare one's counted at RARE_KEEP, and the end bonus."""
    return bonus + sum(points * (RARE_KEEP if popularity.get(word, 0.0) < RARE_ZIPF else 1)
                       for word, points in scored)


class _Best:
    """The best route so far, and its rank (see rank())."""

    def __init__(self):
        self.rank = -1.0
        self.route = []


def _beam(board, lexicon, banned, width, per_value, deadline, best):
    """One run of the search from `board`: keeps `width` boards after each
    word and puts the best route it meets in `best`. False if the clock
    stopped it, which it never does before there is a route.

    A board is ranked by its route's points, plus `per_value` for each point
    of tile value still on it and STAR_WORTH for each star, less LONE_COST for
    each tile in a column with both neighbours empty, plus the end bonus once
    it has earned that. So a word is worth playing for what it scores over
    what its tiles could have scored later."""
    layer = board[None, :]
    ranks = np.zeros(1)
    # A route is (the route before, its last path), None at the start.
    routes = [None]
    for _ in range(MAX_WORDS):
        kept = []
        for start in range(0, len(layer), BATCH):
            if best.route and _clock() > deadline:
                return False
            boards = layer[start:start + BATCH]
            found = _find_words(boards, lexicon, banned)
            if not found:
                continue
            at = _pick(found, 'at')
            points = _pick(found, 'points')
            rank = ranks[start:start + BATCH][at] + np.where(_pick(found, 'rare'), points * RARE_KEEP, points)
            guess = (rank + per_value * (_VALUES[boards].sum(1, dtype=np.int32)[at] - _pick(found, 'value'))
                     + STAR_WORTH * (((boards & STAR) > 0).sum(1)[at] - _pick(found, 'stars')))
            # Each batch hands on a few times what the whole layer can keep,
            # as the ranking below also looks at the boards themselves.
            most = min(len(guess), width * 3)
            top = np.argpartition(-guess, most - 1)[:most]
            low, high = _pick(found, 'low')[top], _pick(found, 'high')[top]
            nexts = boards[at[top]]
            nexts[:, :64][(low[:, None] & _BIT[0][:64]) > 0] = 0
            nexts[:, 64:][(high[:, None] & _BIT[1][64:CELLS]) > 0] = 0
            nexts = _fall(nexts)
            heights = np.zeros((most, WIDTH + 2), np.int32)
            heights[:, 1:-1] = (nexts.reshape(-1, WIDTH, HEIGHT) > 0).sum(2)
            lone = (heights[:, 1:-1] * ((heights[:, :-2] == 0) & (heights[:, 2:] == 0))).sum(1)
            tallest = heights.max(1)
            bonus = CLEAR_BONUS * ((tallest <= LOW_ROWS).astype(np.int32) + (tallest == 0))
            total = rank[top] + bonus
            i = int(total.argmax())
            if total[i] > best.rank:
                best.rank = float(total[i])
                best.route = _unroll((routes[start + int(at[top[i]])], _path_of(found, int(top[i]))))
            guess = guess[top] + bonus - LONE_COST * lone
            for i in np.argsort(-guess)[:width].tolist():
                kept.append((float(guess[i]), float(rank[top[i]]), nexts[i].tobytes(),
                             start + int(at[top[i]]), _path_of(found, int(top[i]))))
            if len(kept) > width * 4:
                kept = _trim(kept, width)
        kept = _trim(kept, width)
        if not kept:
            break
        layer = np.frombuffer(b''.join(k[2] for k in kept), np.uint8).reshape(-1, CELLS)
        ranks = np.array([k[1] for k in kept])
        routes = [(routes[k[3]], k[4]) for k in kept]
    return True


def _trim(kept, width):
    """The best `width` of these, one for each board (the same words in
    another order leave the same board)."""
    kept.sort(key=lambda k: -k[0])
    seen, out = set(), []
    for k in kept:
        if k[2] not in seen:
            seen.add(k[2])
            out.append(k)
            if len(out) == width:
                break
    return out


def _unroll(route):
    out = []
    while route is not None:
        route, path = route
        out.append(path)
    return out[::-1]


def _replay(board, paths, lexicon, exclude):
    """A known route from `board`, each word as [row, column] cells, as tile
    paths and its rank, or None if it doesn't fit this board, list or
    `exclude`."""
    rank, route = 0.0, []
    for cells in paths:
        try:
            word, points, nxt = play(board, cells)
        except BoardError:
            return None
        node = lexicon.find(word)
        if node is None or word in exclude:
            return None
        rank += points * (RARE_KEEP if lexicon.mask[node] & Lexicon.RARE else 1)
        route.append(tuple(tile_number(board, rc) for rc in cells))
        board = nxt
    return route, rank + end_bonus(board)


def _step(board, path, popularity):
    """(a word as the page shows it, the board after it)."""
    points, cleared = score(board, path)
    word = _spell(board, path)
    zipf = popularity.get(word, 0.0)
    left = after(board, cleared)
    return {'word': word, 'path': [cell(t) for t in path], 'clears': [cell(t) for t in cleared[len(path):]],
            'points': points, 'stars': sum(1 for t in path if board[t] & STAR),
            'zipf': round(zipf, 2), 'rare': zipf < RARE_ZIPF}, left


def _biggest(board, lexicon, banned, popularity):
    """The TOP_WORDS single words worth the most now, each word once."""
    found = _find_words(board[None, :], lexicon, banned)
    if not found:
        return []
    order = np.argsort(-_pick(found, 'points'), kind='stable')
    # Where each word comes first in that order.
    _nodes, first = np.unique(_pick(found, 'node')[order], return_index=True)
    return [_step(board, _path_of(found, i), popularity)[0]
            for i in order[np.sort(first)[:TOP_WORDS]].tolist()]


def plan(board, lexicon, popularity=None, exclude=frozenset(), seconds=2.0, known=(), passes=PASSES):
    """The best-scoring route found from this board, as the page renders it.

    known  -- routes already known from this board (each a list of words as
              [row, column] cells): the result is never worse than one that
              still fits.

    status -- 'cleared': no tiles left. 'no_words': no word fits.
              'route': a route.
    route  -- the steps (see _step), each with 'after', the board after it,
              and 'top', the biggest single words there
    points -- what the route's words score; bonus -- the end bonus after them
    left   -- how many tiles stay
    top    -- the biggest single words now (see _biggest)
    """
    start = _clock()
    pop = popularity or {}
    out = {'status': 'cleared', 'route': [], 'points': 0, 'bonus': end_bonus(board),
           'left': tiles_left(board), 'top': []}
    if not out['left']:
        return out
    banned = [node for node in map(lexicon.find, exclude) if node is not None]
    banned = np.array(banned, np.int32) if banned else None
    out['top'] = _biggest(board, lexicon, banned, pop)
    if not out['top']:
        out['status'] = 'no_words'
        return out
    out['status'] = 'route'

    best = _Best()
    for paths in known:
        fits = _replay(board, paths, lexicon, exclude)
        if fits and fits[1] > best.rank:
            best.route, best.rank = fits
    # The first run has FIRST_RUN_SECONDS even with no time left: without it
    # there is little to show.
    for i, (width, per_value) in enumerate(passes):
        limit = seconds if i or best.route else max(seconds, FIRST_RUN_SECONDS)
        if not _beam(board, lexicon, banned, width, per_value, start + limit, best):
            break
        if _clock() > start + seconds:
            break

    for path in best.route:
        step, board = _step(board, path, pop)
        step['after'] = board_rows(board)
        step['top'] = _biggest(board, lexicon, banned, pop)
        out['route'].append(step)
        out['points'] += step['points']
    out['bonus'] = end_bonus(board)
    out['left'] = tiles_left(board)
    out['seconds'] = round(_clock() - start, 3)
    return out
