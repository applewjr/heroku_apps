"""The Waffle solver: the six words behind a board's colors, and the fewest
swaps that put them in place.

Waffle is a 5x5 grid with four squares left out, at rows and columns 2 and
4: 21 tiles, three five-letter words across (rows 1, 3, 5) and three down
(columns 1, 3, 5). The tiles start scrambled and colored. Green is the right
letter in the right square. Yellow means the letter belongs somewhere else
in the tile's word, or, for the nine tiles where two words cross, in either
of its two words. Grey means it doesn't. Repeated letters count as in
Wordle: greens first, then yellows up to the number still needed. The player
swaps any two tiles, 15 swaps at most, and every daily board can be solved
in exactly 10.

Tiles are numbered in reading order: row 1 is 0-4, row 2 is 5-7 (columns 1,
3 and 5), row 3 is 8-12, row 4 is 13-15, row 5 is 16-20. A board is its 21
letters and its 21 colors, 'g' green, 'y' yellow and 'x' grey.

Which grids fit. The game doesn't say exactly how it colors repeated
letters (in what order, and whether a yellow where two words cross uses up
a letter in one word or in both), so the solver keeps every grid these rules
allow, which hold however it does it. need(W, L) is how many of word W's
tiles should hold L and don't yet (aren't green):
  (a) a green tile's letter is the answer's there; any other tile's isn't.
  (b) the answer uses the board's 21 letters, no more and no fewer.
  (c) need(W, L) is at least the number of yellow L tiles that are in W
      only.
  (d) a grey L tile: need(W, L) is at most the number of other yellow L
      tiles in W, in each word the tile is in.
  (e) a yellow L tile where two words cross: one of the two still needs L.
(a), (c) and (d) are about one word each, so they choose each word's
candidates before the search; (b) and (e) are checked as it fills the grid.

The search fills one word at a time, always the one with the fewest
candidates left given the letters already placed where words cross, and
drops a word that needs a letter the board has run out of. Real boards take
a few hundred steps. It stops at SEARCH_SECONDS, SEARCH_NODES or GRIDS_MAX
grids found, which is almost always a color typed wrong: 'too_many'.

Ranking, when more than one grid fits: grids the board can reach in at most
10 swaps; then grids for which one of three likely coloring rules (VARIANTS)
gives exactly the colors typed; then exactly 10 swaps, as a starting board
needs; then the commonest words (the least common of the six, then all six).
A board from the page's offer is a known starting board, so for it exactly
10 swaps comes first.

The fewest swaps. Think of each tile that isn't green as an arrow from the
letter its square needs to the letter it holds. Following the arrows gives
closed loops, and a loop of k tiles takes k-1 swaps (each turns a tile
green, the last turns two). So the fewest swaps is (tiles not green - the
most loops the arrows split into). With repeated letters there are many
ways to split them. A loop of two (a->b with b->a) can always be taken
first without losing anything; what's left is searched exactly, remembering
what each leftover set of arrows is worth.
"""

import time
from collections import Counter
from datetime import date, timedelta

import numpy as np
import pytz

SIZE = 21
# Each word's tiles, in order: across top, middle, bottom; down left,
# middle, right. Every word's crossing tiles are its letters 1, 3 and 5.
WORDS = ((0, 1, 2, 3, 4), (8, 9, 10, 11, 12), (16, 17, 18, 19, 20),
         (0, 5, 8, 13, 16), (2, 6, 10, 14, 18), (4, 7, 12, 15, 20))
WORD_NAMES = ('Across, top', 'Across, middle', 'Across, bottom', 'Down, left', 'Down, middle', 'Down, right')
CROSS_LETTERS = (0, 2, 4)
# The words each tile is in: across first.
TILE_WORDS = tuple(tuple(w for w, tiles in enumerate(WORDS) if i in tiles) for i in range(SIZE))
CROSSINGS = frozenset(i for i in range(SIZE) if len(TILE_WORDS[i]) == 2)
# Each tile's (row, column), from 0.
SQUARES = tuple((r, c) for r in range(5) for c in range(5) if not (r % 2 and c % 2))

GREEN, YELLOW, GREY = 'g', 'y', 'x'
COLORS = GREEN + YELLOW + GREY
# The game's numbers: the fewest swaps of every daily board, and the swaps
# a player has.
START_SWAPS = 10
MAX_SWAPS = 15

# Waffle numbers its daily puzzles from this day: No. 1 on 2022-01-22, so
# 2026-12-20 is No. 1794.
PUZZLE_ZERO = date(2022, 1, 22)

# A search stops after this long, this many steps or this many grids:
# 'too_many'. Real boards take a few hundred steps.
SEARCH_SECONDS = 2.0
SEARCH_NODES = 500000
GRIDS_MAX = 100
# Grids sent to the page, best first: the rest are behind "Didn't match".
GRIDS_SHOWN = 5

# Three ways the game might color repeated letters (color_board). Used to
# rank grids and in tests, never to drop one.
VARIANTS = ('per_word', 'reading', 'loose')

# A word's list: the main five-letter list, or the rest (ENABLE, NEWER_WORDS).
MAIN, EXTRA = 0, 1

# Words neither list has, newer or informal (popup, wikis), each with its
# popularity (wordfreq's Zipf value, CC BY-SA 4.0). They come from SCOWL size
# 60, the list behind /weaver, with the crude ones left out. Copyright
# 2000-2018 by Kevin Atkinson; the notice in full is in
# datasets/licenses/SCOWL-Copyright.txt.
NEWER_WORDS = {word: float(zipf) for word, zipf in (pair.split(':') for pair in """
    anons:1.98 baccy:1.64 berks:2.74 bevvy:1.59 blags:0 bonce:1.56 certs:2.22 chocs:1.58 ciaos:0 coley:2.4
    copay:2 dobro:2.02 emoji:3.23 faffs:0 fayer:1.19 frack:2.44 gites:1.04 gunge:1.88 gungy:0 innit:2.74
    intel:4.07 korma:1.91 lilos:0 logon:2.37 lovey:2.75 lurgy:1.3 manky:1.89 muzak:2.06 niffy:0 nimby:2.07
    pacey:2.41 paleo:3.24 parky:1.68 phish:2.71 pitta:2.42 popup:2.78 pwned:1.91 pzazz:0 ragga:1.88 regex:2.18
    rejig:1.52 reorg:1.6 resat:0 resit:1.89 sames:1.66 samey:1.76 sangs:1.37 spams:2.32 swizz:2.27 taser:3.15
    thees:1.47 titch:1.78 twerk:2.54 vaped:1.56 veges:1.56 wadge:1.05 wikis:2.38 yeahs:2.12 yonks:1.67
""".split())}


class BoardError(ValueError):
    """A board that can't be: wrong length, a character that isn't a
    letter or a color code."""


class SearchLimit(Exception):
    """A search stopped at its time, step or grid cap."""


##### boards #####

def parse_board(letters, colors):
    """(letters, colors) checked and normalized: 21 letters A-Z in reading
    order, and 21 colors from 'g', 'y', 'x'. Raises BoardError."""
    if not isinstance(letters, str) or not isinstance(colors, str):
        raise BoardError('letters and colors must be text')
    letters = letters.strip().upper()
    colors = colors.strip().lower()
    if len(letters) != SIZE or not all('A' <= ch <= 'Z' for ch in letters):
        raise BoardError('letters must be %d letters A-Z' % SIZE)
    if len(colors) != SIZE or not set(colors) <= set(COLORS):
        raise BoardError('colors must be %d of g, y and x' % SIZE)
    return letters, colors


def board_key(letters, colors):
    """A board as one 42-character string: its letters, then its colors."""
    return letters + colors


def split_key(key):
    """(letters, colors) from board_key's string. Raises BoardError."""
    if not isinstance(key, str) or len(key) != 2 * SIZE:
        raise BoardError('a board is %d characters' % (2 * SIZE))
    return parse_board(key[:SIZE], key[SIZE:])


def words_of(grid):
    """The six words of a 21-letter grid, across first."""
    return [''.join(grid[t] for t in tiles) for tiles in WORDS]


def apply_swap(board, i, j):
    """The board's letters after swapping tiles i and j."""
    cells = list(board)
    cells[i], cells[j] = cells[j], cells[i]
    return ''.join(cells)


def puzzle_number(day):
    """Waffle's number for its daily puzzle on `day`."""
    return (day - PUZZLE_ZERO).days + 1


##### colors #####

def _needs(board, grid, greens):
    """need(W, L) for each word: Counters of the answer's letters on the
    word's tiles that aren't green."""
    return [Counter(grid[t] for t in tiles if not greens[t]) for tiles in WORDS]


def color_board(board, grid, variant='per_word'):
    """The colors a board would show if `grid` were the answer, under one
    of VARIANTS (the game doesn't say which; see the module docstring):

    per_word -- each word colors its own tiles, Wordle-style, in order;
                a tile is yellow if either of its words made it yellow.
    reading  -- one pass in reading order: a tile takes a letter its
                across word still needs, else its down word's.
    loose    -- a tile in one word as per_word; a crossing tile is yellow
                if either word needs its letter at all, using none up."""
    greens = [b == g for b, g in zip(board, grid)]
    needs = _needs(board, grid, greens)
    yellow = set()
    if variant == 'per_word':
        for w, tiles in enumerate(WORDS):
            left = Counter(needs[w])
            for t in tiles:
                if not greens[t] and left[board[t]] > 0:
                    left[board[t]] -= 1
                    yellow.add(t)
    elif variant == 'reading':
        left = [Counter(n) for n in needs]
        for t in range(SIZE):
            if greens[t]:
                continue
            for w in TILE_WORDS[t]:
                if left[w][board[t]] > 0:
                    left[w][board[t]] -= 1
                    yellow.add(t)
                    break
    elif variant == 'loose':
        for w, tiles in enumerate(WORDS):
            left = Counter(needs[w])
            for t in tiles:
                if not greens[t] and t not in CROSSINGS and left[board[t]] > 0:
                    left[board[t]] -= 1
                    yellow.add(t)
        for t in CROSSINGS:
            if not greens[t] and any(needs[w][board[t]] > 0 for w in TILE_WORDS[t]):
                yellow.add(t)
    else:
        raise ValueError('unknown variant %r' % variant)
    return ''.join(GREEN if greens[t] else YELLOW if t in yellow else GREY for t in range(SIZE))


def _word_limits(board, colors):
    """For each word, rules (c) and (d) as limits on need(W, L):
    ({L: at least}, {L: at most})."""
    limits = []
    for tiles in WORDS:
        low, high = Counter(), {}
        yellows = Counter(board[t] for t in tiles if colors[t] == YELLOW)
        for t in tiles:
            if colors[t] == YELLOW and t not in CROSSINGS:
                low[board[t]] += 1
            elif colors[t] == GREY:
                high[board[t]] = yellows[board[t]]
        limits.append((low, high))
    return limits


def colors_ok(letters, colors, grid):
    """True if `grid` (21 letters) could be the answer to this board: rules
    (a) to (e) of the module docstring, which hold however the game colors
    repeated letters."""
    if not isinstance(grid, str) or len(grid) != SIZE or Counter(grid) != Counter(letters):
        return False
    for t in range(SIZE):
        if (colors[t] == GREEN) != (letters[t] == grid[t]):
            return False
    greens = [c == GREEN for c in colors]
    needs = _needs(letters, grid, greens)
    for w, (low, high) in enumerate(_word_limits(letters, colors)):
        if any(needs[w][ch] < n for ch, n in low.items()):
            return False
        if any(needs[w][ch] > n for ch, n in high.items()):
            return False
    for t in CROSSINGS:
        if colors[t] == YELLOW and not any(needs[w][letters[t]] > 0 for w in TILE_WORDS[t]):
            return False
    return True


##### words #####

class Lexicon:
    """The five-letter words the solver may use, each with its list (MAIN
    or EXTRA) and popularity (a Zipf value, 0 if unknown), in arrays for
    quick filtering."""

    def __init__(self, entries):
        """entries -- (word, list, zipf) triples; a word listed twice keeps
        its best list, then its highest zipf."""
        best = {}
        for word, tier, zipf in entries:
            if not isinstance(word, str):
                continue
            w = word.strip().upper()
            if len(w) != 5 or not all('A' <= ch <= 'Z' for ch in w):
                continue
            z = float(zipf) if zipf is not None and zipf == zipf else 0.0
            if w not in best or (tier, -z) < (best[w][0], -best[w][1]):
                best[w] = (tier, z)
        self.words = sorted(best)
        self.info = best
        n = len(self.words)
        self.codes = np.array([[ord(ch) - 65 for ch in w] for w in self.words], dtype=np.int8).reshape(n, 5)
        self.counts = np.zeros((n, 26), dtype=np.int8)
        for i in range(5):
            np.add.at(self.counts, (np.arange(n), self.codes[:, i]), 1)

    def __len__(self):
        return len(self.words)

    def tier(self, word):
        return self.info.get(word, (EXTRA, 0.0))[0]

    def zipf(self, word):
        return self.info.get(word, (EXTRA, 0.0))[1]


def build_lexicon(main, extra, popularity):
    """A Lexicon from the site's lists and NEWER_WORDS. main -- (word, zipf)
    pairs; extra -- more words; popularity -- {word: zipf} for the extra words
    (lower case keys, as data.word_pop)."""
    entries = [(w, MAIN, z) for w, z in main]
    for w in extra:
        if isinstance(w, str) and len(w) == 5:
            entries.append((w, EXTRA, popularity.get(w.lower(), 0.0)))
    entries += [(w, EXTRA, z) for w, z in NEWER_WORDS.items()]
    return Lexicon(entries)


##### search #####

def _candidates(lex, letters, colors):
    """For each word: the words that pass rules (a), (c) and (d) and fit
    in the board's letters, as [(word, needs-bitmask)]. The bitmask has bit
    L set when the word needs letter L (rule (e))."""
    board_counts = np.zeros(26, dtype=np.int8)
    for ch in letters:
        board_counts[ord(ch) - 65] += 1
    fits = (lex.counts <= board_counts).all(axis=1)
    limits = _word_limits(letters, colors)
    out = []
    for w, tiles in enumerate(WORDS):
        mask = fits.copy()
        for p, t in enumerate(tiles):
            code = ord(letters[t]) - 65
            if colors[t] == GREEN:
                mask &= lex.codes[:, p] == code
            else:
                mask &= lex.codes[:, p] != code
        low, high = limits[w]
        open_p = [p for p, t in enumerate(tiles) if colors[t] != GREEN]
        kept = []
        for i in np.flatnonzero(mask):
            word = lex.words[i]
            need = Counter(word[p] for p in open_p)
            if any(need[ch] < n for ch, n in low.items()) or any(need[ch] > n for ch, n in high.items()):
                continue
            bits = 0
            for ch in need:
                bits |= 1 << (ord(ch) - 65)
            kept.append((word, bits))
        out.append(kept)
    return out


def _index(cands):
    """{(known, letters): [candidate number]} for one word: `known` is a
    3-bit mask of which crossing letters are placed, `letters` those
    letters in order."""
    index = {}
    for n, (word, _bits) in enumerate(cands):
        for known in range(8):
            key = (known, ''.join(word[p] for k, p in enumerate(CROSS_LETTERS) if known >> k & 1))
            index.setdefault(key, []).append(n)
    return index


def find_grids(lex, letters, colors, seconds=SEARCH_SECONDS, nodes=SEARCH_NODES, most=GRIDS_MAX):
    """Every grid that fits the board (rules (a) to (e)), as 21-letter
    strings in the order found. Raises SearchLimit past the caps."""
    cands = _candidates(lex, letters, colors)
    if any(not c for c in cands):
        return []
    indexes = [_index(c) for c in cands]
    grid = [None] * SIZE
    left = Counter(letters)
    chosen = [None] * 6
    found = []
    deadline = time.monotonic() + seconds
    steps = [0]
    # Rule (e): for each word, its yellow crossing tiles with the other
    # word they're in.
    yellow_cross = [[(t, next(o for o in TILE_WORDS[t] if o != w), 1 << (ord(letters[t]) - 65))
                     for t in tiles if t in CROSSINGS and colors[t] == YELLOW]
                    for w, tiles in enumerate(WORDS)]

    def bucket(w):
        tiles = WORDS[w]
        known, key = 0, ''
        for k, p in enumerate(CROSS_LETTERS):
            ch = grid[tiles[p]]
            if ch is not None:
                known |= 1 << k
                key += ch
        return indexes[w].get((known, key), ())

    def fill():
        steps[0] += 1
        if steps[0] > nodes or ((steps[0] & 1023) == 0 and time.monotonic() > deadline):
            raise SearchLimit()
        open_words = [w for w in range(6) if chosen[w] is None]
        if not open_words:
            found.append(''.join(grid))
            if len(found) > most:
                raise SearchLimit()
            return
        best_w, best_b = None, None
        for w in open_words:
            b = bucket(w)
            if not b:
                return
            if best_b is None or len(b) < len(best_b):
                best_w, best_b = w, b
        w, tiles = best_w, WORDS[best_w]
        for n in best_b:
            word, bits = cands[w][n]
            placed = []
            ok = True
            for p, t in enumerate(tiles):
                if grid[t] is None:
                    ch = word[p]
                    if left[ch] <= 0:
                        ok = False
                        break
                    left[ch] -= 1
                    grid[t] = ch
                    placed.append(t)
            if ok:
                for t, other, bit in yellow_cross[w]:
                    if chosen[other] is not None and not ((bits | cands[other][chosen[other]][1]) & bit):
                        ok = False
                        break
            if ok:
                chosen[w] = n
                fill()
                chosen[w] = None
            for t in placed:
                left[grid[t]] += 1
                grid[t] = None

    fill()
    return found


##### swaps #####

def _split_loops(edges):
    """The most closed loops the arrows `edges` [(needs, holds)] split
    into, as lists of arrows. Loops of two first (that never loses a loop),
    then an exact search over the rest."""
    count = Counter(edges)
    loops = []
    for (a, b) in sorted(count):
        if a < b and (b, a) in count:
            k = min(count[(a, b)], count[(b, a)])
            loops.extend([[(a, b), (b, a)]] * k)
            count[(a, b)] -= k
            count[(b, a)] -= k
    state = tuple(sorted((e, n) for e, n in count.items() if n > 0))
    memo = {}

    def best(state):
        if not state:
            return ()
        if state in memo:
            return memo[state]
        counts = dict(state)
        out = {}
        for (u, v) in counts:
            out.setdefault(u, []).append((u, v))
        first = state[0][0]
        start, _ = first
        result = None
        path = [first]
        seen = {first[0], first[1]}

        def walk(x):
            nonlocal result
            for e in out.get(x, ()):
                y = e[1]
                if y == start:
                    loop = path + [e]
                    rest = dict(counts)
                    for f in loop:
                        rest[f] -= 1
                    tail = best(tuple(sorted((f, n) for f, n in rest.items() if n > 0)))
                    if result is None or 1 + len(tail) > len(result):
                        result = (tuple(loop),) + tail
                elif y not in seen:
                    seen.add(y)
                    path.append(e)
                    walk(y)
                    path.pop()
                    seen.discard(y)

        walk(first[1])
        # Every arrow left is on some loop (each letter has as many arrows
        # in as out), so a loop through the first one always exists.
        memo[state] = result
        return result

    return loops + [list(loop) for loop in best(state)]


def _arrows(board, grid):
    """(tile, (letter its square needs, letter it holds)) for each tile not
    yet right. Raises ValueError if the two don't hold the same letters."""
    if len(board) != len(grid) or Counter(board) != Counter(grid):
        raise ValueError('the board and the grid hold different letters')
    return [(t, (grid[t], board[t])) for t in range(len(board)) if board[t] != grid[t]]


def min_swaps(board, grid):
    """The fewest swaps that turn the board's letters into the grid's."""
    arrows = _arrows(board, grid)
    return len(arrows) - len(_split_loops([e for _t, e in arrows]))


def swap_plan(board, grid):
    """The fewest swaps that turn the board's letters into the grid's, as
    [[i, j]] in the order to make them: swaps that turn two tiles green
    first, then shorter loops first. Every swap turns at least one tile
    green."""
    arrows = _arrows(board, grid)
    pools = {}
    for t, e in arrows:
        pools.setdefault(e, []).append(t)
    tile_loops = []
    for loop in _split_loops([e for _t, e in arrows]):
        tile_loops.append([pools[e].pop(0) for e in loop])
    tile_loops.sort(key=lambda loop: (len(loop), loop[0]))
    swaps = []
    for loop in tile_loops:
        # The tile on loop[k] belongs on loop[k + 1]: keep swapping into
        # loop[0], which ends up with the last one's tile, its own.
        for t in loop[1:]:
            swaps.append([loop[0], t])
    return swaps


def is_starting_board(board, grid):
    """True if the board is as a daily puzzle starts: exactly 10 swaps
    from the grid."""
    return min_swaps(board, grid) == START_SWAPS


##### solving #####

def grid_info(lex, letters, colors, grid):
    """What the page shows for one grid: its words, the swaps, and how it
    ranks."""
    words = words_of(grid)
    zipfs = [lex.zipf(w) for w in words]
    swaps = swap_plan(letters, grid)
    return {'letters': grid, 'words': words, 'swaps': swaps,
            'exact': any(color_board(letters, grid, v) == colors for v in VARIANTS),
            'extra': sum(1 for w in words if lex.tier(w) != MAIN),
            'min_zipf': round(min(zipfs), 2), 'sum_zipf': round(sum(zipfs), 2)}


def rank_key(info, start=False):
    """Sort key for grid_info dicts, best first (see the module docstring)."""
    n = len(info['swaps'])
    common = (-info['min_zipf'], -info['sum_zipf'], info['letters'])
    if start:
        return (n != START_SWAPS, not info['exact']) + common
    return (n > START_SWAPS, not info['exact'], n != START_SWAPS) + common


def solve(lex, letters, colors, start=False, seconds=SEARCH_SECONDS, nodes=SEARCH_NODES):
    """Every grid that fits the board, best first.

    start -- the board is known to be a starting board (from the offer).
    {'status': 'ok' | 'none' | 'too_many',
     'grids': [grid_info dicts, at most GRIDS_SHOWN],
     'found': how many fit}
    Raises BoardError for a board that can't be."""
    letters, colors = parse_board(letters, colors)
    try:
        grids = find_grids(lex, letters, colors, seconds=seconds, nodes=nodes)
    except SearchLimit:
        return {'status': 'too_many', 'grids': [], 'found': None}
    infos = sorted((grid_info(lex, letters, colors, g) for g in grids), key=lambda i: rank_key(i, start))
    return {'status': 'ok' if infos else 'none', 'grids': infos[:GRIDS_SHOWN], 'found': len(infos)}


##### days #####

LONDON = pytz.timezone('Europe/London')
# The earliest and latest clocks on Earth, from UTC: a player's own date
# outside them is a wrong clock.
EARLIEST = timedelta(hours=-12)
LATEST = timedelta(hours=14)


def candidate_days(now_utc, local_day=None):
    """The days whose Waffle a player could be on at `now_utc` (an aware
    datetime), oldest first: the UTC date (the game's default, midnight
    GMT), London's date (in case "GMT" means UK time in summer) and the
    player's own date (the game's local-midnight setting), when that one
    is a date some clock on Earth shows now. Always one day or two in a
    row."""
    utc = now_utc.astimezone(pytz.utc)
    days = {utc.date(), utc.astimezone(LONDON).date()}
    if isinstance(local_day, date) and (utc + EARLIEST).date() <= local_day <= (utc + LATEST).date():
        days.add(local_day)
    return sorted(days)


def assign_days(counts, approvals, serve=2):
    """One board for each day.

    counts -- {(board, day): (networks, pinned)}: how many networks logged
              the board while that day was one they could be on, and how
              many of those could only have been on that day.
    approvals -- {day: board}, James's.
    serve -- the networks a board needs without an approval.
    James's approvals take their days first; then the (board, day) with the
    most networks, then the most pinned, then the later day, each board and
    each day used once. {day: (board, networks, approved)}"""
    out = {}
    used = set()
    for day, board in approvals.items():
        out[day] = (board, counts.get((board, day), (0, 0))[0], True)
        used.add(board)
    pairs = sorted(((n, pinned, day, board) for (board, day), (n, pinned) in counts.items() if n >= serve),
                   key=lambda p: (-p[0], -p[1], -p[2].toordinal(), p[3]))
    for n, _pinned, day, board in pairs:
        if day in out or board in used:
            continue
        out[day] = (board, n, False)
        used.add(board)
    return out
