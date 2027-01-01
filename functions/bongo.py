"""Bongo solver engine. Pure functions over a word list, no Flask or DB.

Puzzmo's Bongo gives 25 letter tiles and one wild, and a 5x5 grid to lay them
on. The rules, from the game's own instructions and from playing words on it
(checked 2027-01-01):

- Each row holds one word of MIN_WORD to SIZE letters, starting anywhere on
  the row. The tiles side by side must spell the whole word: a loose tile
  touching it spoils it, one with a gap between does no harm.
- The bonus line runs down the grid through one square of each row it
  crosses (four rows on the eight days looked at, never the fifth). Its tiles,
  read top to bottom, can spell a bonus word of exactly that length. They
  count for it whether or not they are part of a row's word.
- Every letter has a value, new each day. A x2 or x3 square multiplies the
  value of the tile on it. The wild can be any letter and is worth 0.
- A word scores the sum of its tiles. A commonly known word, the bonus word
  too, gets COMMON_PERCENT more, each word rounded up by itself.

Not every tile has to be used. The game's list of common words is its own
(and not ours to copy), so datasets/bongo_common.txt stands in for it: right
for 178 of 188 words played on the game 2027-01-01 (datasets/BONGO_DATA.md).

plan() looks for the board with the most points, and usually proves it. The
five rows only depend on each other through the tiles they share and the
bonus word. So give every letter a price: each row then picks the word worth
the most after paying for its tiles, by itself, and the total of those picks
is a limit no real board can beat. _prices() looks for the prices that bring
that limit down the furthest. _search() then only has to try the boards whose
words fall short of their row's best pick by less than the distance between
the limit and the best board found. When none are left, that board is proven
to be the best our word list allows.
"""

import time

import numpy as np

SIZE = 5
CELLS = SIZE * SIZE
MIN_WORD = 3
# Letter tiles a full tray holds, beside the wild.
TILES = 25
# The most letter tiles a tray sent here may hold.
MAX_TILES = 30
MAX_VALUE = 200
# The bonus line's shortest and longest: it has to be able to hold a word.
MIN_LINE = 3
MULTIPLIERS = (1, 2, 3)
COMMON_PERCENT = 30
# Does a x2 or x3 square under the bonus line count for the bonus word too?
# The instructions say such a square multiplies "the value of the tile placed
# on" it, so yes, but no board with one could be played to check (2027-01-01).
BONUS_TAKES_MULTIPLIERS = True

# A word under this Zipf (data.word_pop), or with none, is tagged rare, as on
# /spelltower, unless it's taken as commonly known.
RARE_ZIPF = 2.0

NO_LETTER = 255    # padding after a word's last letter


class BoardError(ValueError):
    """A board that can't be used as sent: the route makes it a 400."""


# The plan's clock: a name of this module's own, so tests can drive it.
_clock = time.monotonic


##### boards #####

class Board:
    """counts, values -- tiles of each letter and what one is worth, A to Z.
    mult -- SIZE x SIZE multipliers. line -- the bonus line's column in each
    row, -1 where it doesn't go."""

    __slots__ = ('counts', 'values', 'mult', 'line')

    def __init__(self, counts, values, mult, line):
        self.counts, self.values, self.mult, self.line = counts, values, mult, line

    def line_rows(self):
        return [r for r in range(SIZE) if self.line[r] >= 0]


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def parse_board(data):
    """The board as sent: {'tiles': {'A': [how many, value], ...}, 'grid':
    SIZE strings of SIZE digits (1, 2 or 3), 'line': the bonus line's column
    (0 to 4) for each row, -1 for a row it doesn't cross}. Or BoardError."""
    if not isinstance(data, dict):
        raise BoardError('a board needs its tiles, its grid and its bonus line')
    tiles, grid, line = data.get('tiles'), data.get('grid'), data.get('line')
    if not isinstance(tiles, dict) or not tiles or len(tiles) > 26:
        raise BoardError('tiles must give how many of each letter and its value')
    counts, values = np.zeros(26, np.int32), np.zeros(26, np.int32)
    for letter, pair in tiles.items():
        if len(letter) != 1 or not 'A' <= letter <= 'Z':
            raise BoardError('tiles must be letters A to Z')
        if (not isinstance(pair, (list, tuple)) or len(pair) != 2 or not all(_whole(n) for n in pair)
                or not 1 <= pair[0] <= MAX_TILES or not 1 <= pair[1] <= MAX_VALUE):
            raise BoardError(f'{letter} needs how many there are and a value from 1 to {MAX_VALUE}')
        counts[ord(letter) - 65], values[ord(letter) - 65] = pair
    if counts.sum() > MAX_TILES:
        raise BoardError(f'a tray has {TILES} letters')
    allowed = {str(m) for m in MULTIPLIERS}
    if (not isinstance(grid, (list, tuple)) or len(grid) != SIZE
            or not all(isinstance(row, str) and len(row) == SIZE and set(row) <= allowed for row in grid)):
        raise BoardError(f'the grid needs {SIZE} rows of {SIZE} squares, each 1, 2 or 3')
    if (not isinstance(line, (list, tuple)) or len(line) != SIZE
            or not all(_whole(c) and -1 <= c < SIZE for c in line)):
        raise BoardError('the bonus line needs a column for each row')
    rows = [r for r in range(SIZE) if line[r] >= 0]
    if rows and (len(rows) < MIN_LINE or rows[-1] - rows[0] + 1 != len(rows)):
        raise BoardError(f'the bonus line crosses {MIN_LINE} or more rows in a row, one square in each')
    return Board(counts, values, np.array([[int(ch) for ch in row] for row in grid], np.int32), tuple(line))


def board_data(board):
    """The board as parse_board takes it."""
    return {'tiles': {chr(65 + i): [int(board.counts[i]), int(board.values[i])] for i in range(26) if board.counts[i]},
            'grid': [''.join(str(m) for m in row) for row in board.mult.tolist()], 'line': list(board.line)}


def board_text(board):
    """The board as one string, the same for the same board however it was
    typed: 'A1x5 D1x30 .../11112/11111/.../33340', the letters in order (how
    many x value), then the grid's rows, then the line's column in each row
    from 1, 0 where it doesn't go."""
    data = board_data(board)
    tiles = ' '.join(f'{ch}{n}x{v}' for ch, (n, v) in sorted(data['tiles'].items()))
    return '/'.join([tiles] + data['grid'] + [''.join(str(c + 1) for c in board.line)])


def text_board(text):
    """board_text's string back as a board, or BoardError."""
    parts = text.split('/') if isinstance(text, str) else []
    if len(parts) != SIZE + 2 or len(parts[-1]) != SIZE or not (parts[-1].isascii() and parts[-1].isdigit()):
        raise BoardError('not a board')
    tiles = {}
    for piece in parts[0].split(' '):
        many, x, value = piece[1:].partition('x')
        if not x or not all(n.isascii() and n.isdigit() and len(n) <= 3 for n in (many, value)) or piece[0] in tiles:
            raise BoardError('not a board')
        tiles[piece[0]] = [int(many), int(value)]
    return parse_board({'tiles': tiles, 'grid': parts[1:-1], 'line': [int(c) - 1 for c in parts[-1]]})


def is_full(board):
    """A whole day's board: all its letter tiles, its multipliers and its
    bonus line."""
    return bool(board.counts.sum() == TILES and (board.mult > 1).any() and board.line_rows())


##### the word list #####

def load_common(path):
    """The words taken as commonly known (datasets/bongo_common.txt): one a
    line, after a line starting with #."""
    with open(path, encoding='ascii') as fh:
        return frozenset(line.strip() for line in fh if not line.startswith('#'))


class Lexicon:
    """The words a row can hold, as arrays: about 0.2 MB. letters: each
    word's letters (0 to 25), NO_LETTER after its last. common: is it one the
    game calls commonly known?"""

    __slots__ = ('words', 'letters', 'length', 'common')

    def __init__(self, words, common=frozenset()):
        kept = sorted({w for w in words if isinstance(w, str) and MIN_WORD <= len(w) <= SIZE
                       and w.isascii() and w.isalpha() and w.islower()})
        self.words = np.array(kept, f'S{SIZE}')
        raw = self.words.view(np.uint8).reshape(len(kept), SIZE) if kept else np.zeros((0, SIZE), np.uint8)
        self.letters = np.where(raw > 0, raw - 97, NO_LETTER).astype(np.uint8)
        self.length = (raw > 0).sum(1).astype(np.int8)
        self.common = np.fromiter((w in common for w in kept), bool, len(kept))

    def __len__(self):
        return len(self.words)

    def __contains__(self, word):
        if not isinstance(word, str) or not word.isascii() or len(word) > SIZE:
            return False
        at = np.searchsorted(self.words, word.encode())
        return bool(at < len(self.words) and self.words[at] == word.encode())

    def word(self, i):
        return self.words[i].decode()

    def marked(self, marks):
        """The same list with these words common or not: {word: bool}."""
        other = object.__new__(Lexicon)
        other.words, other.letters, other.length = self.words, self.letters, self.length
        other.common = self.common.copy()
        for word, is_common in marks.items():
            if word in self:
                other.common[np.searchsorted(self.words, word.encode())] = is_common
        return other


##### what can go on a row #####

def _boosted(base, is_common):
    """Points with the common word's bonus, rounded up as the game does."""
    return np.where(is_common, -(-base * (100 + COMMON_PERCENT) // 100), base)


class _Tray:
    """The board's kinds of tile, numbered: its letters from 0 (`letters`, A
    to Z order), then the wild (`wild`), then BLANK for no tile. supply -- how
    many of each. number -- a letter's number by its place in the alphabet,
    ABSENT for one the tray hasn't got, `blank` past a word's end."""

    ABSENT = 99
    __slots__ = ('letters', 'wild', 'blank', 'supply', 'number')

    def __init__(self, board):
        self.letters = np.flatnonzero(board.counts)
        self.wild = len(self.letters)
        self.blank = self.wild + 1
        self.supply = np.append(board.counts[self.letters], 1).astype(np.int8)
        self.number = np.full(NO_LETTER + 1, self.ABSENT, np.uint8)
        self.number[self.letters] = np.arange(self.wild)
        self.number[NO_LETTER] = self.blank

    def count(self, took):
        """Tile numbers (N x SIZE) as how many of each (N x supply)."""
        out = np.zeros((len(took), self.blank + 1), np.int8)
        every = np.arange(len(took))
        for k in range(SIZE):
            out[every, took[:, k]] += 1
        return out[:, :self.blank]


def _key(took):
    """A number for the tiles taken (tile numbers in order, N x SIZE), the
    same for the same tiles. At most 27 kinds and a blank: under 28 ** 5."""
    key = np.zeros(len(took), np.int32)
    for k in range(SIZE):
        key = key * 28 + took[:, k]
    return key


class _Spellings:
    """The ways to spell each word from the tray: with no wild, or with the
    wild as one of its letters. word -- its number in the list, wild -- which
    letter the wild is (-1 for none), took -- the numbers of the tiles it
    takes, in order, blanks last."""

    __slots__ = ('word', 'wild', 'took')

    def __init__(self, lexicon, tray, banned):
        tiles = tray.number[lexicon.letters]
        absent = tiles == _Tray.ABSENT
        use = tray.count(np.where(absent, tray.blank, tiles))[:, :tray.wild]
        over = use > tray.supply[:-1]
        # How many of its letters the tray is short of: the wild can be one.
        short = absent.sum(1) + np.where(over, use - tray.supply[:-1], 0).sum(1)
        short[banned] = SIZE
        every = np.arange(len(tiles))
        words, wilds, tooks = [np.flatnonzero(short == 0)], [], []
        wilds.append(np.full(len(words[0]), -1, np.int8))
        tooks.append(tiles[words[0]])
        for p in range(SIZE):
            # One letter short: the wild has to be a letter it's short of.
            lacks = absent[:, p] | over[every, np.minimum(tiles[:, p], tray.wild - 1)]
            at = np.flatnonzero((tiles[:, p] != tray.blank) & ((short == 0) | ((short == 1) & lacks)))
            took = tiles[at]
            took[:, p] = tray.wild
            words.append(at)
            wilds.append(np.full(len(at), p, np.int8))
            tooks.append(took)
        self.word = np.concatenate(words).astype(np.int32)
        self.wild = np.concatenate(wilds)
        self.took = np.sort(np.concatenate(tooks), axis=1)


class _Row:
    """Everything that can go on one row, sorted by what it puts on the bonus
    line (its kind): a letter, plus 26 if that is the wild, or NOTHING.

    word (-1 for none), start, wild, loose -- a tile by itself on the line's
    square, beside a gap (its letter, plus 26 for the wild, or -1). points --
    what the word scores. took -- its tiles' numbers (_Tray). kinds, first,
    last -- the kinds there are, and where each starts and ends.

    Of the choices that put the same thing on the line and take the same
    tiles, only the one worth the most is kept. With the wild that drops most
    of them (FAN, TAN and CAN all take an A, an N and the wild)."""

    NOTHING = 52
    __slots__ = ('word', 'start', 'wild', 'loose', 'points', 'took', 'kinds', 'first', 'last')

    def __init__(self, board, r, lexicon, tray, spellings):
        line, mult = board.line[r], board.mult[r]
        value = np.zeros(NO_LETTER + 1, np.int32)          # 0 past a word's end
        value[:26] = board.values
        parts = []
        for start in range(SIZE - MIN_WORD + 1):
            at = np.flatnonzero(lexicon.length[spellings.word] <= SIZE - start)
            word, wild = spellings.word[at], spellings.wild[at]
            points = np.zeros(len(at), np.int32)
            kind = np.full(len(at), self.NOTHING, np.uint8)
            for p in range(SIZE - start):
                letter = lexicon.letters[word, p]
                points += value[letter] * mult[start + p] * (wild != p)
                if start + p == line:
                    there = letter != NO_LETTER
                    kind[there] = letter[there] + 26 * (wild[there] == p)
            points = _boosted(points, lexicon.common[word])
            took = spellings.took[at]
            parts.append(self._best_of(word, start, wild, -1, points, took, kind))
            if line < 0:
                continue
            # A three-letter word at one end leaves a gap and then a square
            # at the other: a tile by itself there can be on the line.
            clear = np.flatnonzero(start + lexicon.length[word] < line) if line > start else (
                np.arange(len(at)) if line < start - 1 else [])
            if not len(clear):
                continue
            used = tray.count(took[clear])
            for k in range(tray.blank):
                some = clear[used[:, k] < tray.supply[k]]
                more = took[some]
                more[:, MIN_WORD] = k
                more.sort(axis=1)
                # A wild by itself can be any letter.
                for what in (range(26, 52) if k == tray.wild else [int(tray.letters[k])]):
                    parts.append(self._best_of(word[some], start, wild[some], what, points[some], more,
                                               np.full(len(some), what, np.uint8)))
        # No word at all, with or without a tile on the line.
        for what in [self.NOTHING] + (tray.letters.tolist() + list(range(26, 52)) if line >= 0 else []):
            took = np.full((1, SIZE), tray.blank, np.uint8)
            if what != self.NOTHING:
                took[0, 0] = tray.wild if what >= 26 else tray.number[what]
            parts.append(self._best_of(np.array([-1]), 0, np.array([-1]), -1 if what == self.NOTHING else what,
                                       np.zeros(1, np.int32), took, np.array([what], np.uint8)))
        *columns, kind = [np.concatenate(c) for c in zip(*parts)]
        del parts
        keep = self._order(kind, columns[4], columns[5])
        (self.word, self.start, self.wild, self.loose, self.points, self.took) = [c[keep] for c in columns]
        self.kinds, self.first = np.unique(kind[keep], return_index=True)
        self.last = np.append(self.first[1:], len(keep))

    @classmethod
    def _best_of(cls, word, start, wild, loose, points, took, kind):
        """These choices as columns, one for each kind and set of tiles."""
        keep = cls._order(kind, points, took)
        n = len(keep)
        return (word[keep].astype(np.int32), np.full(n, start, np.int8), wild[keep].astype(np.int8),
                np.full(n, loose, np.int8), points[keep].astype(np.int32), took[keep], kind[keep])

    @staticmethod
    def _order(kind, points, took):
        """Where the best choice for each kind and set of tiles is, in order
        of kind."""
        same = kind.astype(np.int64) * 28 ** SIZE + _key(took)
        order = np.argsort(same * 2 ** 14 - points, kind='stable')
        same = same[order]
        new = np.ones(len(order), bool)
        new[1:] = same[1:] != same[:-1]
        return order[new]

    def __len__(self):
        return len(self.points)


class _Bonus:
    """Every bonus word the tray can spell, and none at all (the first):
    word, wild, points, and for each row of the line the kind (_Row) it
    needs there, -1 for any."""

    __slots__ = ('word', 'wild', 'points', 'kinds')

    def __init__(self, board, lexicon, spellings):
        rows = board.line_rows()
        at = np.flatnonzero(lexicon.length[spellings.word] == len(rows)) if rows else np.zeros(0, np.int64)
        word, wild = spellings.word[at], spellings.wild[at]
        letters = lexicon.letters[word][:, :len(rows)].astype(np.int32)
        is_wild = wild[:, None] == np.arange(len(rows))
        mult = np.array([board.mult[r][board.line[r]] if BONUS_TAKES_MULTIPLIERS else 1 for r in rows], np.int32)
        base = (np.where(is_wild, 0, board.values[letters]) * mult).sum(1) if rows else np.zeros(0, np.int32)
        points = _boosted(base, lexicon.common[word])
        self.word = np.append(-1, word)
        self.wild = np.append(-1, wild)
        self.points = np.append(0, points)
        self.kinds = np.vstack([np.full((1, len(rows)), -1), letters + 26 * is_wild]).astype(np.int16)


##### the search #####

class _Problem:
    """One board's choices: a _Row each, the bonus words, and the tray."""

    def __init__(self, board, lexicon, banned):
        self.board, self.lexicon, self.tray = board, lexicon, _Tray(board)
        spellings = _Spellings(lexicon, self.tray, banned)
        self.rows = [_Row(board, r, lexicon, self.tray, spellings) for r in range(SIZE)]
        self.bonus = _Bonus(board, lexicon, spellings)
        self.line = board.line_rows()

    def weigh(self, prices):
        """What everything is worth at these prices. (limit, tops, net, best):
        limit -- no board scores more than this. tops -- each bonus word's
        points plus the best its rows can do for it. net -- each row's
        choices after paying for their tiles. best -- each row's best, by
        kind, with the best of all in the last place (kind -1)."""
        net, best = [], []
        price = np.append(prices, 0).astype(np.float32)          # the last for no tile
        for row in self.rows:
            left = row.points.astype(np.float32)
            for k in range(SIZE):
                left -= price[row.took[:, k]]
            by_kind = np.full(_Row.NOTHING + 2, -np.inf)
            by_kind[row.kinds] = np.maximum.reduceat(left, row.first)
            by_kind[-1] = by_kind.max()
            net.append(left)
            best.append(by_kind)
        tops = self.bonus.points.astype(np.float64)
        for k, r in enumerate(self.line):
            tops += best[r][self.bonus.kinds[:, k]]
        base = float(self.tray.supply @ prices) + sum(best[r][-1] for r in range(SIZE) if r not in self.line)
        tops += base
        return float(tops.max()), tops, net, best

    def need(self, v, r):
        """The kind bonus word v needs on row r, -1 for any."""
        return int(self.bonus.kinds[v, self.line.index(r)]) if r in self.line else -1

    def choices(self, r, kind):
        """Row r's choices of a kind (-1 for all), as (first, last)."""
        row = self.rows[r]
        if kind < 0:
            return 0, len(row)
        i = int(np.searchsorted(row.kinds, kind))
        if i == len(row.kinds) or row.kinds[i] != kind:
            return 0, 0
        return int(row.first[i]), int(row.last[i])


class _Best:
    """The best board so far: its points, the bonus word and each row's choice."""

    def __init__(self):
        self.points, self.bonus, self.picks = -1, 0, None


def _fill(problem, v, weighed, short, best, deadline, keep=None):
    """Try the boards with bonus word v, a row at a time, and put the best in
    `best`. Only choices that, all together, fall short of the limit for v by
    less than `short` are followed. False if something was left out: the
    clock, or `keep`, the most part-filled boards kept after each row."""
    _limit, _tops, net, tops_by_kind = weighed
    lists = []
    for r in range(SIZE):
        kind = problem.need(v, r)
        first, last = problem.choices(r, kind)
        behind = tops_by_kind[r][kind] - net[r][first:last]
        near = np.flatnonzero(behind < short)
        if not len(near):
            return True
        near = near[np.argsort(behind[near], kind='stable')]
        lists.append((r, near + first, behind[near]))
    # The row with the fewest choices first: fewer boards to carry along.
    lists.sort(key=lambda entry: len(entry[1]))
    whole = True
    left = problem.tray.supply[None, :]
    behind, points = np.zeros(1), np.zeros(1, np.int32)
    picks = np.zeros((1, 0), np.int32)
    for r, at, cost in lists:
        row = problem.rows[r]
        use, score = problem.tray.count(row.took[at]), row.points[at]
        out = []
        size = 0
        # A block at a time, so that a wide row times many boards never makes
        # one huge array.
        most = int(np.searchsorted(cost, short - behind.min()))
        block = max(1, FILL_PAIRS // max(most, 1))
        for start in range(0, len(left) if most else 0, block):
            if _clock() > deadline:
                return False
            i, j = np.nonzero(behind[start:start + block, None] + cost[None, :most] < short)
            i += start
            fits = np.flatnonzero((use[j] <= left[i]).all(1))
            i, j = i[fits].astype(np.int32), j[fits].astype(np.int32)
            if len(i):
                out.append((i, j))
                size += len(i)
                if size > MAX_PART:
                    whole = False
                    break
        if not out:
            return whole
        i, j = np.concatenate([o[0] for o in out]), np.concatenate([o[1] for o in out])
        cost_now = behind[i] + cost[j]
        if keep and len(i) > keep:
            top = np.argpartition(cost_now, keep)[:keep]
            i, j, cost_now = i[top], j[top], cost_now[top]
            whole = False
        left, behind, points = left[i] - use[j], cost_now, points[i] + score[j]
        picks = np.column_stack([picks[i], at[j]])
    k = int(points.argmax())
    total = int(points[k]) + int(problem.bonus.points[v])
    if total > best.points:
        best.points, best.bonus = total, v
        best.picks = {lists[n][0]: int(picks[k, n]) for n in range(SIZE)}
    return whole


# The most pairs of a part-filled board and a choice for its next row looked
# at together, and the most part-filled boards kept for one bonus word (past
# that the board isn't proven). They bound the memory.
FILL_PAIRS = 40000
MAX_PART = 40000
# The quick look for a good board: this many bonus words, this many
# part-filled boards after each row.
QUICK_WORDS = 24
QUICK_KEEP = 400
PRICE_ROUNDS = 220


def _quick(problem, weighed, best, deadline, words=QUICK_WORDS):
    """Good boards fast, for the search to beat: the likeliest bonus words,
    each filled keeping only the most promising part-filled boards."""
    limit, tops, _net, _best = weighed
    for v in np.argsort(-tops, kind='stable')[:words].tolist():
        if tops[v] <= best.points:
            break
        _fill(problem, v, weighed, QUICK_SHORT * limit, best, deadline, QUICK_KEEP)


# How far behind the limit the quick look follows a board, as a share of it.
QUICK_SHORT = 0.12


def _plain(problem, best):
    """The plainest board: row by row, the word worth the most with the tiles
    left. For when the clock ran out before anything better turned up. Finds
    a board whenever any word fits."""
    left, picks, points = problem.tray.supply, {}, 0
    for r, row in enumerate(problem.rows):
        for start in range(0, len(row), FILL_PAIRS):
            use = problem.tray.count(row.took[start:start + FILL_PAIRS])
            score = np.where((use <= left).all(1), row.points[start:start + FILL_PAIRS], -1)
            k = int(score.argmax())
            if r not in picks or score[k] > picks[r][0]:
                picks[r] = int(score[k]), start + k, use[k]
        left = left - picks[r][2]
        points += picks[r][0]
    best.points, best.bonus, best.picks = points, 0, {r: pick[1] for r, pick in picks.items()}


def _prices(problem, best, deadline):
    """The prices found with the lowest limit, as weigh() has them. Each round
    raises the price of the tiles the best picks use too many of and lowers
    the ones left over, by less and less (a subgradient method)."""
    values, tray = problem.board.values, problem.tray
    prices = np.append(values[tray.letters], values.max()) * 1.2
    lowest = None
    step, since = 1.0, 0
    for n in range(PRICE_ROUNDS):
        weighed = problem.weigh(prices)
        limit, tops, net, by_kind = weighed
        if lowest is None or limit < lowest[0] - 1e-6:
            lowest, kept, since = weighed, prices, 0
        else:
            since += 1
            if since >= 12:
                step, since, prices = step * 0.6, 0, kept
                continue
        if n in (40, 120):
            _quick(problem, lowest, best, deadline, 6)
        v = int(tops.argmax())
        over = -tray.supply.astype(np.float64)
        for r in range(SIZE):
            first, last = problem.choices(r, problem.need(v, r))
            over += tray.count(problem.rows[r].took[first + int(net[r][first:last].argmax())][None])[0]
        size = float(over @ over)
        goal = max(best.points, 0.97 * lowest[0])
        if not size or limit - goal < 0.5 or step < 0.01 or _clock() > deadline:
            break
        prices = np.maximum(prices + step * (limit - goal) / size * over, 0)
    return lowest


# More than the sums at 32 bits can be out by.
ROUNDING = 0.02


def _search(problem, weighed, best, deadline):
    """Every board that could still beat `best`, the likeliest bonus words
    first. True if none was left out, so `best` is proven."""
    whole = True
    tops = weighed[1]
    for v in np.argsort(-tops, kind='stable').tolist():
        # Points are whole numbers: a limit under best + 1 can't beat it.
        short = tops[v] - best.points - 1 + ROUNDING
        if short <= 0:
            return whole
        if _clock() > deadline:
            return False
        whole = _fill(problem, v, weighed, short, best, deadline) and whole
    return whole


##### the answer #####

def _word_entry(lexicon, i, points, popularity):
    word = lexicon.word(i)
    zipf, common = popularity.get(word, 0.0), bool(lexicon.common[i])
    return {'word': word, 'points': int(points), 'common': common,
            'zipf': round(zipf, 2), 'rare': zipf < RARE_ZIPF and not common}


def _answer(problem, best, popularity):
    """The best board as the page shows it: 'rows', a dict for each row's word
    or None, 'bonus', one for the bonus word or None, 'grid', the letters
    row by row ('.' for an empty square, a small letter for the wild), and
    'left', the tiles not used."""
    board, lexicon = problem.board, problem.lexicon
    grid = [['.'] * SIZE for _ in range(SIZE)]
    rows = []
    for r in range(SIZE):
        row, i = problem.rows[r], best.picks[r]
        entry = None
        if row.word[i] >= 0:
            entry = _word_entry(lexicon, int(row.word[i]), row.points[i], popularity)
            entry['start'] = int(row.start[i])
            for p, ch in enumerate(entry['word']):
                grid[r][entry['start'] + p] = ch if p == row.wild[i] else ch.upper()
        loose = int(row.loose[i])
        if loose >= 0:
            grid[r][board.line[r]] = chr(97 + loose - 26) if loose >= 26 else chr(65 + loose)
        rows.append(entry)
    bonus = None
    if best.bonus:
        bonus = _word_entry(lexicon, int(problem.bonus.word[best.bonus]), problem.bonus.points[best.bonus], popularity)
    used = ''.join(ch for row in grid for ch in row)
    left = ''.join(chr(65 + c) * (int(board.counts[c]) - used.count(chr(65 + c))) for c in range(26))
    return {'rows': rows, 'bonus': bonus, 'grid': [''.join(row) for row in grid],
            'left': left + ('*' if not any(ch.islower() for ch in used) else '')}


def plan(board, lexicon, popularity=None, exclude=frozenset(), marks=None, seconds=2.5):
    """The best board found for this tray, as the page renders it.

    exclude -- words the game refused
    marks   -- {word: bool}: words the game did, or didn't, call commonly
               known, over the list's own guess

    status -- 'best': proven, no board our list allows scores more. 'found':
              the best found in the time. 'no_words': no word fits.
    points -- all its words together; limit -- no board can score more
    rows, bonus, grid, left -- see _answer
    """
    start = _clock()
    deadline = start + seconds
    banned = [int(i) for i in np.flatnonzero(np.isin(lexicon.words, [w.encode() for w in exclude]))] if exclude else []
    if marks:
        lexicon = lexicon.marked(marks)
    problem = _Problem(board, lexicon, banned)
    best = _Best()
    weighed = _prices(problem, best, start + seconds * 0.5)
    # However little time is left, there's always a board to show.
    _quick(problem, weighed, best, max(deadline, _clock() + 0.5))
    if best.points <= 0:
        _plain(problem, best)
    proven = _search(problem, weighed, best, deadline)
    if best.points <= 0:
        left = ''.join(chr(65 + c) * int(n) for c, n in enumerate(board.counts)) + '*'
        return {'status': 'no_words', 'points': 0, 'limit': 0, 'rows': [None] * SIZE, 'bonus': None,
                'grid': ['.' * SIZE] * SIZE, 'left': left}
    out = {'status': 'best' if proven else 'found', 'points': best.points,
           'limit': best.points if proven else int(weighed[0] + ROUNDING)}
    out.update(_answer(problem, best, popularity or {}))
    out['seconds'] = round(_clock() - start, 3)
    return out
