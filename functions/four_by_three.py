"""4x3, Hank Green's daily word puzzle: which word is the hub and which pairs
go with it, ranked, with how sure each one is.

A board is nine words. One of them, the hub, is in all four categories; each
of the other eight is in exactly one ("Four categories. Three words each.
One word is in all four."). So an answer is the hub and four pairs, and a
board has only 945 of them: 9 hubs times 105 ways to pair the other 8.
Every one is scored, so there is no search to cut short.

A group (the hub h with the words a and b) is described by FEATURES:
  hub_cos, pair_cos          Numberbatch cosines: h with a plus h with b, and
                             a with b
  hub_syn, pair_syn          WordNet synonyms (any sense): how many of h-a and
                             h-b are, and whether a-b is
  hub_family, pair_family    the same for WordNet families (a main sense's
                             parent and its other kinds)
  partner                    a hidden partner: a word X with "h X", "a X" and
                             "b X" all known pairs (___ BALL), or "X h", "X a"
                             and "X b" (BALL ___), scored by how high X sits in
                             each word's own partner list, so a specific X
                             beats one that follows everything
  partner_weight             the shared partner whose weakest pair with the
                             three is strongest, scored by that pair's weight:
                             it counts an X far down a long list
  sound                      how much closer in meaning the three get with two
                             or three of them swapped for a word that sounds
                             the same (a spelling the data knows)
An answer's features are its four groups' added up, its score is weights .
features, and P(answer) is proportional to exp(score). The weights' size is
the confidence: nothing here divides by a temperature.

The data is the app's own, already in memory for /chainle and /circuits:
functions/chainle.py Data (Numberbatch vectors, WordNet synonyms and
families) and functions/circuits.py Data (directed compound pairs), plus
datasets/sound_alikes.tsv.gz (from CMUdict, scripts/build_sound_alikes.py).
No game data, no network, no LLM.

Marks are what the game said about a player's guess, in the order they made
them (MARK_VERDICTS). Groups known from elsewhere (James's answer, or groups
enough players confirmed) and groups players say the game refused come from
the route. solve() keeps only the answers that fit all of them.

fit() tunes the weights from James's approved answers: each approved board
is one example, his answer the right one of its 945 (a conditional logit).
The route keeps it off (routes/four_by_three.py AUTO_TUNE): on his boards,
weights fit on the others did worse on the one left out than the defaults.

solve() also plans the game for the most points (game_points): the groups
in the order 4x3 pays most for, by their colors when James's answer has
them, else hardest-looking first.
"""

import gzip
import hashlib
import itertools
import re

import numpy as np

TILES = 9
GROUPS = 4
# The game allows a word up to 40 characters (its own puzzle schema).
MAX_TILE_LEN = 40
# What a tile may hold once upper-cased: letters, digits, spaces and a few
# marks. A tile also needs a letter or digit.
_TILE_CHARS = re.compile(r"[A-Z0-9 '&.\-]+")
# The words in a tile, for the word data.
_PARTS = re.compile(r"[a-z]+")

FEATURES = ('hub_cos', 'pair_cos', 'hub_syn', 'pair_syn', 'hub_family', 'pair_family', 'partner',
            'partner_weight', 'sound')
NF = len(FEATURES)
# The weights the solver uses (fit can tune them, but the route keeps these:
# tuned ones did worse on boards they weren't fit on). The first seven were
# set with scripts/backtest_four_by_three.py on made-up boards, and are
# cautious on purpose: James's real 11-20 board scored two wrong groups high
# with sharper ones. The last two count like the features they resemble
# (partner, and the cosines), set before they were measured on his answers.
DEFAULT_WEIGHTS = (10.0, 10.0, 3.0, 3.0, 2.0, 2.0, 5.0, 5.0, 10.0)
# The plan's hardest-looking-first order reads only the features up to
# partner: the wordplay ones after it would make 4x3's hardest groups (a
# shared partner, sound-alikes) look easy.
PLAN_FEATURES = FEATURES.index('partner') + 1

# A group's label from its share of the answers that fit (see solve).
SURE_P = 0.9
LIKELY_P = 0.6
# Help's "Narrow it down": the likeliest hubs, always this many (a hint, so
# even when the solver is sure of one; the page lists them alphabetically).
HUB_CANDIDATES = 3
# An unsure group's alternatives: other pairs for one of its words, at most
# this many, each with at least this share.
ALTERNATIVES = 3
ALTERNATIVE_MIN = 0.02

# Hidden partners: each tile keeps its PARTNERS_KEPT strongest partners on
# each side; X's score in a word's list is 1 / (1 + rank / PARTNER_RANK_SCALE).
PARTNERS_KEPT = 300
PARTNER_RANK_SCALE = 5.0
# A group's best partner shows as its theme ("___ BALL") from this score up:
# X is within about the top 7 partners of all three words.
THEME_MIN = 0.4
# partner_weight is the weakest pair's weight over this: functions/circuits.py
# pair weights run 0 to 255 / W_SCALE, about 8.
PARTNER_WEIGHT_FULL = 8.0

# What a player can say the game did with a guess, in the page's words:
#   right      4x3 took the three words: a group
#   one_away   "One away!": some group not yet solved holds two of them
#   not_close  "Not even close": no group not yet solved holds two of them
#   missed     one of those two, the player isn't sure which (didn't see it,
#              or doesn't remember): only that the three aren't a group
#   hub        one word: the player called it the hub, and it was
# 'no' (a group players say the game refused) says what 'missed' does, and
# is the route's, never a player's.
MARK_VERDICTS = ('right', 'one_away', 'not_close', 'missed', 'hub')
# Labels, in the order the page lists groups.
LABELS = ('checked', 'players', 'yours', 'left', 'sure', 'likely', 'guess')

# How 4x3 scores a won game, from its Scoring page
# (hankgreen.com/fourbythree/scoring), checked against how the game plays,
# 2026-11-21. A win starts at WIN. A mistake costs MISS, or MISS_LATE once
# two groups are solved, and MAX_MISSES of them lose the game, unless the
# player called the hub right (then mistakes cost nothing). The hub tapped
# first in every guess adds HUB_FIRST. The first group solved adds
# PURPLE_FIRST if it is purple, BLUE_FIRST if blue, and solving them in
# BEST_ORDER adds REVERSE_RAINBOW. No mistakes, the hub first and BEST_ORDER
# make a perfect game, which 4x3 scores PERFECT whatever the rest adds up to.
# Then a game in the fewest taps (each guess's three words, nothing else)
# adds TAPS_BONUS, and the streak a point a day. The game's clock bonus is
# left out on purpose: a perfect game is PERFECT at any speed, and this page
# never tells players to hurry.
COLORS = ('yellow', 'green', 'blue', 'purple')      # easiest first, as 4x3 ranks them
BEST_ORDER = ('purple', 'blue', 'green', 'yellow')
WIN = 100
MISS = 15
MISS_LATE = 30
MAX_MISSES = 3
HUB_FIRST = 20
PURPLE_FIRST = 15
BLUE_FIRST = 5
REVERSE_RAINBOW = 30
PERFECT = 200
TAPS_BONUS = 5


class BoardError(ValueError):
    pass


# --- the 945 answers -------------------------------------------------------------

def _matchings(items):
    """Every way to split `items` (an even-length tuple) into pairs."""
    if not items:
        yield ()
        return
    first = items[0]
    for k in range(1, len(items)):
        rest = items[1:k] + items[k + 1:]
        for m in _matchings(rest):
            yield ((first, items[k]),) + m


# The 252 groups: (hub, a, b) by tile position, a < b, neither the hub.
GROUP_LIST = tuple((h, a, b) for h in range(TILES)
                   for a, b in itertools.combinations([i for i in range(TILES) if i != h], 2))
GROUP_INDEX = {g: n for n, g in enumerate(GROUP_LIST)}
# Each group's tiles as a 9-bit mask (the hub's bit too).
GROUP_MASKS = np.array([(1 << h) | (1 << a) | (1 << b) for h, a, b in GROUP_LIST], dtype=np.int64)
_ANSWERS = [(h, tuple(GROUP_INDEX[(h,) + p] for p in m))
            for h in range(TILES) for m in _matchings(tuple(i for i in range(TILES) if i != h))]
ANSWER_HUB = np.array([h for h, _g in _ANSWERS], dtype=np.int64)
ANSWER_GROUPS = np.array([g for _h, g in _ANSWERS], dtype=np.int64)     # (945, 4)
ANSWER_MASKS = GROUP_MASKS[ANSWER_GROUPS]                                  # (945, 4)
_ANSWER_BY_GROUPS = {tuple(sorted(g)): n for n, (_h, g) in enumerate(_ANSWERS)}
# Set bits in each 9-bit number: how many of a guess's tiles a group holds.
_POP = np.array([bin(n).count('1') for n in range(1 << TILES)], dtype=np.int64)
ANSWERS = len(_ANSWERS)


def mask_of(positions):
    out = 0
    for p in positions:
        out |= 1 << p
    return out


def answer_index(hub, pairs):
    """The answer with this hub (a position) and these four pairs (positions),
    or None if they aren't one."""
    try:
        groups = tuple(sorted(GROUP_INDEX[(hub,) + tuple(sorted(p))] for p in pairs))
    except (KeyError, TypeError):
        return None
    return _ANSWER_BY_GROUPS.get(groups)


# --- the board ---------------------------------------------------------------------

def clean_tile(text):
    """A tile as the game shows it: upper case, spaces collapsed. '' if it
    can't be one."""
    if not isinstance(text, str):
        return ''
    tile = ' '.join(text.upper().split())
    if (not tile or len(tile) > MAX_TILE_LEN or not _TILE_CHARS.fullmatch(tile)
            or not any(c.isalnum() for c in tile)):
        return ''
    return tile


def parse_board(tiles):
    """The nine tiles (clean_tile), in the order given, or BoardError."""
    if not isinstance(tiles, (list, tuple)) or len(tiles) != TILES:
        raise BoardError('a board is 9 words')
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
    """What makes two boards the same: their nine words, in any order (the
    game shuffles every player's board)."""
    return hashlib.sha1('|'.join(sorted(tiles)).encode()).hexdigest()


# --- what the data says about a board ---------------------------------------------

def _tile_parts(tile):
    """The words in a tile, lower case. None for a tile with a digit in it:
    the word data has no numbers, and its letters alone (the X of 4X4)
    would stand for some other word."""
    if any(c.isdigit() for c in tile):
        return []
    return _PARTS.findall(tile.lower())


def _word_ids(words, tile):
    """The word data's ids for a tile: the tile itself, or for a word the
    data lacks, its singular (PEARS -> PEAR); for a tile of several words,
    each word it knows."""
    parts = _tile_parts(tile)
    if len(parts) == 1:
        word = parts[0]
        i = words.id(word)
        if i < 0:
            for end, base in (('ies', 'y'), ('es', ''), ('s', '')):
                if word.endswith(end) and len(word) > len(end) + 2:
                    i = words.id(word[:-len(end)] + base)
                    if i >= 0:
                        break
        return [i] if i >= 0 else []
    return [i for i in (words.id(p) for p in parts) if i >= 0]


def _unit_vector(words, ids):
    """The mean of the words' unit vectors, at unit length, or None."""
    if not ids:
        return None
    vec = words.vec[ids].astype(np.float64) * np.asarray(words.scale[ids], dtype=np.float64)[:, None]
    mean = vec.mean(axis=0)
    norm = np.linalg.norm(mean)
    return mean / norm if norm > 0 else None


def _side(pairs, ids, weights):
    """One side of a tile, as ({partner id: rank}, {partner id: pair
    weight}): the partners that could be a category's shared word (the
    data's answer flag drops fragments like ING), the PARTNERS_KEPT
    strongest by rank and every one by weight."""
    ids = np.asarray(ids)
    weights = np.asarray(weights, dtype=np.float64)
    flags = getattr(pairs, 'flags', None)
    if flags is not None and len(ids):
        keep = (np.asarray(flags)[ids] & 1) > 0
        ids, weights = ids[keep], weights[keep]
    order = np.argsort(-weights, kind='stable')[:PARTNERS_KEPT]
    return {int(ids[j]): r for r, j in enumerate(order)}, dict(zip(ids.tolist(), weights.tolist()))


def _partner_sides(pairs, tile):
    """(after, before), each a _side: the words that can follow the tile and
    the words that can come before it. The tile as a whole if the data knows
    it (ICE CREAM), else its last word for what follows and its first for
    what comes before."""
    parts = _tile_parts(tile)
    if pairs is None or not parts:
        return ({}, {}), ({}, {})
    unit = pairs.id(tile)
    last = unit if unit >= 0 else (pairs.id(parts[-1]) if parts else -1)
    first = unit if unit >= 0 else (pairs.id(parts[0]) if parts else -1)
    after = _side(pairs, *pairs.follows(last)) if last >= 0 else ({}, {})
    before = _side(pairs, *pairs.precedes(first)) if first >= 0 else ({}, {})
    return after, before


def _best_partner(sides):
    """(score, partner id, after) for three tiles' sides (see _partner_sides):
    the shared partner whose worst rank among them is best."""
    best = (0.0, -1, True)
    for k, after in ((0, True), (1, False)):
        lists = [s[k][0] for s in sides]
        common = set(lists[0]).intersection(lists[1], lists[2])
        for x in common:
            score = min(1.0 / (1.0 + lst[x] / PARTNER_RANK_SCALE) for lst in lists)
            if score > best[0]:
                best = (score, x, after)
    return best


def _strongest_partner(sides):
    """partner_weight for three tiles' sides (see _partner_sides): of the
    partners they share, the one whose weakest pair with them is strongest,
    that pair's weight over PARTNER_WEIGHT_FULL. A partner far down a long
    list still counts here, where _best_partner's ranks would bury it."""
    best = 0.0
    for k in (0, 1):
        maps = sorted((s[k][1] for s in sides), key=len)
        for x, w in maps[0].items():
            if x in maps[1] and x in maps[2]:
                best = max(best, min(w, maps[1][x], maps[2][x]))
    return best / PARTNER_WEIGHT_FULL


def load_sound_alikes(path):
    """{word: words that sound the same}, from datasets/sound_alikes.tsv.gz
    (scripts/build_sound_alikes.py): a line a word, then a tab and its
    sound-alikes, space-separated."""
    out = {}
    with gzip.open(path, 'rt', encoding='utf-8') as fh:
        for line in fh:
            word, _, alikes = line.rstrip('\n').partition('\t')
            if word and alikes.strip():
                out[word] = tuple(alikes.split())
    return out


def _sound_alike_vectors(words, sounds, tiles):
    """Each tile's sound-alikes as unit vectors: for a tile of one word, the
    words `sounds` ({word: words}) says sound the same that the word data
    knows; none for other tiles."""
    out = []
    for t in tiles:
        parts = _tile_parts(t)
        alikes = (sounds or {}).get(parts[0], ()) if len(parts) == 1 else ()
        vecs = (_unit_vector(words, _word_ids(words, a)) for a in alikes)
        out.append([v for v in vecs if v is not None])
    return out


def _sound_gain(vecs, alikes):
    """sound for three tiles: how much more their three cosines add up to
    with two or three of them swapped for a sound-alike (FLOUR: FLOWER),
    floored at 0. vecs: the tiles' unit vectors; alikes: their sound-alikes'
    (_sound_alike_vectors). One swap alone is no sign: any word has a
    sound-alike near something."""
    if any(v is None for v in vecs) or sum(1 for a in alikes if a) < 2:
        return 0.0

    def total(vs):
        return float(vs[0] @ vs[1] + vs[0] @ vs[2] + vs[1] @ vs[2])
    base = total(vecs)
    best = 0.0
    options = [[(v, 0)] + [(alike, 1) for alike in a] for v, a in zip(vecs, alikes)]
    for combo in itertools.product(*options):
        if sum(swapped for _v, swapped in combo) >= 2:
            best = max(best, total([v for v, _swapped in combo]) - base)
    return best


class Signals:
    """One board's 252 groups: FEATURES (feats, a (252, NF) array), the best
    hidden partner of each group's three tiles (partner_of), and which tiles
    the word data knows (known)."""

    def __init__(self, tiles, feats, partner_of, known):
        self.tiles = tuple(tiles)
        self.feats = feats
        self.partner_of = partner_of      # group index -> (score, word, after)
        self.known = known

    @classmethod
    def build(cls, tiles, words, pairs=None, sounds=None):
        """tiles: the nine (parse_board). words: functions/chainle.py Data.
        pairs: functions/circuits.py Data, or None (no partners then).
        sounds: {word: words that sound the same} (load_sound_alikes), or
        None (no sound-alikes then)."""
        ids = [_word_ids(words, t) for t in tiles]
        vecs = [_unit_vector(words, i) for i in ids]
        known = [v is not None for v in vecs]
        cos = np.zeros((TILES, TILES))
        for x, y in itertools.combinations(range(TILES), 2):
            if vecs[x] is not None and vecs[y] is not None:
                cos[x, y] = cos[y, x] = float(vecs[x] @ vecs[y])
        # Synonyms and families only for a tile that is one word the data knows.
        single = [i[0] if len(i) == 1 and len(_tile_parts(t)) == 1 else -1
                  for i, t in zip(ids, tiles)]
        syn = [set(words.synonyms(i).tolist()) if i >= 0 else set() for i in single]
        fam = [set(words.related(i).tolist()) if i >= 0 else set() for i in single]
        same_syn = np.zeros((TILES, TILES))
        same_fam = np.zeros((TILES, TILES))
        for x, y in itertools.combinations(range(TILES), 2):
            if single[x] >= 0 and single[y] >= 0:
                same_syn[x, y] = same_syn[y, x] = float(single[y] in syn[x] or single[x] in syn[y])
                same_fam[x, y] = same_fam[y, x] = float(single[y] in fam[x] or single[x] in fam[y])

        sides = [_partner_sides(pairs, t) for t in tiles]
        alikes = _sound_alike_vectors(words, sounds, tiles)
        by_set = {}
        for trio in itertools.combinations(range(TILES), 3):
            three = [sides[i] for i in trio]
            score, x, after = _best_partner(three)
            by_set[trio] = ((score, pairs.word(x) if x >= 0 else '', after), _strongest_partner(three),
                            _sound_gain([vecs[i] for i in trio], [alikes[i] for i in trio]))

        feats = np.zeros((len(GROUP_LIST), NF))
        partner_of = {}
        for n, (h, a, b) in enumerate(GROUP_LIST):
            partner, strongest, sound = by_set[tuple(sorted((h, a, b)))]
            partner_of[n] = partner
            feats[n] = (cos[h, a] + cos[h, b], cos[a, b],
                        same_syn[h, a] + same_syn[h, b], same_syn[a, b],
                        same_fam[h, a] + same_fam[h, b], same_fam[a, b],
                        partner[0], strongest, sound)
        return cls(tiles, feats, partner_of, known)

    def answer_features(self):
        """(945, NF): each answer's four groups' features, added up."""
        return self.feats[ANSWER_GROUPS].sum(axis=1)


# --- what fits the marks ------------------------------------------------------------

def _is_group(mask):
    return (ANSWER_MASKS == mask).any(axis=1)


def _unsolved_holding(mask, solved, at_least):
    """Each answer: does a group of it, not among `solved` (masks), hold at
    least `at_least` of the mask's tiles?"""
    holds = _POP[ANSWER_MASKS & mask] >= at_least
    if solved:
        holds &= ~np.isin(ANSWER_MASKS, list(solved))
    return holds.any(axis=1)


def _fits(kind, mask, solved=()):
    """Which of the 945 answers a constraint allows."""
    if kind == 'group':
        return _is_group(mask)
    if kind in ('no', 'missed'):
        return ~_is_group(mask)
    if kind == 'hub':
        return ANSWER_HUB == mask.bit_length() - 1
    if kind == 'one_away':
        # Not a group, so no group holds all three: "two" is exactly two.
        return ~_is_group(mask) & _unsolved_holding(mask, solved, 2)
    if kind == 'not_close':
        return ~_is_group(mask) & ~_unsolved_holding(mask, solved, 2)
    raise ValueError(kind)


def _label(p):
    return 'sure' if p >= SURE_P else 'likely' if p >= LIKELY_P else 'guess'


# --- the most points ------------------------------------------------------------------

def game_points(order=None, misses_at=(), called=False):
    """What 4x3 scores a won game before the streak, when every guess starts
    with the hub and no other word is tapped.

    order      the four groups' colors in the order solved, or None if they
               aren't known (then no order bonus counts)
    misses_at  for each mistake, how many groups were solved when it was made
    called     the player called the hub right

    None for a game the mistakes have lost.
    """
    misses_at = list(misses_at)
    if not called and len(misses_at) >= MAX_MISSES:
        return None
    points = WIN + HUB_FIRST
    if not called:
        points -= sum(MISS_LATE if solved >= 2 else MISS for solved in misses_at)
    if order:
        order = tuple(order)
        points += PURPLE_FIRST if order[0] == 'purple' else BLUE_FIRST if order[0] == 'blue' else 0
        if order == BEST_ORDER:
            points += REVERSE_RAINBOW
            if not misses_at:
                points = PERFECT
    if not misses_at:
        points += TAPS_BONUS
    return points


def _plan(groups, solved_order, colors, difficulty, misses_at, called):
    """The order to solve an answer's groups (GROUP_LIST indexes) in for the
    most points, and what it scores. The groups the player has solved come
    first, as they solved them. The rest go purple, blue, green, yellow when
    James's colors cover the answer, else hardest-looking first: the
    group the data sees the least link in (`difficulty`, lowest first),
    which also puts the shakiest guesses where a miss costs MISS, not
    MISS_LATE. Returns solve()'s 'plan', with 'order' as GROUP_LIST indexes
    and 'solved' (how many of them the player has) and 'started' (a guess
    made) for the page's wording."""
    mask = {g: int(GROUP_MASKS[g]) for g in groups}
    known = all(mask[g] in colors for g in groups)
    done = [g for m in solved_order for g in groups if mask[g] == m]
    rest = [g for g in groups if g not in done]
    if known:
        rest.sort(key=lambda g: BEST_ORDER.index(colors[mask[g]]))
    else:
        rest.sort(key=lambda g: (difficulty(g), g))
    order = done + rest
    if known:
        sequence = tuple(colors[mask[g]] for g in order)
    else:
        # If the guess is right. Once a group is solved, its color is the
        # player's to see, not the solver's: no points to promise.
        sequence = None if done else BEST_ORDER
    points = game_points(sequence, misses_at, called) if sequence else None
    return {'order': order, 'colors': 'checked' if known else 'guess', 'points': points,
            'floor': game_points(None, misses_at, called),
            'perfect': points is not None and sequence == BEST_ORDER and not misses_at,
            'solved': len(done), 'started': bool(done or misses_at)}


def solve(signals, weights, marks=(), fixed=None, refused=(), names=None, colors=None):
    """The likeliest answer for a board, with how sure each part is.

    signals  Signals for the board.
    weights  NF numbers (the tuned ones, or DEFAULT_WEIGHTS).
    marks    the player's, in the order made: (positions, verdict), with
             three positions for a group verdict and one for 'hub'.
    fixed    {mask of a group's three positions: label}: groups known from
             elsewhere, 'checked' (James's answer) or 'players' (confirmed by
             enough players).
    refused  masks of groups players say the game refused.
    names    {mask: category name}: James's names, shown as themes.
    colors   {mask: one of COLORS}: James's colors, for the plan.

    Constraints apply in order: James's groups, the player's marks, then the
    players' groups and refusals. One that leaves no answer is dropped, so a
    mark that contradicts the ones before it is ignored and reported in
    'dropped' (its index in marks). Returns a dict for the page (see the
    end of this function); positions are the board's, words as tiles.
    hub's 'proven' is the hub the player's own marks settle, with nothing
    from James or other players: every answer those marks allow has it. Two
    right groups always do. None until then, and None if it isn't the hub
    shown (James's answer says another): one of the two is a mistake.
    'plan' is the game for the most points (_plan): 'order' (indexes into
    'groups', the player's solved ones first), 'colors' ('checked' when
    James's colors set the order, else 'guess'), 'points' (what it scores
    if it's right; None for a guess once the player has solved a group),
    'floor' (with no order bonus), both None once the player's misses have
    lost the game, 'perfect' (points are a perfect game's), 'solved' and
    'started' (see _plan).
    """
    fixed = dict(fixed or {})
    names = dict(names or {})
    colors = dict(colors or {})
    tiles = signals.tiles
    alive = np.ones(ANSWERS, dtype=bool)
    dropped = []

    def apply(kind, mask, solved=()):
        nonlocal alive
        allowed = alive & _fits(kind, mask, solved)
        if allowed.any():
            alive = allowed
            return True
        return False

    # What the player's marks say on their own, for hub 'proven': the same
    # marks, with none of James's groups under them, so one that contradicts
    # his answer still counts here.
    own = np.ones(ANSWERS, dtype=bool)
    own_solved = set()

    def apply_own(verdict, mask):
        nonlocal own
        kind = 'group' if verdict == 'right' else verdict
        allowed = own & _fits(kind, mask, frozenset(own_solved))
        if allowed.any():
            own = allowed
            if verdict == 'right':
                own_solved.add(mask)

    checked = {m for m, label in fixed.items() if label == 'checked'}
    for mask in checked:
        apply('group', mask)
    yours, solved = set(), set()
    # For the plan: the groups in the order the player solved them, how many
    # were solved at each miss (one per guess), and a right hub call.
    solved_order, misses_at, missed, called = [], [], set(), False
    for n, (positions, verdict) in enumerate(marks):
        mask = mask_of(positions)
        apply_own(verdict, mask)
        if verdict == 'right':
            ok = apply('group', mask)
            if ok:
                if mask not in solved:
                    solved_order.append(mask)
                yours.add(mask)
                solved.add(mask)
        elif verdict == 'hub':
            ok = apply('hub', mask)
            called = called or ok
        else:
            ok = apply(verdict, mask, frozenset(solved))
            if ok and mask not in missed:
                missed.add(mask)
                misses_at.append(len(solved))
        if not ok:
            dropped.append(n)
    players = set()
    for mask, label in fixed.items():
        if label != 'checked' and apply('group', mask):
            players.add(mask)
    for mask in refused:
        apply('no', mask)

    w = np.asarray(weights, dtype=np.float64)
    scores = signals.answer_features() @ w
    s = np.where(alive, scores, -np.inf)
    p = np.exp(s - s.max())
    p /= p.sum()
    hub_p = np.bincount(ANSWER_HUB, weights=p, minlength=TILES)
    group_p = np.bincount(ANSWER_GROUPS.ravel(), weights=np.repeat(p, GROUPS), minlength=len(GROUP_LIST))

    top = int(np.argmax(p))
    hub = int(ANSWER_HUB[top])
    groups = [int(g) for g in ANSWER_GROUPS[top]]
    known = checked | players | yours
    hub_forced = bool(np.all(ANSWER_HUB[alive] == hub))

    out_groups = []
    for g in groups:
        h, a, b = GROUP_LIST[g]
        mask = int(GROUP_MASKS[g])
        if mask in checked:
            label = 'checked'
        elif mask in yours:
            label = 'yours'
        elif mask in players:
            label = 'players'
        elif all(int(GROUP_MASKS[o]) in known for o in groups if o != g):
            label = 'left'
        else:
            label = _label(group_p[g])
        theme = names.get(mask) or None
        # A partner names the theme only for a group the solver stands behind:
        # on a guess it is as likely to be a coincidence (BLACK sand...).
        if theme is None and label != 'guess':
            score, word, after = signals.partner_of[g]
            if score >= THEME_MIN and word:
                theme = ('___ ' + word.upper()) if after else (word.upper() + ' ___')
        alternatives = []
        if label in ('sure', 'likely', 'guess'):
            rivals = [o for o, (oh, oa, ob) in enumerate(GROUP_LIST)
                      if oh == h and o != g and len({oa, ob} & {a, b}) == 1 and group_p[o] >= ALTERNATIVE_MIN]
            rivals.sort(key=lambda o: -group_p[o])
            alternatives = [{'pair': [tiles[GROUP_LIST[o][1]], tiles[GROUP_LIST[o][2]]],
                             'p': round(float(group_p[o]), 3)} for o in rivals[:ALTERNATIVES]]
        out_groups.append((g, {'tiles': [tiles[h], tiles[a], tiles[b]], 'pair': [tiles[a], tiles[b]],
                               'p': round(float(group_p[g]), 3), 'label': label, 'theme': theme,
                               'color': colors.get(mask), 'alternatives': alternatives}))
    out_groups.sort(key=lambda x: (LABELS.index(x[1]['label']), -x[1]['p']))
    listed = [g for g, _out in out_groups]
    out_groups = [out for _g, out in out_groups]
    group_score = signals.feats[:, :PLAN_FEATURES] @ w[:PLAN_FEATURES]
    plan = _plan(listed, solved_order, colors, lambda g: group_score[g], misses_at, called)
    plan['order'] = [listed.index(g) for g in plan['order']]

    if hub_forced and checked:
        hub_label = 'checked'
    elif hub_forced and (yours or any(verdict == 'hub' for n, (_pos, verdict) in enumerate(marks)
                                      if n not in dropped)):
        hub_label = 'yours'
    elif hub_forced and players:
        hub_label = 'players'
    else:
        hub_label = _label(hub_p[hub])
    own_hubs = np.unique(ANSWER_HUB[own])
    proven = tiles[hub] if own_hubs.tolist() == [hub] else None
    order = sorted(range(TILES), key=lambda i: -hub_p[i])
    candidates = [[tiles[i], round(float(hub_p[i]), 3)] for i in order[:HUB_CANDIDATES]]
    return {
        'tiles': list(tiles),
        'known': list(signals.known),
        'hub': {'tile': tiles[hub], 'p': round(float(hub_p[hub]), 3), 'label': hub_label,
                'candidates': candidates, 'proven': proven},
        'groups': out_groups,
        'plan': plan,
        'answer_p': round(float(p[top]), 3),
        'answers_left': int(alive.sum()),
        'dropped': dropped,
    }


def first_pass(signals, weights):
    """The solver's own answer with no marks and nothing known: hub and
    groups with their labels, and its guess at the order for the most points
    (indexes into groups), compact, as the admin's Accuracy tab keeps it."""
    result = solve(signals, weights)
    return {'hub': result['hub']['tile'], 'hub_label': result['hub']['label'],
            'groups': [[g['pair'][0], g['pair'][1], g['label']] for g in result['groups']],
            'order': result['plan']['order']}


# --- tuning from James's answers ------------------------------------------------------

# How hard fit() pulls toward the prior weights: about this many boards' worth
# of evidence (see scripts/backtest_four_by_three.py).
PRIOR_STRENGTH = 2.0
FIT_STEPS = 40


def _objective(w, examples, prior, strength):
    total = 0.5 * strength * float(np.sum((w - prior) ** 2))
    for feats, right in examples:
        s = feats @ w
        m = s.max()
        total += m + float(np.log(np.exp(s - m).sum())) - s[right]
    return total


def _downhill(w, step, f, examples, prior, strength):
    """(weights, objective): w - size * step, kept at 0 or above, for the
    largest size of 1, 1/2, 1/4... that lowers the objective below f, or
    (None, f) if none down to 1e-4 does."""
    size = 1.0
    while size > 1e-4:
        candidate = np.maximum(w - size * step, 0.0)
        fc = _objective(candidate, examples, prior, strength)
        if fc < f - 1e-12:
            return candidate, fc
        size *= 0.5
    return None, f


def fit(examples, prior=DEFAULT_WEIGHTS, strength=PRIOR_STRENGTH, steps=FIT_STEPS):
    """The weights that make the right answers most likely, pulled toward
    `prior` (a conditional logit with an L2 pull, solved by Newton steps;
    weights stay at 0 or above). examples: [(answer features (945, NF),
    index of the right answer)]. Never worse than `prior` on its own
    objective."""
    prior = np.asarray(prior, dtype=np.float64)
    w = prior.copy()
    if not examples:
        return w
    f = _objective(w, examples, prior, strength)
    for _ in range(steps):
        grad = strength * (w - prior)
        hess = strength * np.eye(NF)
        for feats, right in examples:
            s = feats @ w
            p = np.exp(s - s.max())
            p /= p.sum()
            mean = p @ feats
            grad += mean - feats[right]
            centered = feats - mean
            hess += (centered * p[:, None]).T @ centered
        # A weight at 0 that the slope pushes lower stays there, and the
        # Newton step is for the others: a full one, cut off at 0, can fail
        # to go downhill at all while the weights pull on each other.
        free = ~((w <= 0.0) & (grad > 0.0))
        candidate, fc = None, f
        if free.any():
            step = np.zeros(NF)
            step[free] = np.linalg.solve(hess[np.ix_(free, free)], grad[free])
            candidate, fc = _downhill(w, step, f, examples, prior, strength)
        if candidate is None:
            # Then a plain slope step (scaled by the Hessian's diagonal); only
            # if that can't go downhill either are these the best weights.
            candidate, fc = _downhill(w, grad / np.diag(hess), f, examples, prior, strength)
            if candidate is None:
                break
        done = f - fc < 1e-9
        w, f = candidate, fc
        if done:
            break
    return w


def weights_code(weights):
    """A short code for a set of weights, part of the route's solver_version."""
    return hashlib.sha1(np.asarray(weights, dtype=np.float64).round(6).tobytes()).hexdigest()[:8]
