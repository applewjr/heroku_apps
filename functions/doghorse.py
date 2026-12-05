"""DogHorse: the game's math (routes/doghorse.py serves /doghorse).

DogHorse is James's own daily word game. Five words a day arrive over three
rounds: three words, then a fourth joins the same board, then a fifth. The
player drags them so related words sit close together and unrelated words
far apart, and each round scores 0-100.

Scoring looks at the order of the line lengths, never their sizes. Take two
lines whose word pairs differ clearly in closeness: the closer pair's line
must be the shorter one, by a margin that grows with the difference. Going
further than that is free. Players exaggerate (the data's longest line is
only 2-3 times its shortest), and they lose nothing for it. The board's size,
a turn, a mirror image or a shift change nothing either, so a phone, a tablet
and a PC score the same arrangement the same way.

Five points on a flat board can't show every comparison of ten lines at full
margin. So each puzzle keeps a reference map per round (fit_flat, worked out
once when James approves it), and a comparison never asks for more than
SHOWN_SHARE of the gap that map shows; one the map can't show at all isn't
scored. Copying the reference always scores 100.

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

WORDS = 5
ROUND_SIZES = (3, 4, 5)        # words on the board in rounds 1, 2 and 3
# Lines in the order the words arrive, so a round's lines are the first
# lines_for(n) of these: round 1's triangle, then the 4th word's three lines,
# then the 5th word's four.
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
# A round's score is 100 x (the share of the comparisons' weight it earns)
# to this power. Random dragging earns about half the weight, and nearly
# any sensible map 85% or more, so a straight share would bunch every
# player at the top; the curve spreads them out (random averages about 39)
# and keeps 100 for a map that gets everything.
SCORE_CURVE = 1.5
# A line gets a mark when the comparisons it's in lose more than this share
# of their weight. Below it, the line is fine as it is.
MARK_SHARE = 0.15

# Points are fractions of a square board (0-1 across and down), the same on
# every screen. No two may sit closer than MIN_SPACING.
MIN_SPACING = 0.05

Rule = namedtuple('Rule', 'shorter longer weight need')


def _margin(gap):
    t = min(max((gap - GAP) / (MARGIN_FULL_AT - GAP), 0.0), 1.0)
    return MARGIN_LOW + (MARGIN_HIGH - MARGIN_LOW) * t


def rules(nb, w2v, n, ref=None):
    """The comparisons scored with the first n words on the board.

    nb and w2v are the 10 lines' cosines, in PAIRS order, from Numberbatch
    and word2vec. w2v may be None, or hold None for a line whose words
    word2vec doesn't know: those lines have no second opinion. ref is the
    round's reference map (n points), which caps each margin at what it
    shows; without it, the margins are the data's own. Each Rule says line
    `shorter` must be shorter than line `longer`; `need` is the log of the
    length ratio that earns it in full, `weight` how much it counts.
    """
    out = []
    k = lines_for(n)
    shown = np.log(line_lengths(ref, n)) if ref is not None else None
    for p in range(k):
        for q in range(k):
            gap = nb[p] - nb[q]
            if gap <= GAP:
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
    """A round's score (0-100) and a mark on each of its lines.

    points are the n words' (x, y) places, no two the same; ref is the
    round's reference map. A mark is 'ok', or 'shorter' / 'longer' for a
    line that should be shorter or longer against the lines it's compared
    with.
    """
    k = lines_for(n)
    log_len = np.log(line_lengths(points, n))
    earned = total = 0.0
    too_long, too_short, involved = [0.0] * k, [0.0] * k, [0.0] * k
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
    marks = []
    for i in range(k):
        if involved[i] == 0 or max(too_long[i], too_short[i]) <= MARK_SHARE * involved[i]:
            marks.append('ok')
        else:
            marks.append('shorter' if too_long[i] >= too_short[i] else 'longer')
    return {'score': round(100 * (earned / total) ** SCORE_CURVE) if total else 100, 'marks': marks}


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
        x, y = float(p[0]), float(p[1])
        if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
            raise ValueError('each point must be on the board, 0 to 1 across and down')
        points.append((x, y))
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
            grad_len = 2.0 * (resid - resid.mean())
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
        cost = RULE_PULL * float((unmet ** 2).sum()) + float(((resid - resid.mean()) ** 2).sum())
        if cost < best_cost:
            best, best_cost = board, cost
            if not unmet.any():
                break   # every comparison shown in full: nothing to improve on
    return best


def align(ref, points, anchor=None):
    """The reference map turned, mirrored and moved to lie over the player's
    points as closely as it can (2D Procrustes), so the reveal reads as the
    player's own map, corrected. It's sized to match the player's map, not
    by least squares: that would shrink the answer to a dot under a map
    that looks nothing like it. With `anchor` (a point's index), that point
    lands exactly on the player's, as the pinned master word does."""
    a = np.asarray(ref, dtype=float)
    b = np.asarray(points, dtype=float)
    if anchor is None:
        a0, b0, cb = a - a.mean(axis=0), b - b.mean(axis=0), b.mean(axis=0)
    else:
        a0, b0, cb = a - a[anchor], b - b[anchor], b[anchor]
    size = math.sqrt(float((b0 ** 2).sum()) / (float((a0 ** 2).sum()) or 1.0))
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
# Round 1 is the warm-up: its three words need one clearly unrelated pair
# (cosine at most TRIANGLE_FAR) and a pair at least TRIANGLE_SPREAD closer.
# Three closely related words (TEA COFFEE CUP) make it a judgment call: a
# player who reads CUP as the link scored 0 (James, 2026-12-05).
TRIANGLE_FAR = 0.25
TRIANGLE_SPREAD = 0.25
# A pair that makes a common phrase or compound (BAT + CAVE: a Chainle link
# of at least PHRASE_LINK) but sits under PHRASE_COSINE in the data gets a
# warning: players will pull it in, and the data wants it long.
PHRASE_LINK = 2.0
PHRASE_COSINE = 0.25
REPEAT_DAYS = 30       # routes/doghorse.py: a word queued again this soon gets a warning
_SPLIT = re.compile(r'[\s,|]+')
_DAY = re.compile(r'(\d{4}-\d{2}-\d{2})\s*:?\s*(.*)')


def parse_line(line):
    """One pasted line: five words in the order they arrive, split by
    spaces, commas or |, optionally after a YYYY-MM-DD day. Returns
    (day text or None, [words]); the words are lower case, unchecked."""
    text = line.strip()
    day = None
    m = _DAY.fullmatch(text)
    if m:
        day, text = m.group(1), m.group(2)
    return day, [w.lower() for w in _SPLIT.split(text) if w]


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


def _linked(cd, a, b):
    """True when two word ids make a common phrase or compound."""
    for x, y in ((a, b), (b, a)):
        ids = cd.link_ids[cd.link_ptr[x]:cd.link_ptr[x + 1]]
        weights = cd.link_w[cd.link_ptr[x]:cd.link_ptr[x + 1]]
        hit = np.flatnonzero(ids == y)
        if hit.size and float(weights[hit].max()) >= PHRASE_LINK:
            return True
    return False


def _word_checks(words, cd, sd, errors, warnings):
    """The checks each word must pass, whatever the puzzle's format. Returns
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


def _triangle_check(nb, errors, where='the first three'):
    """Round 1's three words need one clearly unrelated pair and one clearly
    closer (TRIANGLE_FAR, TRIANGLE_SPREAD)."""
    far, close = min(nb[:3]), max(nb[:3])
    if far > TRIANGLE_FAR or close - far < TRIANGLE_SPREAD:
        errors.append(f'round 1: {where} need one clearly unrelated pair and one clearly closer '
                      f'(closest {close:.2f}, farthest {far:.2f}); try another order or word')


def _phrase_checks(words, ids, nb, cd, warnings):
    up = [w.upper() for w in words]
    for k, (a, b) in enumerate(PAIRS[:lines_for(len(words))]):
        if nb[k] < PHRASE_COSINE and _linked(cd, ids[a], ids[b]):
            warnings.append(f'{up[a]}-{up[b]} make a phrase, but the data puts them far apart: '
                            'players may pull them together')


def check(words, cd, sd=None, recent=()):
    """Whether five words, in the order they arrive, make a fair puzzle.

    cd is the Chainle data (functions/chainle.Data), sd the Semantle data
    (functions/semantle.Data) or None, recent the words of puzzles queued
    within REPEAT_DAYS. Returns a dict: ok, errors, warnings (shown but not
    blocking), words, summary, and puzzle (what the table stores: the
    cosines and each round's reference map), the last only when ok.
    """
    words = [w.strip().lower() for w in words]
    errors, warnings = [], []
    verdict = {'ok': False, 'errors': errors, 'warnings': warnings, 'words': words,
               'summary': None, 'puzzle': None}
    if len(words) != WORDS:
        errors.append(f'needs {WORDS} words, not {len(words)}')
        return verdict
    ids = _word_checks(words, cd, sd, errors, warnings)
    if ids is None:
        return verdict
    up = [w.upper() for w in words]
    _pair_checks(words, ids, cd, errors, warnings)
    nb = pair_cosines(cd, ids)
    _triangle_check(nb, errors)
    w2v = second_opinion(sd, words)
    counts, refs = [], []
    for r, n in enumerate(ROUND_SIZES, start=1):
        ref = fit_flat(nb, w2v, n)
        if ref is None:
            errors.append(f'round {r}: no flat map keeps the words apart')
            counts.append(0)
            continue
        ref = [[round(float(x), 4), round(float(y), 4)] for x, y in ref]
        refs.append(ref)
        found = len(rules(nb, w2v, n, ref))
        counts.append(found)
        if found < MIN_RULES[n]:
            errors.append(f'round {r}: only {found} clear comparisons (it needs {MIN_RULES[n]})')
    disputed = len(rules(nb, None, WORDS)) - len(rules(nb, w2v, WORDS))
    if disputed:
        warnings.append(f"word2vec disagrees on {disputed} comparison{'s' * (disputed != 1)}; "
                        f"{'they' if disputed != 1 else 'it'} won't be scored")
    if len(refs) == len(ROUND_SIZES):
        flat = len(rules(nb, w2v, WORDS)) - counts[-1]
        if flat:
            warnings.append(f"{flat} comparison{'s' * (flat != 1)} can't show on a flat board; "
                            f"{'they' if flat != 1 else 'it'} won't be scored")
    _phrase_checks(words, ids, nb, cd, warnings)
    for w in words:
        if w in recent:
            warnings.append(f'{w.upper()} is in another puzzle: queued, or played in the last {REPEAT_DAYS} days')
    close, far = extremes(nb)
    verdict['summary'] = {'comparisons': counts, 'disputed': disputed,
                          'closest': '-'.join(up[i] for i in close),
                          'farthest': '-'.join(up[i] for i in far)}
    if not errors:
        verdict['ok'] = True
        verdict['puzzle'] = {'nb': nb, 'w2v': w2v, 'refs': refs}
    return verdict


def extremes(nb):
    """The closest and the farthest pair among a board's words, as word
    index pairs, for the reveal."""
    close = max(range(len(nb)), key=lambda k: nb[k])
    far = min(range(len(nb)), key=lambda k: nb[k])
    return list(PAIRS[close]), list(PAIRS[far])


##### key-word puzzles (test play only for now) #####

# James calls the word that stays all three rounds the key word, and the page
# does too; the code calls it master.

# A master-word puzzle keeps one word, the day's word, on the board all
# three rounds (pinned in the middle), with new words round it each round:
# MASTER_GROUPS of them, so 3, 4 and 5 words on the board. Each round is a
# map of its own, scored and revealed on its own.
MASTER_GROUPS = (2, 3, 4)


def parse_master(text):
    """A master-word line, `master | two | three | four`: the master word,
    then each round's new words (split by spaces or commas), optionally
    after a YYYY-MM-DD day. Returns (day text or None, master, [groups]),
    lower case and unchecked, or None when the line isn't one (a five-word
    line split by | has five one-word groups)."""
    text = (text or '').strip()
    day = None
    m = _DAY.fullmatch(text)
    if m:
        day, text = m.group(1), m.group(2)
    groups = [[w.lower() for w in re.split(r'[\s,]+', part) if w] for part in text.split('|')]
    if [len(g) for g in groups] != [1, *MASTER_GROUPS]:
        return None
    return day, groups[0][0], groups[1:]


def master_line(master, groups):
    """The line parse_master reads, as the page and the admin pass it on."""
    return ' | '.join([master] + [' '.join(g) for g in groups])


def check_master(master, groups, cd, sd=None, recent=()):
    """Whether a master-word puzzle is fair: the master word, then two new
    words in round 1, three in round 2 and four in round 3, each round a
    board of its own with the master word on it. Returns a dict like
    check()'s, with `rounds` (each round's words, master first) and, when
    ok, puzzle = {format, master, rounds: [{words, nb, w2v, ref}]}."""
    master = master.strip().lower()
    groups = [[w.strip().lower() for w in g] for g in groups]
    rounds_words = [[master] + g for g in groups]
    every = [master] + [w for g in groups for w in g]
    errors, warnings = [], []
    verdict = {'ok': False, 'errors': errors, 'warnings': warnings, 'words': every, 'master': master,
               'rounds': rounds_words, 'summary': None, 'puzzle': None}
    if [len(g) for g in groups] != list(MASTER_GROUPS):
        errors.append('needs the master word, then 2, 3 and 4 new words')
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
        if r == 1:
            _triangle_check(nb, errors, where='the key word and its first two')
        w2v = second_opinion(sd, words)
        _phrase_checks(words, rids, nb, cd, warnings)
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
        close, far = extremes(nb)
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
        verdict['puzzle'] = {'format': 'master', 'master': master, 'rounds': rounds}
    return verdict
