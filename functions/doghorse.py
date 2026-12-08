"""DogHorse: the game's math (routes/doghorse.py serves /doghorse).

DogHorse is James's own daily word game. Each day has a key word, on the
board all five rounds, with new words beside it: two in rounds 1 and 2,
three in rounds 3 and 4 and four in round 5, each round a board of its own.
The player drags the words so related words sit close together and unrelated
words far apart, and each round scores 0-20, to one decimal: 100 a day.

Scoring looks at the order of the line lengths, never their sizes. Take two
lines whose word pairs differ clearly in closeness: the closer pair's line
must be the shorter one, by a margin that grows with the difference. Going
further than that is free. Players exaggerate (the data's longest line is
only 2-3 times its shortest), and they lose nothing for it. The board's size,
a turn, a mirror image or a shift change nothing either, so a phone, a tablet
and a PC score the same arrangement the same way.

Five points on a flat board can't show every comparison of their ten lines
at full margin. So each puzzle keeps a reference map per round (fit_flat, worked out
once when James approves it), and a comparison never asks for more than
SHOWN_SHARE of the gap that map shows; one the map can't show at all isn't
scored. Copying the reference always earns the top score.

Closeness is the cosine of two words' vectors in ConceptNet Numberbatch, the
Chainle data (datasets/chainle_data.npz, CC BY-SA 4.0). Google's word2vec,
the Semantle data, is a second opinion: a comparison the two models put the
other way round is never scored, so a player is never marked down on a call
the data itself can't agree on.

Nothing here touches Flask or the database.
"""

import math
import re
from collections import namedtuple
from itertools import combinations

import numpy as np

from functions import chainle as ch
from functions import semantle as sm

# New words beside the key word in rounds 1 to 5. James calls it the key
# word, and so do the page and this code.
NEW_WORDS = (2, 2, 3, 3, 4)
ROUND_SIZES = tuple(1 + n for n in NEW_WORDS)   # words on the board: 3, 3, 4, 4 and 5
# A round's top score: five rounds make 100 a day.
ROUND_POINTS = 20
# The lines joining a board's words, the key word (0) first: a board of n
# words has the first lines_for(n) of these.
PAIRS = ((0, 1), (0, 2), (1, 2), (0, 3), (1, 3), (2, 3), (0, 4), (1, 4), (2, 4), (3, 4))


def lines_for(n):
    """How many lines join n words."""
    return n * (n - 1) // 2


##### scoring #####

# A comparison is scored when one pair's closeness beats another's by more
# than GAP (cosine). A smaller difference is a tie: either order is fine.
GAP = 0.08
# The margin a scored comparison needs to earn in full: the longer line at
# least (1 + margin) times the shorter, from MARGIN_LOW for a difference just
# over GAP up to MARGIN_HIGH once the difference reaches MARGIN_FULL_AT.
MARGIN_LOW, MARGIN_HIGH, MARGIN_FULL_AT = 0.10, 0.50, 0.50
# Each comparison counts by its difference in closeness, up to WEIGHT_CAP,
# so the obvious ones (related against unrelated) don't drown the subtle ones.
WEIGHT_CAP = 0.30
# With a reference map: a comparison the map shows by a length ratio under
# 1 + SHOWN_MIN isn't scored, and none needs more than SHOWN_SHARE of what
# the map shows.
SHOWN_MIN = 0.05
SHOWN_SHARE = 0.7
# What a comparison earns when its two lines are the same length; it runs in
# a straight line from 0 (the wrong way round by the full margin) through
# this to 1 (the right way by the full margin), so a near miss earns some.
TIE_CREDIT = 0.5
# A round's score is ROUND_POINTS x (the share of the comparisons' weight it
# earns) to this power, to one decimal. Random dragging earns about half the
# weight, and nearly any sensible map 85% or more, so a straight share would
# bunch every player at the top; the curve spreads them out (random averages
# about 39% of the top) and keeps the top score for a map that gets everything.
SCORE_CURVE = 1.5
# A line gets a mark when the comparisons it's in lose more than this share
# of their weight in one direction (all asking it to be shorter, or all
# longer). Below it, the line is fine as it is; so is a line pulled both
# ways, since no arrow would help.
MARK_SHARE = 0.15

# Points are fractions of a square board (0-1 across and down), the same on
# every screen. No two may sit closer than MIN_SPACING.
MIN_SPACING = 0.05

# The scoring version: everything above that decides a score (GAP, the
# margins and SHOWN_* caps, WEIGHT_CAP, TIE_CREDIT, SCORE_CURVE, MARK_SHARE)
# plus what check() stores for a puzzle: the cosines from the data files and
# each round's reference map (fit_flat, its seed and settings). Change any of
# it in a way that moves a score and that's a new version. Every stored puzzle
# records the version it was checked under (`v`), and only a puzzle of a
# version in SCORED_VERSIONS is scored: an older one needs its version's rules
# kept beside the new ones, never a silent change.
# Version 1 left a phrase the data puts far apart (DOG-HOUSE, BAT-CAVE)
# unscored. Version 2 (2026-12-05) scored every line by the data, like
# Chainle's closeness (James: "all lines have to be scored"), over three
# rounds of 0-100. Version 3 (2026-12-06) is five rounds of 0-20, to one
# decimal, the same rules on each board. Every queued puzzle was checked
# again as version 3, so the older versions' rules are gone.
# Scores are a pure function of the player's points and the stored puzzle:
# no judgment of James's or an AI's goes into a distance, only into which
# words make a puzzle.
SCORING_VERSION = 3
SCORED_VERSIONS = (3,)


def puzzle_version(puzzle):
    """The scoring version a stored puzzle was checked under; None for one
    that doesn't say, which is never scored."""
    return puzzle.get('v')


Rule = namedtuple('Rule', 'shorter longer weight need')


def _margin(gap):
    t = min(max((gap - GAP) / (MARGIN_FULL_AT - GAP), 0.0), 1.0)
    return MARGIN_LOW + (MARGIN_HIGH - MARGIN_LOW) * t


def rules(nb, w2v, n, ref=None):
    """The comparisons scored on a board of n words.

    nb and w2v are its lines' cosines (at least lines_for(n) of them), in
    PAIRS order, from Numberbatch and word2vec. w2v may be None, or hold None for a line whose words
    word2vec doesn't know: those lines have no second opinion. ref is the
    round's reference map (n points), which caps each margin at what it
    shows; without it, the margins are the data's own. Each Rule says line
    `shorter` must be shorter than line
    `longer`; `need` is the log of the length ratio that earns it in full,
    `weight` how much it counts.
    """
    out = []
    k = lines_for(n)
    shown = np.log(line_lengths(ref, n)) if ref is not None else None
    for p in range(k):
        for q in range(k):
            gap = nb[p] - nb[q]
            # A tie is judged at the cosines' stored precision, so a difference
            # of exactly GAP (0.38 - 0.30) is one, never 0.08000000000000002.
            # The weight and margin keep the raw gap: rounding it moves stored
            # puzzles' reference maps when they're checked again.
            if round(gap, 4) <= GAP:
                continue
            if w2v is not None and w2v[p] is not None and w2v[q] is not None and w2v[p] < w2v[q]:
                continue   # word2vec puts these two the other way round: never scored
            need = math.log1p(_margin(gap))
            if shown is not None:
                seen = float(shown[q] - shown[p])
                if seen < math.log1p(SHOWN_MIN):
                    continue   # the flat map can't show this one
                need = min(need, SHOWN_SHARE * seen)
            out.append(Rule(p, q, min(gap, WEIGHT_CAP), need))
    return out


def line_lengths(points, n):
    """The lengths of the lines joining the first n points, in PAIRS order."""
    return np.array([math.dist(points[a], points[b]) for a, b in PAIRS[:lines_for(n)]])


def score(points, nb, w2v, n, ref):
    """A round's score (0 to ROUND_POINTS, one decimal) and a mark on each
    of its lines.

    points are the n words' (x, y) places, no two the same; ref is the
    round's reference map. A mark is 'ok', or 'shorter' / 'longer' for a
    line that should be shorter or longer against the lines it's compared
    with: its two words belong closer, or farther apart. The marks go to the
    log; the page colours lines by `lost` and `lean`. `lost` is each line's
    share of the points the round lost (see _lost_by_line), `lean` the way
    its share points, 'shorter' / 'longer', or None for a line that lost
    nothing. Neither touches the score. `worst`, for Line by line's
    sentence on why, is the line that lost most and the lines it was
    compared with and lost points against, the way it leans, those that
    cost most first: {line, against}; None when the round lost nothing.

    A missed comparison's points go to whichever of its two lines is further
    from the answer, each map's longest line being 1, as Line by line shows
    them (`off`): the shorter line if it's longer than its answer, the longer
    one if it's shorter than its answer. So a line whose numbers match the
    answer's loses nothing, and a line's colour always agrees with its
    numbers: drawn longer than its answer is gold (too far apart), shorter
    is blue (too close). James, 2026-12-07: a line read 100 and 100 and lost
    0.5, when split half and half. Without ref (tests), each takes half.
    """
    k = lines_for(n)
    log_len = np.log(line_lengths(points, n))
    off = None
    if ref is not None:
        log_ref = np.log(line_lengths(ref, n))
        off = (log_len - log_len.max()) - (log_ref - log_ref.max())
    earned = total = 0.0
    too_long, too_short, involved, missed = [0.0] * k, [0.0] * k, [0.0] * k, [0.0] * k
    blame = [0.0] * k   # each line's share of the misses: + too long, - too short
    against = [{} for _ in range(k)]   # each line's misses by the line it's compared with, signed as blame
    for r in rules(nb, w2v, n, ref):
        shown = (log_len[r.longer] - log_len[r.shorter]) / r.need
        got = min(max(TIE_CREDIT + shown * (1.0 - TIE_CREDIT if shown >= 0 else TIE_CREDIT), 0.0), 1.0)
        earned += r.weight * got
        total += r.weight
        miss = r.weight * (1.0 - got)
        too_long[r.shorter] += miss
        too_short[r.longer] += miss
        involved[r.shorter] += r.weight
        involved[r.longer] += r.weight
        # For the points each line lost: the comparison's miss goes to its
        # lines by how far each is off the answer the way the miss needs.
        # A real miss always has one of them off (the answer meets every
        # comparison with room to spare), so the half split only takes a
        # miss of nothing.
        want_short = max(float(off[r.shorter]), 0.0) if off is not None else 1.0
        want_long = max(-float(off[r.longer]), 0.0) if off is not None else 1.0
        share = want_short / (want_short + want_long) if want_short + want_long > 0 else 0.5
        missed[r.shorter] += miss * share
        missed[r.longer] += miss * (1.0 - share)
        blame[r.shorter] += miss * share
        blame[r.longer] -= miss * (1.0 - share)
        against[r.shorter][r.longer] = miss * share
        against[r.longer][r.shorter] = -miss * (1.0 - share)
    marks = []
    for i in range(k):
        long_off = too_long[i] > MARK_SHARE * involved[i]
        short_off = too_short[i] > MARK_SHARE * involved[i]
        if long_off == short_off:
            marks.append('ok')   # fine as it is, or pulled both ways: no colour would help (MARK_SHARE)
        else:
            marks.append('shorter' if long_off else 'longer')
    top = float(ROUND_POINTS)
    points_won = round(float(top * (earned / total) ** SCORE_CURVE), 1) if total else top
    net = [too_long[i] - too_short[i] for i in range(k)]
    if points_won < top and all(m == 'ok' for m in marks):
        # Points lost a little on many lines, none past MARK_SHARE: the line
        # that lost most one way is marked anyway, so a round under the top
        # always shows why (a playtest lost 0.8 and saw nothing).
        worst = max(range(k), key=lambda i: abs(net[i]))
        if net[worst]:
            marks[worst] = 'shorter' if net[worst] > 0 else 'longer'
    # A float's last digits (a comparison met exactly, on a turned map) are
    # no lean.
    lean = ['shorter' if v > 1e-9 else 'longer' if v < -1e-9 else None for v in blame]
    lost = top - points_won
    by_line = _lost_by_line(lost, missed)
    return {'score': points_won, 'marks': marks, 'lost': by_line,
            'lean': lean, 'worst': _worst_line(lost, by_line, missed, against, lean)}


# The page draws a line with arrows when it cost at least this many points
# (its `lost`), pointing the way its misses lean; a line that lost less is
# only tinted. By points, not by its mark: a mark weighs a line's misses
# against all its own comparisons, so two lines sharing one missed comparison
# could lose the same points and only one be marked (James, 2026-12-07: two
# lines each lost 0.9, one with arrows and one a faint tint). Replaying random
# and near-miss maps on the 30 queued puzzles (2026-12-07, with score()'s
# split by `off`), a few lines fewer get arrows than get marks, and under
# 0.1% of them move the other way in the reveal.
# Nothing here touches the score. How to play says "under half a point".
ARROW_POINTS = 0.5


def arrow_lines(lost, lean):
    """Each line's arrows on the page, 'shorter' / 'longer', or None, from
    score()'s `lost` and `lean`; the reveal sizes the answer map by these
    (align's marks), so the lines with arrows move the way they point."""
    return [ln if ln and lo >= ARROW_POINTS else None for lo, ln in zip(lost, lean)]


# Line by line names a comparison as one the worst line lost points against
# when it cost at least this much: under it, it's a rounding's worth.
WHY_POINTS = 0.05


def _worst_line(lost, by_line, missed, against, lean):
    """score()'s `worst`: the line that lost most and the lines it lost
    points against, the way it leans, most first. A comparison worth under
    WHY_POINTS is left out unless it's the line's only one. None when the
    round lost nothing."""
    if lost <= 0 or sum(missed) <= 0:
        return None
    # Chosen by by_line (score()'s `lost`), the tenths Line by line shows, the
    # first on a tie: missed can differ by float noise where the tenths don't,
    # or the other way round (0.5 and 0.5 + 1e-12 missed show 0.0 and 0.1).
    line = max(range(len(by_line)), key=lambda i: (by_line[i], -i))
    if lean[line] is None:
        return None
    sign = 1 if lean[line] == 'shorter' else -1
    per_point = lost / sum(missed)
    ranked = sorted(((sign * m, j) for j, m in against[line].items() if sign * m > 1e-9),
                    key=lambda t: (-round(t[0], 9), t[1]))
    keep = [j for m, j in ranked if m * per_point >= WHY_POINTS] or [j for m, j in ranked[:1]]
    return {'line': line, 'against': keep}


def _lost_by_line(lost, missed):
    """The round's lost points (lost, one decimal) shared out over its lines
    in proportion to what each missed, in tenths that add up exactly to it
    (largest remainder). The score curve makes points lost grow faster than
    the weight missed, so no line's own share of the weight converts to
    points by itself: a share of the round's loss is the honest split."""
    tenths = round(lost * 10)
    all_missed = sum(missed)
    if tenths <= 0 or all_missed <= 0:
        return [0.0] * len(missed)
    raw = [tenths * m / all_missed for m in missed]
    out = [math.floor(v) for v in raw]
    for i in sorted(range(len(raw)), key=lambda i: out[i] - raw[i])[:tenths - sum(out)]:
        out[i] += 1
    return [t / 10 for t in out]


def board_points(value, n):
    """A player's n points, checked: a list of n [x, y] pairs of numbers from
    0 to 1, no two closer than MIN_SPACING. Raises ValueError."""
    if not isinstance(value, list) or len(value) != n:
        raise ValueError(f'points must be {n} [x, y] pairs')
    points = []
    for p in value:
        if not (isinstance(p, list) and len(p) == 2
                and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in p)):
            raise ValueError('each point must be an [x, y] pair of numbers')
        # Checked before float(): a JSON integer too big for a float would
        # raise OverflowError there, not ValueError.
        if not all(0 <= v <= 1 for v in p):
            raise ValueError('each point must be on the board, 0 to 1 across and down')
        points.append((float(p[0]), float(p[1])))
    if any(math.dist(points[a], points[b]) < MIN_SPACING for a, b in combinations(range(n), 2)):
        raise ValueError('two words are on top of each other')
    return points


##### the reference map #####

# The map a reference aims for: line lengths of 1 - cosine, floored so the
# closest pair never sits on top of each other. Scored comparisons come
# first (RULE_PULL); the lengths only shape what's left.
TARGET_FLOOR = 0.08
RULE_PULL = 10.0
# No line under 1/SPREAD_RATIO of the longest, held harder than any
# comparison: chasing comparisons a flat board can't show would otherwise
# squeeze one line to nothing, and the player couldn't copy the map.
SPREAD_RATIO = 10.0
SPREAD_PULL = 40.0
FIT_PAST = 0.02        # aim this far (log length) past each margin, so it holds once rounded
FIT_STEP = 0.04
# No point moves further than this in one step (the map's average distance
# from its centre is 1), shrinking to FIT_SETTLE by the last step. Without
# it a short line's pull, which grows as 1/length, flings the map apart.
FIT_MOVE, FIT_SETTLE = 0.1, 0.005
FIT_STEPS = 400
FIT_TRIES = 12
EDGE = 0.08            # a fitted map keeps this far inside the board


def _targets(nb, n):
    return np.maximum(1.0 - np.asarray(nb[:lines_for(n)], dtype=float), TARGET_FLOOR)


def _classical(target, n):
    """Classical MDS of the target lengths: the first try at a map."""
    d = np.zeros((n, n))
    for k, (a, b) in enumerate(PAIRS[:lines_for(n)]):
        d[a, b] = d[b, a] = target[k]
    j = np.eye(n) - 1.0 / n
    vals, vecs = np.linalg.eigh(-0.5 * j @ (d ** 2) @ j)
    top = np.argsort(vals)[::-1][:2]
    return vecs[:, top] * np.sqrt(np.maximum(vals[top], 1e-9))


def _normalise(x):
    """Centred, with an average distance from the centre of 1."""
    x = x - x.mean(axis=0)
    size = math.sqrt((x ** 2).sum() / len(x))
    return x / size if size > 1e-9 else x


def _to_board(x):
    """A map centred on the board and as large as fits inside EDGE."""
    x = x - (x.min(axis=0) + x.max(axis=0)) / 2
    extent = float((x.max(axis=0) - x.min(axis=0)).max())
    return x * ((1 - 2 * EDGE) / extent if extent > 1e-9 else 1.0) + 0.5


def fit_flat(nb, w2v, n, seed=0):
    """A reference map for the first n words: points on the board that show
    the data's comparisons as fully as a flat board allows (each at its own
    margin), the line lengths otherwise as close to 1 - cosine as that
    leaves room for. The best of FIT_TRIES starts, the same every time."""
    rs = rules(nb, w2v, n)
    k = lines_for(n)
    pairs = PAIRS[:k]
    a_idx = np.array([a for a, _ in pairs])
    b_idx = np.array([b for _, b in pairs])
    s_idx = np.array([r.shorter for r in rs], dtype=int)
    l_idx = np.array([r.longer for r in rs], dtype=int)
    need = np.array([r.need for r in rs]) + FIT_PAST
    log_target = np.log(_targets(nb, n))
    rng = np.random.default_rng(seed)
    best, best_cost = None, math.inf
    for attempt in range(FIT_TRIES):
        x = _normalise(_classical(np.exp(log_target), n) if attempt == 0 else rng.normal(size=(n, 2)))
        for step in range(FIT_STEPS):
            diff = x[a_idx] - x[b_idx]
            sq = np.maximum((diff ** 2).sum(axis=1), 1e-12)
            log_len = 0.5 * np.log(sq)
            resid = log_len - log_target
            grad_len = 2.0 * (resid - resid.sum() / k)
            if len(rs):
                unmet = np.maximum(need - (log_len[l_idx] - log_len[s_idx]), 0.0)
                pull = 2.0 * RULE_PULL * unmet
                grad_len += np.bincount(s_idx, pull, k) - np.bincount(l_idx, pull, k)
            longest = int(np.argmax(log_len))
            squeezed = np.maximum(log_len[longest] - log_len - math.log(SPREAD_RATIO), 0.0)
            grad_len -= 2.0 * SPREAD_PULL * squeezed
            grad_len[longest] += 2.0 * SPREAD_PULL * squeezed.sum()
            push = (grad_len / sq)[:, None] * diff
            grad = np.stack([np.bincount(a_idx, push[:, c], n) - np.bincount(b_idx, push[:, c], n)
                             for c in (0, 1)], axis=1)
            move = FIT_STEP * grad
            furthest = float(np.sqrt((move ** 2).sum(axis=1)).max())
            cap = FIT_MOVE + (FIT_SETTLE - FIT_MOVE) * step / FIT_STEPS
            if furthest > cap:
                move *= cap / furthest
            x = _normalise(x - move)
        board = _to_board(x)
        lengths = line_lengths(board, n)
        if lengths.min() < MIN_SPACING:
            continue   # a map the player couldn't copy
        log_len = np.log(lengths)
        resid = log_len - log_target
        unmet = np.maximum(need - (log_len[l_idx] - log_len[s_idx]), 0.0) if len(rs) else np.zeros(0)
        off = resid - resid.sum() / k
        cost = RULE_PULL * float((unmet ** 2).sum()) + float((off ** 2).sum())
        if cost < best_cost:
            best, best_cost = board, cost
            if not unmet.any():
                break   # every comparison shown in full: nothing to improve on
    return best


# The reveal slides the player's words into the answer's shape, so a line
# marked 'shorter' should be seen to shrink and one marked 'longer' to grow.
# Only the order of lengths is scored, so no one size of the answer map suits
# every marked line: it's sized so as many as can move at least REVEAL_ROOM
# of their length the way their mark says. Replaying random and near-miss
# maps on the queued puzzles' boards (2026-12-06), 0.4-4% of marked lines
# then move the other way, against 10-16% with the maps' spreads matched.
REVEAL_ROOM = 0.05


def reveal_size(points, ref, marks=()):
    """How much to enlarge the reference map to lay it over the player's
    points in the reveal: the size most marked lines move the right way at
    (REVEAL_ROOM), nearest the one that makes the lines as long as the
    player's on average (log)."""
    n = len(points)
    ratio = line_lengths(points, n) / line_lengths(ref, n)
    middle = math.exp(float(np.log(ratio).mean()))
    wants = [(float(ratio[k]), m) for k, m in enumerate(marks) if m in ('shorter', 'longer')]
    if not wants:
        return middle
    ts = sorted(t for t, _ in wants)
    tries = [middle, ts[0] * 0.8, ts[-1] * 1.25] + [math.sqrt(p * q) for p, q in zip(ts, ts[1:])]

    def moved(size):
        return sum(size * (1 + REVEAL_ROOM) < t if m == 'shorter' else size * (1 - REVEAL_ROOM) > t
                   for t, m in wants)
    return max(tries, key=lambda size: (moved(size), -abs(math.log(size / middle))))


def align(ref, points, anchor=None, marks=()):
    """The reference map turned, mirrored and moved to lie over the player's
    points as closely as it can (2D Procrustes), so the reveal reads as the
    player's own map, corrected. It's sized so the lines the score marked
    move the way their marks say (reveal_size), not by least squares: that
    would shrink the answer to a dot under a map that looks nothing like it.
    With `anchor` (a point's index), that point lands exactly on the
    player's, as the key word does."""
    a = np.asarray(ref, dtype=float)
    b = np.asarray(points, dtype=float)
    if anchor is None:
        a0, b0, cb = a - a.mean(axis=0), b - b.mean(axis=0), b.mean(axis=0)
    else:
        a0, b0, cb = a - a[anchor], b - b[anchor], b[anchor]
    size = reveal_size(points, ref, marks)
    best = None
    for flip in (1.0, -1.0):
        af = a0 * np.array([1.0, flip])
        dot = float((af * b0).sum())
        cross = float((af[:, 0] * b0[:, 1] - af[:, 1] * b0[:, 0]).sum())
        angle = math.atan2(cross, dot)
        c, s = math.cos(angle), math.sin(angle)
        mapped = af @ np.array([[c, s], [-s, c]]) * size + cb
        err = float(((mapped - b) ** 2).sum())
        if best is None or err < best[0]:
            best = (err, mapped)
    return [[round(float(x), 4), round(float(y), 4)] for x, y in best[1]]


##### the puzzle checker #####

WORD_RE = re.compile(r'[a-z]{3,8}')
MIN_ZIPF = 3.0         # rarer words are turned down
COMMON_ZIPF = 3.5      # below this, a warning: players may not know it
# Scored comparisons a round needs, so it has a shape to find.
MIN_RULES = {3: 2, 4: 6, 5: 15}
# Rounds 1 and 2 are the warm-ups: each board's three words need one clearly
# unrelated pair (cosine at most TRIANGLE_FAR) and a pair at least
# TRIANGLE_SPREAD closer. Three closely related words (TEA COFFEE CUP) make
# it a judgment call: a player who reads CUP as the link scored 0 (James,
# 2026-12-05).
TRIANGLE_FAR = 0.25
TRIANGLE_SPREAD = 0.25
# A bigger board whose farthest pair is closer than this gets a warning: it
# has no line that clearly has to be long, and a long line is what gives a
# board its shape (James, 2026-12-06: "disconnected words that warrant long
# lines"). Words of one meaning only (BANK FISH SHORE CANOE STREAM, farthest
# 0.07) fall short; one from the key word's other meaning (TELLER and CANOE,
# about -0.05) clears it. Half of the 3-round puzzles' 5-word boards fell short.
LONG_LINE_FAR = 0.05
REPEAT_DAYS = 30       # routes/doghorse.py: a word queued again this soon gets a warning
_DAY = re.compile(r'(\d{4}-\d{2}-\d{2})\s*:?\s*(.*)')


def parse_line(text):
    """One pasted puzzle, `key | two | two | three | three | four`: the key
    word, then each round's new words (split by spaces or commas), optionally
    after a YYYY-MM-DD day. Returns (day text or None, key, [groups]), lower
    case and unchecked, or None when the line isn't one (an older three-round
    line, say)."""
    text = (text or '').strip()
    day = None
    m = _DAY.fullmatch(text)
    if m:
        day, text = m.group(1), m.group(2)
    groups = [[w.lower() for w in re.split(r'[\s,]+', part) if w] for part in text.split('|')]
    if [len(g) for g in groups] != [1, *NEW_WORDS]:
        return None
    return day, groups[0][0], groups[1:]


def line_of(key, groups):
    """The line parse_line reads back: what the admin page shows and the
    table keeps."""
    return ' | '.join([key] + [' '.join(g) for g in groups])


def _row(ptr, ids, i):
    return set(ids[ptr[i]:ptr[i + 1]].tolist())


def _vector(cd, i):
    return cd.vec[i].astype(np.float32) * cd.scale[i]


def pair_cosines(cd, ids):
    """Numberbatch cosines of the lines joining these words, in PAIRS order
    (3, 6 or 10 lines for 3, 4 or 5 words)."""
    vecs = [_vector(cd, i) for i in ids]
    return [round(float(vecs[a] @ vecs[b]), 4) for a, b in PAIRS[:lines_for(len(ids))]]


def second_opinion(sd, words):
    """word2vec cosines of the lines joining these words (None for a line
    with a word it doesn't know), or None without the Semantle data."""
    if sd is None:
        return None
    ids = [sd.index(w) for w in words]
    return [round(sm.score(sd, ids[a], ids[b]) / 100.0, 4) if ids[a] >= 0 and ids[b] >= 0 else None
            for a, b in PAIRS[:lines_for(len(words))]]


def _word_checks(words, cd, sd, errors, warnings):
    """The checks each of a puzzle's words must pass. Returns
    the words' ids, or None when one can't be used at all."""
    for w in words:
        if not WORD_RE.fullmatch(w):
            errors.append(f'{w.upper()}: 3 to 8 letters a-z')
    if len(set(words)) < len(words):
        errors.append('a word is in twice')
    if errors:
        return None
    ids = [cd.id(w) for w in words]
    for w, i in zip(words, ids):
        if i < 0:
            errors.append(f"{w.upper()} isn't in the word data")
    if errors:
        return None
    for w, i in zip(words, ids):
        zipf = float(cd.zipf[i])
        if zipf < MIN_ZIPF:
            errors.append(f'{w.upper()} is too rare (Zipf {zipf:.1f})')
        elif zipf < COMMON_ZIPF:
            warnings.append(f'{w.upper()} is uncommon (Zipf {zipf:.1f})')
        if cd.s_forms[i]:
            errors.append(f'{w.upper()} is a plural')
        if not cd.pos[i] & ch.NOUN:
            warnings.append(f'{w.upper()} is not a noun')
    if sd is None:
        warnings.append("no second opinion: the word2vec data didn't load")
    else:
        for w in words:
            if sd.index(w) < 0:
                warnings.append(f"word2vec doesn't know {w.upper()}: its lines have no second opinion")
    return ids


def _pair_checks(words, ids, cd, errors, warnings):
    """The checks each pair of words on one board must pass."""
    up = [w.upper() for w in words]
    for a, b in combinations(range(len(words)), 2):
        ia, ib = ids[a], ids[b]
        if (_row(cd.base_ptr, cd.base_ids, ia) | {ia}) & (_row(cd.base_ptr, cd.base_ids, ib) | {ib}):
            errors.append(f'{up[a]} and {up[b]} share a root')
        elif words[a] in words[b] or words[b] in words[a]:
            warnings.append(f'{up[a]} and {up[b]} look alike')
        if ib in _row(cd.ant_ptr, cd.ant_ids, ia) or ia in _row(cd.ant_ptr, cd.ant_ids, ib):
            # WordNet's opposites run from HOT/COLD, which players push apart
            # while the data keeps them close, to KING/QUEEN, which both keep
            # close: James decides.
            warnings.append(f'{up[a]} and {up[b]} are listed as opposites: the data puts them close. '
                            'Would players?')


def _triangle_check(r, nb, errors):
    """A three-word round needs one clearly unrelated pair and one clearly
    closer (TRIANGLE_FAR, TRIANGLE_SPREAD)."""
    far, close = min(nb[:3]), max(nb[:3])
    # At the cosines' stored precision: 0.30 - 0.05 is a spread of 0.25.
    if far > TRIANGLE_FAR or round(close - far, 4) < TRIANGLE_SPREAD:
        errors.append(f'round {r}: the key word and its two new words need one clearly unrelated pair and one '
                      f'clearly closer (closest {close:.2f}, farthest {far:.2f}); try another order or word')


def _long_line_check(r, nb, warnings):
    """A bigger round whose farthest pair isn't clearly unrelated has no
    long line to find (LONG_LINE_FAR): a warning, since James may want it
    anyway."""
    far = min(nb)
    if far > LONG_LINE_FAR:
        warnings.append(f'round {r}: no clearly unrelated pair (farthest {far:.2f}), so no line has to be '
                        "long; a word from the key word's other meaning would give it one")


def check(key, groups, cd, sd=None, recent=()):
    """Whether a puzzle is fair: the key word, then two new words in rounds
    1 and 2, three in rounds 3 and 4 and four in round 5, each round a board
    of its own with the key word on it.

    cd is the Chainle data (functions/chainle.Data), sd the Semantle data
    (functions/semantle.Data) or None, recent the words of puzzles queued
    within REPEAT_DAYS. Returns a dict: ok, errors, warnings (shown but not
    blocking), key, words (all fifteen), rounds (each round's words, the key word
    first), line (line_of), summary, and puzzle, what the table stores, only
    when ok: {v, key, rounds: [{words, nb, w2v, ref}]}, each round's
    cosines and reference map. Every line is scored, a phrase the data puts
    far apart (DOG-HOUSE) too.
    """
    key = key.strip().lower()
    groups = [[w.strip().lower() for w in g] for g in groups]
    rounds_words = [[key] + g for g in groups]
    every = [key] + [w for g in groups for w in g]
    errors, warnings = [], []
    verdict = {'ok': False, 'errors': errors, 'warnings': warnings, 'key': key, 'words': every,
               'rounds': rounds_words, 'line': line_of(key, groups), 'summary': None, 'puzzle': None}
    if [len(g) for g in groups] != list(NEW_WORDS):
        errors.append('needs the key word, then 2, 2, 3, 3 and 4 new words')
        return verdict
    ids = _word_checks(every, cd, sd, errors, warnings)
    if ids is None:
        return verdict
    id_of = dict(zip(every, ids))
    rounds, counts, closest, farthest = [], [], [], []
    disputed = flat = 0
    for r, words in enumerate(rounds_words, start=1):
        n, rids = len(words), [id_of[w] for w in words]
        _pair_checks(words, rids, cd, errors, warnings)
        nb = pair_cosines(cd, rids)
        if n == 3:
            _triangle_check(r, nb, errors)
        else:
            _long_line_check(r, nb, warnings)
        w2v = second_opinion(sd, words)
        disputed += len(rules(nb, None, n)) - len(rules(nb, w2v, n))
        ref = fit_flat(nb, w2v, n)
        if ref is None:
            errors.append(f'round {r}: no flat map keeps the words apart')
            counts.append(0)
            continue
        ref = [[round(float(x), 4), round(float(y), 4)] for x, y in ref]
        found = len(rules(nb, w2v, n, ref))
        counts.append(found)
        flat += len(rules(nb, w2v, n)) - found
        if found < MIN_RULES[n]:
            errors.append(f'round {r}: only {found} clear comparisons (it needs {MIN_RULES[n]})')
        close, far = extremes(ref)   # as players see them, on the map
        closest.append('-'.join(words[i].upper() for i in close))
        farthest.append('-'.join(words[i].upper() for i in far))
        rounds.append({'words': words, 'nb': nb, 'w2v': w2v, 'ref': ref})
    if disputed:
        warnings.append(f"word2vec disagrees on {disputed} comparison{'s' * (disputed != 1)}; "
                        f"{'they' if disputed != 1 else 'it'} won't be scored")
    if flat:
        warnings.append(f"{flat} comparison{'s' * (flat != 1)} can't show on a flat board; "
                        f"{'they' if flat != 1 else 'it'} won't be scored")
    for w in every:
        if w in recent:
            warnings.append(f'{w.upper()} is in another puzzle: queued, or played in the last {REPEAT_DAYS} days')
    verdict['summary'] = {'comparisons': counts, 'disputed': disputed,
                          'closest': ' / '.join(closest), 'farthest': ' / '.join(farthest)}
    if not errors:
        verdict['ok'] = True
        verdict['puzzle'] = {'v': SCORING_VERSION, 'key': key, 'rounds': rounds}
    return verdict


def extremes(ref):
    """The closest and the farthest pair on a round's reference map, as word
    index pairs, for the reveal. Read off the map, not the cosines, so the
    sentence agrees with the answer map the player sees: the map leaves near
    ties either way (a playtest read "Farthest: BUTTER and PLANET" under a
    map whose longest line was CHEESE-PLANET)."""
    lengths = line_lengths(ref, len(ref))
    return list(PAIRS[int(np.argmin(lengths))]), list(PAIRS[int(np.argmax(lengths))])
