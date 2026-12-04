"""Ribbit's Frog Frenzy: which words to play first, and the order to tap the
frogs in after.

How the game deals it (James's notes, 2026-11-21):
- A tile turns into a frog once every word through it has been found.
- Each frog gets one of 4 colors from a bag: frogs 1-4, in the order tiles
  turn, take one of each color, frogs 5-8 one of each, and so on. A word
  that frogs several tiles at once hands them out top row first, left to
  right.
- In the bonus round, tapping a frog pops its whole group of 2 or more
  frogs of one color, touching on a side or a corner. Frogs above fall
  straight down. Once no group is left the round is over; every frog gone
  is Frog Frenzy.

So the word order decides whether Frenzy is possible at all. If the first 8
frogs are one side's two columns, each half of the board holds 2 frogs of
each color, and most boards dealt that way can be cleared: 90% in a
simulation, against 31% for words found in a random order. plan() orders a
board's words that way; clear_order() finds the taps once the frogs are
there.
"""

from functions.smush_ice_cold import word_accept

N = 4
CELLS = N * N
LEFT, RIGHT = 'left', 'right'
# The two halves, columns 0-1 and 2-3, as the game first shows the board.
SIDES = {
    LEFT: frozenset(i for i in range(CELLS) if i % N < N // 2),
    RIGHT: frozenset(i for i in range(CELLS) if i % N >= N // 2),
}
OTHER = {LEFT: RIGHT, RIGHT: LEFT}
# A second-side tile is weak when the chance that Ribbit takes at least one
# of its words that keep to the second side is below this. Without one, the
# first side's words frog it early: the first 8 frogs are no longer one side.
WEAK_BELOW = 0.5
COLORS = 4


def accept(result):
    """The chance Ribbit takes this word: Smush's popularity priors (Ribbit
    gives no list to measure against)."""
    return word_accept(result.get('pop') or 0.0, solo=False)


def _protection(tile, words):
    """The chance at least one of these words through `tile` is real."""
    miss = 1.0
    for w in words:
        if tile in w['_nodes']:
            miss *= 1.0 - accept(w)
    return 1.0 - miss


def _split(words, frogs, side):
    """(first side's open tiles, words through them, the rest)."""
    first_open = SIDES[side] - frogs
    first = [w for w in words if w['_nodes'] & first_open]
    rest = [w for w in words if not w['_nodes'] & first_open]
    return first_open, first, rest


def _weak(side, frogs, rest):
    return sorted(t for t in SIDES[OTHER[side]] - frogs if _protection(t, rest) < WEAK_BELOW)


def _likely_slips(words, frogs, side):
    """How many second-side tiles the first side's words would likely frog
    early, playing `side` first."""
    _open, _first, rest = _split(words, frogs, side)
    return sum(1.0 - _protection(t, rest) for t in SIDES[OTHER[side]] - frogs)


def _choose_side(words, frogs, side):
    on = {s: len(frogs & SIDES[s]) for s in SIDES}
    if on[LEFT] and not on[RIGHT]:
        return LEFT
    if on[RIGHT] and not on[LEFT]:
        return RIGHT
    if side in SIDES:
        return side
    if on[LEFT] or on[RIGHT]:
        return LEFT if on[LEFT] >= on[RIGHT] else RIGHT
    return min(SIDES, key=lambda s: (_likely_slips(words, frogs, s), s != LEFT))


def plan(results, frogs, side=None):
    """The order to play a board's words in for Frenzy.

    results -- ribbit_solver results still to play (found and refused words
               left out): each has 'word', 'len', 'pop' and 'nodes', every
               tile the word can pass through.
    frogs   -- cells that are frogs already: tiles the player cleared, and
               any square the game started as a frog.
    side    -- the side the page was told before, kept while the frogs
               don't settle it.

    The first side is the one every frog so far is on, else `side`, else
    the one whose second-side tiles are best covered by words of their own.
    Words through the first side's open tiles come first, words through
    weak second-side tiles last among them (the later they go, the likelier
    those tiles frog after the first side is done); then the rest. Each
    group goes most likely accepted first, then longest.

    Returns {'side', 'stage', 'order' (words), 'first' (how many of order
    are the first side's), 'weak' and 'missing' (cells), 'frogs' (frogs on
    the first side) and 'of' (its cells)}. stage is 'first'; 'missing'
    (first-side tiles open but none of the listed words left goes through
    them: Ribbit has a word the list lacks, or the player hasn't cleared a
    tile here); 'slipped' (a second-side tile turned before the first side
    was done); 'second'; or 'done'.
    """
    frogs = {int(c) for c in frogs}
    words = [dict(r, _nodes=frozenset(r['nodes'])) for r in results]
    chosen = _choose_side(words, frogs, side)
    first_open, first, rest = _split(words, frogs, chosen)
    listed = set().union(*(w['_nodes'] for w in words)) if words else set()
    missing = sorted(first_open - listed)

    if len(frogs) >= CELLS:
        stage = 'done'
    elif not first_open:
        stage = 'second'
    elif frogs & SIDES[OTHER[chosen]]:
        stage = 'slipped'
    elif not first:
        stage = 'missing'
    else:
        stage = 'first'

    weak = _weak(chosen, frogs, rest) if first_open else []
    weak_set = set(weak)
    first.sort(key=lambda w: (bool(w['_nodes'] & weak_set), -accept(w), -w['len'], w['word']))
    rest.sort(key=lambda w: (-accept(w), -w['len'], w['word']))
    return {
        'side': chosen,
        'stage': stage,
        'order': [w['word'] for w in first + rest],
        'first': len(first),
        'weak': weak,
        'missing': missing,
        'frogs': len(frogs & SIDES[chosen]),
        'of': len(SIDES[chosen]),
    }


##### the bonus round #####

def fall(grid):
    """The grid after its frogs drop straight down into any gap: 0 is no
    frog, 1-4 a color, row by row from the top."""
    out = [0] * CELLS
    for c in range(N):
        column = [grid[r * N + c] for r in range(N) if grid[r * N + c]]
        for k, color in enumerate(reversed(column)):
            out[(N - 1 - k) * N + c] = color
    return tuple(out)


def groups(grid):
    """Every group a tap pops: 2 or more frogs of one color, each touching
    the next on a side or a corner. Each a sorted list of cells."""
    seen, out = set(), []
    for start in range(CELLS):
        if not grid[start] or start in seen:
            continue
        group, stack = [], [start]
        seen.add(start)
        while stack:
            cell = stack.pop()
            group.append(cell)
            r, c = divmod(cell, N)
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    rr, cc = r + dr, c + dc
                    nxt = rr * N + cc
                    if (0 <= rr < N and 0 <= cc < N and nxt not in seen
                            and grid[nxt] == grid[start]):
                        seen.add(nxt)
                        stack.append(nxt)
        if len(group) >= 2:
            out.append(sorted(group))
    return out


def clear_order(grid):
    """The taps that pop every frog, or None if no order does.

    grid -- 16 ints row by row from the top: 0 no frog, 1-4 a color, as the
            bonus round shows it.

    An exact search: each column only ever loses frogs, so there are at most
    16 ** 4 states, and boards that can't be cleared are remembered. Bigger
    groups are tried first. Returns [{'grid' (before the tap), 'group' (the
    cells it pops)}, ...]; [] for an empty grid."""
    failed = set()

    def solve(state):
        if not any(state):
            return []
        if state in failed:
            return None
        for group in sorted(groups(state), key=len, reverse=True):
            after = list(state)
            for cell in group:
                after[cell] = 0
            rest = solve(fall(after))
            if rest is not None:
                return [{'grid': list(state), 'group': group}] + rest
        failed.add(state)
        return None

    return solve(tuple(grid))
