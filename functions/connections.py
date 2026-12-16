"""NYT Connections: which four groups of four the sixteen words make, ranked,
with how sure each group is.

A board is sixteen words in four hidden groups of four. A player picks four
words and submits them: a group leaves the grid, anything else is a mistake,
and four mistakes end the game. A mistake says only that those four
aren't a group.

A group (any four of the sixteen words, 1,820 of them) is described by
FEATURES:
  cos_mean, cos_min    Numberbatch cosines of its six pairs: their mean, and
                       the weakest
  syn, family          the share of its six pairs that are WordNet synonyms
                       (any sense), and WordNet family (a main sense's parent
                       and its other kinds)
  partner              a hidden partner: a word X with "w X" a known pair for
                       all four words w (___ BALL), or "X w" (BALL ___), scored
                       by how high X sits in each word's own partner list, so
                       a specific X beats one that follows everything
  partner_weight       the shared partner whose weakest pair with the four is
                       strongest, scored by that pair's weight
  sound                how much closer in meaning the four get with three or
                       four of them swapped for a word that sounds the same
A group's score is weights . features. An answer is four groups that use
every word once, and P(answer) is proportional to exp(the four groups'
scores added up), as on /4x3 (functions/four_by_three.py).

The count. There are 2,627,625 ways to split sixteen words into four groups
of four: too many to list for every solve, so they are counted instead. Z
counts every way to split a set of words into groups of four, each way
weighted by how good its groups look. It takes the groups that hold the
set's first word and, for each, splits the rest the same way, so each split
is counted exactly once. A group's share (how sure the solver is of it) is
its weight times the count of ways to split the other twelve words, over the
count for all sixteen. The tables for the three sizes of set (eight, twelve
and sixteen words) are built once, at import.

Marks are what the game said about a player's guesses. "Right" keeps only
the splits that have that group (so no other group holds any of its
words); "Wrong" only says the four aren't a group.

The data is the app's own, already in memory for /chainle, /circuits and
/4x3: functions/chainle.py Data (Numberbatch vectors, WordNet synonyms and
families), functions/circuits.py Data (compound pairs) and
datasets/sound_alikes.tsv.gz. No game data, no network, no LLM.
"""

import hashlib
import itertools
import re
from collections import Counter
from datetime import date

import numpy as np

# The 4x3 helpers this page shares: what a tile may hold, and how a tile maps
# onto the word data.
from functions.four_by_three import (MAX_TILE_LEN, PARTNER_RANK_SCALE, PARTNER_WEIGHT_FULL,  # noqa: F401
                                     _partner_sides, _sound_alike_vectors, _tile_parts, _unit_vector,
                                     _word_ids, load_sound_alikes, weights_code)

TILES = 16
SIZE = 4            # words in a group
GROUPS = 4

FEATURES = ('cos_mean', 'cos_min', 'syn', 'family', 'partner', 'partner_weight', 'sound')
NF = len(FEATURES)
# Fit (a conditional logit pulled toward rule weights of 30, 10, 6, 4, 5, 5,
# 10) on 324 older past puzzles kept outside the repo, then checked on the
# 300 newest: 467 of 1,200 groups right (rule weights: 432) and 55 whole
# boards (45); sure groups right 88% of the time, likely 64%, guess 25%.
DEFAULT_WEIGHTS = (26.88, 8.75, 7.84, 4.74, 6.38, 7.72, 5.81)

# A group's label from its share of the answers that fit (see solve).
SURE_P = 0.9
LIKELY_P = 0.6
# An unsure group's alternatives: groups that share three of its four words,
# at most this many, each with at least this share.
ALTERNATIVES = 3
ALTERNATIVE_MIN = 0.02
# A group's best partner shows as its theme ("___ BALL") from this score up.
THEME_MIN = 0.4
# sound: at least this many of a group's four words swapped (one or two
# alone is no sign: any word has a sound-alike near something), and at most
# this many sound-alikes tried per word.
SOUND_MIN_SWAPS = 3
SOUND_ALIKES_KEPT = 4
# Partner columns scored at a time (keeps the temporary arrays small).
PARTNER_CHUNK = 256
# A group's weight is exp(its score less the best score), but never below
# exp(-WEIGHT_FLOOR): four floored weights multiplied stay above the smallest
# float, so a split the marks allow always counts for more than nothing.
WEIGHT_FLOOR = 150.0

# What a player can say the game did with a guess of four words:
#   right   a group: it left the grid
#   wrong   a mistake: the four aren't a group
# 'no' (a group players say the game refused) says what 'wrong' does, and is
# the route's, never a player's.
MARK_VERDICTS = ('right', 'wrong')
# Labels, in the order the page lists groups.
LABELS = ('checked', 'players', 'yours', 'left', 'sure', 'likely', 'guess')
# The game's colors, easiest group first.
COLORS = ('yellow', 'green', 'blue', 'purple')

# Puzzle #1 was 2023-06-12; the game counts a puzzle a day from there.
PUZZLE_ZERO = date(2023, 6, 11)
_WEEKDAYS = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
_MONTHS = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September',
           'October', 'November', 'December')

FULL = (1 << TILES) - 1


class BoardError(ValueError):
    pass


# --- the tables for the count ---------------------------------------------------------

def _masks(tile_sets):
    """Each row of tile positions as a bit mask."""
    return np.bitwise_or.reduce(np.left_shift(1, tile_sets), axis=-1)


# Set bits in each 16-bit number.
_POP = sum((np.arange(1 << TILES) >> b) & 1 for b in range(TILES)).astype(np.int8)

# The 1,820 groups, as tile positions (in order) and as masks.
GROUP_TILES = np.array(list(itertools.combinations(range(TILES), SIZE)), dtype=np.int64)
GROUP_MASKS = _masks(GROUP_TILES)
NGROUPS = len(GROUP_TILES)
_GROUP_OF = np.full(1 << TILES, -1, dtype=np.int16)
_GROUP_OF[GROUP_MASKS] = np.arange(NGROUPS)

# Each group's six pairs, as indexes into the board's 120 pairs.
_PAIR_A, _PAIR_B = (np.array(x) for x in zip(*itertools.combinations(range(TILES), 2)))
_PAIR_OF = np.full((TILES, TILES), -1, dtype=np.int64)
_PAIR_OF[_PAIR_A, _PAIR_B] = np.arange(len(_PAIR_A))
_GROUP_PAIRS = np.stack([_PAIR_OF[GROUP_TILES[:, i], GROUP_TILES[:, j]]
                         for i, j in itertools.combinations(range(SIZE), 2)], axis=1)     # (1820, 6)


def _splits(sets):
    """For sets of tile positions (rows, in order), the masks of the groups
    that hold each set's first tile: (rows, C(n - 1, 3))."""
    n = sets.shape[1]
    picks = np.array([(0,) + c for c in itertools.combinations(range(1, n), SIZE - 1)])
    return _masks(sets[:, picks])


# Eight-word sets: each split into the group holding its first word and the
# group left over.
_SETS8 = np.array(list(itertools.combinations(range(TILES), 8)), dtype=np.int64)
_MASKS8 = _masks(_SETS8)
_INDEX8 = np.full(1 << TILES, -1, dtype=np.int16)
_INDEX8[_MASKS8] = np.arange(len(_MASKS8))
_split8 = _splits(_SETS8)                                                    # (12870, 35)
_L8_G = _GROUP_OF[_split8]
_L8_R = _GROUP_OF[_MASKS8[:, None] ^ _split8]
# Twelve-word sets, one per group: the board less that group. Each split into
# the group holding its first word and the eight-word set left over.
_SETS12 = np.array([[t for t in range(TILES) if t not in set(g)] for g in GROUP_TILES.tolist()])
_split12 = _splits(_SETS12)                                                  # (1820, 165)
_L12_H = _GROUP_OF[_split12]
_L12_R = _INDEX8[(FULL ^ GROUP_MASKS)[:, None] ^ _split12]
# The whole board: the groups that hold its first word.
_FIRST = np.flatnonzero(GROUP_TILES[:, 0] == 0)                             # (455,)
del _split8, _split12


def mask_of(positions):
    out = 0
    for p in positions:
        out |= 1 << p
    return out


def group_index(positions):
    """The group of these four positions, or -1."""
    positions = list(positions)
    if len(positions) != SIZE or len(set(positions)) != SIZE or not all(0 <= p < TILES for p in positions):
        return -1
    return int(_GROUP_OF[mask_of(positions)])


def _count(a):
    """The count for group weights `a` (1,820; 0 for a group the marks rule
    out). Returns (z8, z12, z):
      z8[r]   splits of eight-word set r
      z12[g]  splits of the board less group g
      z       splits of the whole board"""
    z8 = (a[_L8_G] * a[_L8_R]).sum(axis=1)
    z12 = (a[_L12_H] * z8[_L12_R]).sum(axis=1)
    z = float((a[_FIRST] * z12[_FIRST]).sum())
    return z8, z12, z


def _shares(a, z12, z):
    """Each group's share: the weight of the splits that have it, over all."""
    return a * z12 / z


# --- the board ---------------------------------------------------------------------

# What a tile may hold once upper-cased: 4x3's letters, digits, spaces and
# marks, plus the question marks and brackets Connections tiles have used.
# Never a comma, semicolon or bar (a pasted list splits on those).
_TILE_CHARS = re.compile(r"[A-Z0-9 '&.\-?()]+")
_QUOTES = str.maketrans({'‘': "'", '’': "'"})


def clean_tile(text):
    """A tile as the game shows it: upper case, spaces collapsed, curly
    apostrophes straight. '' if it can't be one."""
    if not isinstance(text, str):
        return ''
    tile = ' '.join(text.translate(_QUOTES).upper().split())
    if (not tile or len(tile) > MAX_TILE_LEN or not _TILE_CHARS.fullmatch(tile)
            or not any(c.isalnum() for c in tile)):
        return ''
    return tile


def parse_board(tiles):
    """The sixteen tiles (clean_tile), in the order given, or BoardError."""
    if not isinstance(tiles, (list, tuple)) or len(tiles) != TILES:
        raise BoardError('a board is 16 words')
    out = []
    for n, text in enumerate(tiles):
        tile = clean_tile(text)
        if not tile:
            raise BoardError(f'word {n + 1} must be 1 to {MAX_TILE_LEN} letters, digits or spaces')
        out.append(tile)
    if len(set(out)) != TILES:
        raise BoardError('each word can only be on the board once')
    return tuple(out)


def board_key(tiles):
    """What makes two boards the same: their sixteen words, in any order (the
    game shuffles the grid)."""
    return hashlib.sha1('|'.join(sorted(tiles)).encode()).hexdigest()


def puzzle_number(day):
    """The game's puzzle number for a date (#1 on 2023-06-12)."""
    return (day - PUZZLE_ZERO).days


def puzzle_label(day):
    """'Connections #1284, Wednesday, December 16', in English whatever the
    server's locale."""
    return (f'Connections #{puzzle_number(day)}, {_WEEKDAYS[day.weekday()]}, '
            f'{_MONTHS[day.month - 1]} {day.day}')


# --- what the data says about a board ---------------------------------------------

def _best_shared(rows, groups=GROUP_TILES):
    """(score, column) per group, for a matrix rows (16, P): each column's
    score for a group is its smallest entry over the group's four rows; the
    group's best column and that score (0, -1 when P is 0)."""
    best = np.zeros(len(groups))
    which = np.full(len(groups), -1, dtype=np.int64)
    for start in range(0, rows.shape[1], PARTNER_CHUNK):
        chunk = rows[:, start:start + PARTNER_CHUNK]
        low = np.minimum(np.minimum(chunk[groups[:, 0]], chunk[groups[:, 1]]),
                         np.minimum(chunk[groups[:, 2]], chunk[groups[:, 3]]))
        j = low.argmax(axis=1)
        val = low[np.arange(len(groups)), j]
        better = val > best
        best[better] = val[better]
        which[better] = start + j[better]
    return best, which


def _shared_matrix(maps, value):
    """(columns, rows): the keys that at least SIZE of the 16 maps share, and
    a (16, columns) matrix of value(map[key]) (0 where a map lacks it)."""
    counts = Counter(x for m in maps for x in m)
    cols = [x for x, c in counts.items() if c >= SIZE]
    rows = np.zeros((TILES, len(cols)))
    if cols:
        index = {x: j for j, x in enumerate(cols)}
        for t, m in enumerate(maps):
            for x, v in m.items():
                j = index.get(x)
                if j is not None:
                    rows[t, j] = value(v)
    return cols, rows


def _partner_features(pairs, tiles):
    """(partner, partner_weight, partner word per group, after per group):
    the best shared partner by rank (its word and side kept for the theme)
    and by weakest pair weight."""
    sides = [_partner_sides(pairs, t) for t in tiles]
    rank_best = np.zeros(NGROUPS)
    rank_word = np.full(NGROUPS, -1, dtype=np.int64)
    rank_after = np.ones(NGROUPS, dtype=bool)
    weight_best = np.zeros(NGROUPS)
    for k, after in ((0, True), (1, False)):
        cols, rows = _shared_matrix([s[k][0] for s in sides], lambda r: 1.0 / (1.0 + r / PARTNER_RANK_SCALE))
        if cols:
            score, which = _best_shared(rows)
            better = score > rank_best
            rank_best[better] = score[better]
            rank_word[better] = np.asarray(cols)[which[better]]
            rank_after[better] = after
        cols, rows = _shared_matrix([s[k][1] for s in sides], float)
        if cols:
            score, _which = _best_shared(rows)
            weight_best = np.maximum(weight_best, score)
    words = {}
    for x in set(rank_word[rank_word >= 0].tolist()):
        words[x] = pairs.word(x)
    partner_word = [words.get(int(x), '') for x in rank_word]
    return rank_best, weight_best / PARTNER_WEIGHT_FULL, partner_word, rank_after


def _sound_feature(vecs, alikes):
    """sound for every group: the best rise in its six cosines added up with
    SOUND_MIN_SWAPS or more of its words swapped for a sound-alike, floored
    at 0. vecs: the tiles' unit vectors (None if unknown); alikes: their
    sound-alikes' (_sound_alike_vectors)."""
    out = np.zeros(NGROUPS)
    usable = [bool(a) and v is not None for v, a in zip(vecs, alikes)]
    if sum(usable) < SOUND_MIN_SWAPS:
        return out
    dim = next(v for v in vecs if v is not None).shape[0]
    rows = [v if v is not None else np.zeros(dim) for v in vecs]
    options = []
    for t, a in enumerate(alikes):
        opts = [t]
        if usable[t]:
            for v in a[:SOUND_ALIKES_KEPT]:
                opts.append(len(rows))
                rows.append(v)
        options.append(opts)
    gram = np.asarray(rows) @ np.asarray(rows).T
    known = np.array([v is not None for v in vecs])
    use = np.array(usable)
    pair_ij = list(itertools.combinations(range(SIZE), 2))
    worth = known[GROUP_TILES].all(axis=1) & (use[GROUP_TILES].sum(axis=1) >= SOUND_MIN_SWAPS)
    for g in np.flatnonzero(worth).tolist():
        group = GROUP_TILES[g].tolist()
        combos = np.array(list(itertools.product(*(options[t] for t in group))))
        swapped = (combos != np.array(group)).sum(axis=1) >= SOUND_MIN_SWAPS
        if not swapped.any():
            continue
        combos = combos[swapped]
        total = sum(gram[combos[:, i], combos[:, j]] for i, j in pair_ij)
        base = sum(gram[group[i], group[j]] for i, j in pair_ij)
        out[g] = max(0.0, float(total.max() - base))
    return out


class Signals:
    """One board's 1,820 groups: FEATURES (feats, a (1820, NF) array), each
    group's best hidden partner (partner_score, partner_word, partner_after:
    the theme), and which tiles the word data knows (known)."""

    def __init__(self, tiles, feats, partner_score=None, partner_word=None, partner_after=None, known=None):
        self.tiles = tuple(tiles)
        self.feats = np.asarray(feats, dtype=np.float64)
        self.partner_score = (np.zeros(NGROUPS) if partner_score is None
                              else np.asarray(partner_score, dtype=np.float64))
        self.partner_word = list(partner_word) if partner_word is not None else [''] * NGROUPS
        self.partner_after = (np.ones(NGROUPS, dtype=bool) if partner_after is None
                              else np.asarray(partner_after, dtype=bool))
        self.known = list(known) if known is not None else [True] * TILES

    @classmethod
    def build(cls, tiles, words, pairs=None, sounds=None):
        """tiles: the sixteen (parse_board). words: functions/chainle.py Data.
        pairs: functions/circuits.py Data, or None (no partners then).
        sounds: {word: words that sound the same} (load_sound_alikes), or
        None (no sound-alikes then)."""
        ids = [_word_ids(words, t) for t in tiles]
        vecs = [_unit_vector(words, i) for i in ids]
        known = [v is not None for v in vecs]
        dim = words.vec.shape[1]
        mat = np.array([v if v is not None else np.zeros(dim) for v in vecs])
        pair_cos = (mat @ mat.T)[_PAIR_A, _PAIR_B]
        group_cos = pair_cos[_GROUP_PAIRS]

        # Synonyms and families only for a tile that is one word the data knows.
        single = [i[0] if len(i) == 1 and len(_tile_parts(t)) == 1 else -1 for i, t in zip(ids, tiles)]
        syn = [set(words.synonyms(i).tolist()) if i >= 0 else set() for i in single]
        fam = [set(words.related(i).tolist()) if i >= 0 else set() for i in single]
        pair_syn = np.zeros(len(_PAIR_A))
        pair_fam = np.zeros(len(_PAIR_A))
        for n, (x, y) in enumerate(zip(_PAIR_A.tolist(), _PAIR_B.tolist())):
            if single[x] >= 0 and single[y] >= 0:
                pair_syn[n] = float(single[y] in syn[x] or single[x] in syn[y])
                pair_fam[n] = float(single[y] in fam[x] or single[x] in fam[y])

        if pairs is not None:
            partner, partner_weight, partner_word, partner_after = _partner_features(pairs, tiles)
        else:
            partner, partner_weight = np.zeros(NGROUPS), np.zeros(NGROUPS)
            partner_word, partner_after = [''] * NGROUPS, np.ones(NGROUPS, dtype=bool)
        # A sound-alike that is itself on the board (FLOUR and FLOWER both
        # tiles) would pair the two up for nothing: only words off the board.
        on_board = {p[0] for p in map(_tile_parts, tiles) if len(p) == 1}
        sounds = {w: tuple(a for a in alikes if a not in on_board) for w, alikes in (sounds or {}).items()
                  if w in on_board}
        sound = _sound_feature(vecs, _sound_alike_vectors(words, sounds, tiles))

        feats = np.column_stack([group_cos.mean(axis=1), group_cos.min(axis=1),
                                 pair_syn[_GROUP_PAIRS].mean(axis=1), pair_fam[_GROUP_PAIRS].mean(axis=1),
                                 partner, partner_weight, sound])
        return cls(tiles, feats, partner, partner_word, partner_after, known)


# --- what fits the marks ------------------------------------------------------------

def _overlap(mask):
    """How many of the mask's tiles each group holds."""
    return _POP[GROUP_MASKS & mask]


class _Constraints:
    """The groups the marks allow."""

    def __init__(self):
        self.allowed = np.ones(NGROUPS, dtype=bool)

    def copy(self):
        out = _Constraints()
        out.allowed = self.allowed.copy()
        return out

    def add(self, kind, mask):
        if not 0 <= mask <= FULL or _GROUP_OF[mask] < 0:
            raise ValueError('a mark is four different words on the board')
        if kind == 'group':
            n = _overlap(mask)
            self.allowed &= ~((n >= 1) & (n < SIZE))
        elif kind in ('wrong', 'no'):
            self.allowed[_GROUP_OF[mask]] = False
        else:
            raise ValueError(kind)

    def possible(self):
        """True if some split fits them all (counted with every weight 1)."""
        return _count(self.allowed.astype(np.float64))[2] > 0


def _label(p):
    return 'sure' if p >= SURE_P else 'likely' if p >= LIKELY_P else 'guess'


def _weights(scores, allowed):
    """Each group's weight for the count (see WEIGHT_FLOOR)."""
    s = np.where(allowed, scores, -np.inf)
    top = s.max()
    return np.where(allowed, np.exp(np.maximum(scores - top, -WEIGHT_FLOOR)), 0.0)


def _logsumexp(x, axis):
    """log(sum(exp(x))) along an axis; -inf where every entry is -inf."""
    top = x.max(axis=axis, keepdims=True)
    top = np.where(np.isfinite(top), top, 0.0)
    with np.errstate(divide='ignore'):
        out = np.log(np.exp(x - top).sum(axis=axis, keepdims=True)) + top
    return np.squeeze(out, axis=axis)


def shares(scores, allowed=None):
    """(log Z, each group's share) for group scores with no marks (or only
    groups ruled out): log Z is the log of the sum, over every split, of
    exp(its four groups' scores added up). For tuning outside the app.

    The same count as _count, done in logs, so every score counts as it is:
    solve's floor on a group's weight (WEIGHT_FLOOR) is right for showing
    an answer, but would bend the likelihood a fit climbs. ValueError if the
    allowed groups make no split of the board."""
    scores = np.asarray(scores, dtype=np.float64)
    allowed = np.ones(NGROUPS, dtype=bool) if allowed is None else np.asarray(allowed, dtype=bool)
    if scores.shape != (NGROUPS,) or allowed.shape != (NGROUPS,):
        raise ValueError(f'scores and allowed must be {NGROUPS} each')
    if not np.isfinite(scores[allowed]).all():
        raise ValueError('scores must be finite')
    s = np.where(allowed, scores, -np.inf)
    log8 = _logsumexp(s[_L8_G] + s[_L8_R], axis=1)
    log12 = _logsumexp(s[_L12_H] + log8[_L12_R], axis=1)
    log_z = float(_logsumexp(s[_FIRST] + log12[_FIRST], axis=0))
    if not np.isfinite(log_z):
        raise ValueError('no split of the board uses only the allowed groups')
    return log_z, np.exp(s + log12 - log_z)


def _rows(a, z8, p):
    """The answer shown: the group with the largest share, then the likeliest
    group given that one, and so on (four group indexes). The first row is
    always the single surest group, the one a player would submit first."""
    g1 = int(np.argmax(p))
    m1 = int(GROUP_MASKS[g1])
    rest = FULL ^ m1
    cand = np.flatnonzero((GROUP_MASKS & m1) == 0)                              # 495
    r8 = _INDEX8[rest ^ GROUP_MASKS[cand]]
    g2 = int(cand[int(np.argmax(a[cand] * z8[r8]))])
    m12 = m1 | int(GROUP_MASKS[g2])
    cand = np.flatnonzero((GROUP_MASKS & m12) == 0)                             # 70
    other = _GROUP_OF[FULL ^ m12 ^ GROUP_MASKS[cand]].astype(np.int64)
    j = int(np.argmax(a[cand] * a[other]))
    g3, g4 = int(cand[j]), int(other[j])
    if p[g4] > p[g3]:
        g3, g4 = g4, g3
    return [g1, g2, g3, g4]


def solve(signals, weights, marks=(), fixed=None, refused=(), names=None, colors=None):
    """The likeliest answer for a board, with how sure each group is.

    signals  Signals for the board.
    weights  NF numbers (DEFAULT_WEIGHTS).
    marks    the player's, in the order made: (four positions, verdict), a
             verdict from MARK_VERDICTS.
    fixed    {mask of a group's four positions: label}: groups known from
             elsewhere, 'checked' (James's answer) or 'players' (confirmed by
             enough players).
    refused  masks of groups players say the game refused.
    names    {mask: category name}: James's names, shown as themes.
    colors   {mask: one of COLORS}: James's colors.

    Constraints apply in order: James's groups, the player's marks, then the
    players' groups and refusals. One that leaves no answer is dropped, so a
    mark that contradicts the ones before it is ignored and reported in
    'dropped' (its index in marks). Returns a dict for the page:
      tiles, known  the board, and which tiles the word data knows
      groups        four rows {tiles, p, label, theme, color, alternatives},
                    known groups first, then surest first
      answer_p      how likely the whole answer is
      mistakes      the player's mistakes kept (each guess once)
      dropped       indexes of marks left out
    """
    fixed = dict(fixed or {})
    names = dict(names or {})
    colors = dict(colors or {})
    tiles = signals.tiles

    # (kind, mask, mark index or None), in order.
    steps = []
    checked = [m for m, label in fixed.items() if label == 'checked']
    steps += [('group', m, None) for m in checked]
    for n, (positions, verdict) in enumerate(marks):
        # Checked as positions, before they become a mask: a repeated
        # position would vanish in one, and five could pass as four.
        g = group_index(positions)
        if g < 0 or verdict not in MARK_VERDICTS:
            raise ValueError('a mark is four different words on the board, and right or wrong')
        steps.append(('group' if verdict == 'right' else 'wrong', int(GROUP_MASKS[g]), n))
    steps += [('group', m, None) for m, label in fixed.items() if label != 'checked']
    steps += [('no', m, None) for m in refused]

    w = np.asarray(weights, dtype=np.float64)
    scores = signals.feats @ w

    def count(c):
        a = _weights(scores, c.allowed) if c.allowed.any() else np.zeros(NGROUPS)
        return (a,) + _count(a)

    cons = _Constraints()
    for kind, mask, _n in steps:
        cons.add(kind, mask)
    kept = steps
    counted = count(cons)
    if counted[-1] <= 0:
        # Replay one at a time, keeping each that still leaves an answer.
        cons, kept = _Constraints(), []
        for step in steps:
            trial = cons.copy()
            trial.add(step[0], step[1])
            if trial.possible():
                cons = trial
                kept.append(step)
        counted = count(cons)
    kept_marks = {n for _kind, _mask, n in kept if n is not None}
    dropped = [n for n in range(len(marks)) if n not in kept_marks]
    kept_groups = {(kind, mask) for kind, mask, _n in kept}
    yours = {mask_of(pos) for n, (pos, verdict) in enumerate(marks) if verdict == 'right' and n in kept_marks}
    players = {m for m, label in fixed.items() if label != 'checked' and ('group', m) in kept_groups}
    checked = {m for m in checked if ('group', m) in kept_groups}
    known = checked | players | yours
    mistakes = len({mask_of(pos) for n, (pos, verdict) in enumerate(marks)
                    if verdict != 'right' and n in kept_marks})

    a, z8, z12, z = counted
    p = _shares(a, z12, z)
    rows = _rows(a, z8, p)
    answer_p = float(np.prod(a[rows]) / z)

    out_groups = []
    for g in rows:
        mask = int(GROUP_MASKS[g])
        if mask in checked:
            label = 'checked'
        elif mask in yours:
            label = 'yours'
        elif mask in players:
            label = 'players'
        elif all(int(GROUP_MASKS[o]) in known for o in rows if o != g):
            label = 'left'
        else:
            label = _label(p[g])
        theme = names.get(mask) or None
        # A partner names the theme only for a group the solver stands behind:
        # on a guess it is as likely to be a coincidence.
        if theme is None and label != 'guess':
            word = signals.partner_word[g]
            if signals.partner_score[g] >= THEME_MIN and word:
                theme = ('___ ' + word.upper()) if signals.partner_after[g] else (word.upper() + ' ___')
        alternatives = []
        if label in ('sure', 'likely', 'guess'):
            rivals = np.flatnonzero((_overlap(mask) == SIZE - 1) & (p >= ALTERNATIVE_MIN))
            rivals = sorted(rivals.tolist(), key=lambda o: -p[o])[:ALTERNATIVES]
            alternatives = [{'tiles': [tiles[t] for t in GROUP_TILES[o]], 'p': round(float(p[o]), 3)}
                            for o in rivals]
        out_groups.append({'tiles': [tiles[t] for t in GROUP_TILES[g]], 'p': round(float(p[g]), 3),
                           'label': label, 'theme': theme, 'color': colors.get(mask),
                           'alternatives': alternatives})
    order = sorted(range(GROUPS), key=lambda i: (LABELS.index(out_groups[i]['label']), i))
    out_groups = [out_groups[i] for i in order]

    return {
        'tiles': list(tiles),
        'known': list(signals.known),
        'groups': out_groups,
        'answer_p': round(answer_p, 3),
        'mistakes': mistakes,
        'dropped': dropped,
    }


def first_pass(signals, weights):
    """The solver's own answer with no marks and nothing known: its four
    groups with their labels, compact, as the admin's Accuracy tab keeps
    it."""
    result = solve(signals, weights)
    return {'groups': [g['tiles'] + [g['label']] for g in result['groups']]}
