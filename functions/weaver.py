"""Weaver: the fewest-moves word ladder from a start word to an end word.

Weaver (a daily word game) gives a start word and an end word of the same
length, 4 or 5 letters. A move changes one letter, and every word on the way
has to be a real word. The puzzle is won in any number of moves; the fewest
possible is the perfect game.

The solver is a breadth-first search over the word list (datasets/
weaver_words.txt, SCOWL size 60: see WEAVER_DATA.md), so the ladder it finds
is always one of the shortest the list allows. Many puzzles have several
ladders of that length, and the list holds words a player may never have
seen, so among the shortest ladders it returns the one whose rarest word is
the most common (maximin on Zipf popularity, then the higher total): a
player is likelier to know, and the game likelier to take, every word on
it. Words on the offensive-word list score lowest, so a ladder uses one only
when every shortest ladder needs it.

The start, end and the player's current word are always allowed, listed or
not: the game showed or took them.
"""

from datetime import date

# Weaver's words are 4 or 5 letters.
LENGTHS = (4, 5)
# The day Weaver's puzzle #1 came out (its own page script counts from it).
PUZZLE_ZERO = date(2022, 2, 17)
# The longest ladder searched. Weaver's daily ladders are far shorter.
MAX_MOVES = 20
# A word on the offensive-word list scores below any real popularity.
BLOCKED_SCORE = -10.0


class BoardError(ValueError):
    """A start, end or current word that can't be a Weaver board."""


def _word(value, name):
    word = value.strip().lower() if isinstance(value, str) else ''
    if not word.isascii() or not word.isalpha():
        raise BoardError(f'{name} must be letters only')
    if len(word) not in LENGTHS:
        raise BoardError(f'{name} must be {LENGTHS[0]} or {LENGTHS[-1]} letters')
    return word


def parse_board(start, end, current=None):
    """(start, end, current) in lower case, checked: both words the same
    length, 4 or 5 letters, and different. `current` (the word a player is
    on partway) is None if it's missing, blank or the start itself."""
    start, end = _word(start, 'start'), _word(end, 'end')
    if len(start) != len(end):
        raise BoardError('start and end must be the same length')
    if start == end:
        raise BoardError('start and end must be different words')
    if current is None or (isinstance(current, str) and not current.strip()):
        return start, end, None
    current = _word(current, 'current')
    if len(current) != len(start):
        raise BoardError('the word you are on must be as long as the start word')
    return start, end, (None if current == start else current)


def board_key(start, end):
    """A board as stored, as the page gets it back and as its word reports
    are tagged: 'rain:snow'. The colon is what makes the admin page's search
    look at boards (crowd.py _matching)."""
    return f'{start}:{end}'


def split_key(key):
    """(start, end) from board_key's text, any case; BoardError if not."""
    if not isinstance(key, str) or key.count(':') != 1:
        raise BoardError('not a board')
    start, end, _current = parse_board(*key.split(':'))
    return start, end


def puzzle_number(day):
    """Weaver's number for the puzzle of `day` (its own date, see
    routes/weaver.py): #1771 on 2026-12-23."""
    return (day - PUZZLE_ZERO).days + 1


def one_apart(a, b):
    """Do two words of the same length differ in exactly one letter?"""
    return len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1


def changed_at(a, b):
    """The position of the one letter that differs between two neighbours."""
    return next(i for i, (x, y) in enumerate(zip(a, b)) if x != y)


def _patterns(word):
    """The word with each letter in turn replaced by '_': the keys of the
    words one letter away."""
    return [word[:i] + '_' + word[i + 1:] for i in range(len(word))]


class Lexicon:
    """The solver's words: each with its score (Zipf popularity, or
    BLOCKED_SCORE), and every word under each of its patterns (rain under
    _ain, r_in, ra_n and rai_), so a word's neighbours are a few lookups."""

    __slots__ = ('words', 'score', 'buckets')

    def __init__(self, words, score, buckets):
        self.words, self.score, self.buckets = words, score, buckets

    @classmethod
    def build(cls, words, popularity, blocked=frozenset()):
        """From any iterable of words (only lower-case a-z of 4-5 letters
        are kept), their popularity ({word: Zipf}, missing = 0) and the
        offensive ones."""
        kept = frozenset(w for w in words if isinstance(w, str) and len(w) in LENGTHS
                         and w.isascii() and w.isalpha() and w.islower())
        score = {w: (BLOCKED_SCORE if w in blocked else float(popularity.get(w, 0.0))) for w in kept}
        lists = {}
        for w in sorted(kept):
            for p in _patterns(w):
                lists.setdefault(p, []).append(w)
        return cls(kept, score, {p: tuple(ws) for p, ws in lists.items()})

    def __contains__(self, word):
        return word in self.words

    def __len__(self):
        return len(self.words)


def _neighbours(lex, word, exclude, extra):
    """The words one letter from `word`: listed ones not excluded, and the
    extra (unlisted) ones."""
    out = []
    for p in _patterns(word):
        for n in lex.buckets.get(p, ()):
            if n != word and n not in exclude:
                out.append(n)
    out.extend(x for x in extra if x != word and one_apart(x, word))
    return out


def _distances(lex, end, goal, exclude, extra):
    """{word: moves to `end`} by breadth-first search from `end`, as far as
    the layer `goal` is in (no further: nothing past it can be on a shortest
    ladder), or MAX_MOVES."""
    dist = {end: 0}
    layer = [end]
    for d in range(1, MAX_MOVES + 1):
        nxt = []
        for w in layer:
            for n in _neighbours(lex, w, exclude, extra):
                if n not in dist:
                    dist[n] = d
                    nxt.append(n)
        if goal in dist or not nxt:
            break
        layer = nxt
    return dist


def _best_ladder(lex, frm, end, dist, exclude, extra):
    """The shortest ladder from `frm` whose rarest middle word is the most
    common, then the highest total score, then the first alphabetically.

    Two walks down the distances, each word worked out once. The first finds
    the best rarest word any shortest ladder can have (the floor). The second
    keeps to words at or above the floor and takes the highest total. One
    walk choosing both at once would be wrong: a word's best way down by its
    own rarest word can lose on total once a rarer word earlier on sets
    the ladder's rarest."""
    def steps(word):
        d = dist[word]
        return [n for n in _neighbours(lex, word, exclude, extra) if dist.get(n) == d - 1]

    def score(n):
        return float('inf') if n == end else lex.score.get(n, 0.0)

    low = {end: float('inf')}

    def best_low(word):
        """The most common rarest word of any shortest way down from `word`."""
        if word not in low:
            low[word] = max(min(score(n), best_low(n)) for n in steps(word))
        return low[word]

    floor = best_low(frm)
    best = {end: (0.0, (end,))}

    def way_down(word):
        """The highest total way down with no word below the floor, then the
        first alphabetically (so the same board always gets the same one)."""
        if word not in best:
            options = []
            for n in steps(word):
                if n == end or (score(n) >= floor and best_low(n) >= floor):
                    total, path = way_down(n)
                    options.append((total + (score(n) if n != end else 0.0), path))
            total, path = min(options, key=lambda o: (-o[0], o[1]))
            best[word] = (total, (word,) + path)
        return best[word]

    return list(way_down(frm)[1])


def solve(lex, start, end, current=None, exclude=()):
    """The ladder for a board (parse_board's words), from `current` if the
    player is partway, else from `start`, leaving out the `exclude` words
    (the player's own, which the game refused). The start, end and current
    words are always allowed, listed or not.

    Returns {'status': 'ok' | 'done' | 'no_ladder', 'ladder': [words, the
    first and last included], 'moves', 'changes': [the position changed at
    each move], 'unlisted': [the board's words not in the list]}."""
    frm = current or start
    board_words = [w for w in (start, end, current) if w]
    extra = frozenset(w for w in board_words if w not in lex)
    skip = frozenset(exclude) - set(board_words)
    reply = {'unlisted': sorted(extra)}
    if frm == end:
        return dict(reply, status='done', ladder=[end], moves=0, changes=[])
    dist = _distances(lex, end, frm, skip, extra)
    if frm not in dist:
        return dict(reply, status='no_ladder', ladder=[], moves=None, changes=[])
    ladder = _best_ladder(lex, frm, end, dist, skip, extra)
    return dict(reply, status='ok', ladder=ladder, moves=len(ladder) - 1,
                changes=[changed_at(a, b) for a, b in zip(ladder, ladder[1:])])
