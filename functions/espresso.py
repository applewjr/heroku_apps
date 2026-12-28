"""Espresso: what to set for the next shot, worked out from the shots logged
so far. No database or Flask in here: routes/espresso.py reads the shots and
draws the pages.

How it decides:

1. How long will a setting take on this bag? Worked out from everyone's shots,
   since the grinder and the beans are shared (class Times). The number on the
   grinder counts only here: the same number is a different shot on another
   bag, dose or re-zero.
2. How does a shot that takes that long taste, at this ratio (g out per g in),
   water temp, dose, pressure profile and bean? An average of the taster's own
   shots so far, the most similar counting most (class Taste). Few similar
   shots means it isn't sure, and it says so. Profiles are compared by their
   pressure curves, so two versions of one teach each other.
3. From the best shot so far, ground to take as long on this bag as it took
   then, it tries every change of one or two knobs, inside the limits below.
4. "Safe pick" is the highest expected taste. "Try next" adds credit for
   doubt, so it keeps trying things rather than repeating what's known.

(Both classes are Gaussian processes: nearest neighbors, plus a measure of
doubt.)

Two plain rules hold whatever the model says. After a shot that ran far too
fast or slow, whoever pulled it, the grind goes the other way. And a shot more
sour than bitter (or more bitter than sour) is never followed by a change that
would make it worse.

A shot can be logged without a taste (pulled for someone who didn't say). It
still says how the beans ran. It teaches nothing about taste, and no taste
average or chart counts it (scored).

Now and then there's a profile to try as well: a known pressure curve to
program into the machine, never one made up (profile_to_try).

scripts/backtest_espresso.py tests all this. Run it before and after any
change to the model.
"""

import json
import math
import random
import re
from collections import defaultdict, namedtuple
from datetime import datetime
from itertools import combinations

import numpy as np

ROASTS = ('Light', 'Medium', 'Medium Dark', 'Dark')

# How sour a shot tasted, and how bitter: two answers, since a shot can be
# both at once.
AMOUNTS = {0: 'No', 1: 'A bit', 2: 'Very'}


def sour_bitter(shot):
    """How sour and bitter a shot was, in a few words ('A bit sour', 'Very
    sour and a bit bitter', 'Not sour or bitter'), or '' if neither was said."""
    said = [(shot.get(k), k) for k in ('sour', 'bitter') if shot.get(k) is not None]
    tasted = [f'{AMOUNTS[v].lower()} {k}' for v, k in said if v]
    if tasted:
        text = ' and '.join(tasted)
    elif said:
        text = 'not ' + ' or '.join(k for _v, k in said)
    else:
        return ''
    return text[0].upper() + text[1:]

##### limits #####

# What a suggestion may ask for. `moves` are the changes it considers, and the
# biggest of them is also the furthest it goes from the bag's last shot.
Knob = namedtuple('Knob', 'low high moves')
KNOBS = {
    # The low was 8 until half the shots after the 12-11 re-zero sat on it,
    # some still running fast (2026-12-24). It can move two steps at once,
    # which a gusher or a choke may need.
    'grind': Knob(4, 24, (-2, -1.5, -1, -0.5, 0.5, 1, 1.5, 2)),
    'ratio': Knob(1.6, 2.8, (-0.4, -0.2, 0.2, 0.4)),
    'temp_f': Knob(195, 205, (-4, -2, 2, 4)),
    'dose_g': Knob(17.5, 19, (-0.5, 0.5)),
}
# And never further than this from the bean's usual grind.
GRIND_FROM_USUAL = 2

# What the log form takes: wide enough for any shot really pulled, so only a
# typo is refused.
FORM_LIMITS = {
    'grind': (0, 50),
    'dose_g': (5, 30),
    'out_g': (5, 120),
    'temp_f': (185, 212),
    'total_s': (1, 180),
    'flow_s': (1, 180),
    'taste': (1, 10),
}
# A flow read off the scale ran on past the machine, so a fast shot's could
# outlast its total by a few seconds. Past this, it's a typo.
DRIPS_ON = 10

# Seconds of flow (first drip to last, see _flow) outside which the next grind
# goes the other way, unless the shot tasted good anyway.
FLOW_USUAL = 23
FLOW_FAST, FLOW_SLOW = 17, 35
TASTED_GOOD = 7
# About how far the grind is off for each second the flow is off. (One step
# finer runs 2.3 s longer, but shots vary by more than that on their own.)
GRIND_PER_SECOND = 0.3
# The most one shot can say its bean's usual grind is from where it was pulled.
# Past that its seconds say little: a choke at 6.5 once put a new bag's usual
# at 13.
MOST_FROM_ONE_SHOT = 2
# Flows were read off the scale, first drip to last, until they were tapped on
# the page, where they end as the machine goes off: sooner, by about this.
# (A guess. Total less flow is the wait for the first drip on a tapped shot,
# and that less these seconds on an older one, so ten or so tapped shots on a
# profile will show what it really is.)
TAPPED_SINCE = datetime(2026, 12, 10)
SCALE_RAN_ON = 3

##### the model #####

# How far apart two shots are before one says little about the other, in the
# order of Taste._x: log seconds, ratio, degrees, grams.
SPREAD = np.array([0.25, 0.25, 2.5, 1.8])

# How much of the difference between two shots' tastes each thing explains,
# in taste points squared.
FROM_BEAN = 0.2
FROM_PROFILE = 0.7
FROM_SETTINGS = 0.8
# The share of a setting's effect that holds for every bean, not just one.
ACROSS_BEANS = 0.6
# How coffee has tasted lately, whatever the settings: his palate, the season's
# coffees, the state of the machine. Shots share less of it the further apart
# they are, down to a third at LATELY_DAYS.
FROM_LATELY = 0.45
LATELY_DAYS = 150
# What's left over: the same settings on the same bag move the taste by about
# 1.1 points, up or down.
NOISE = 1.2

# How much credit "Try next" gives to doubt.
EXPLORE = 1.0

# How far apart two pressure curves are, in bar (their usual gap over the first
# CURVE_S seconds), before one says little about the other. E4 and E5 are 1.4
# apart, B2 and E5 are 4. Matching by curve rather than by version lets a new
# version start from what the old one taught, and scores a curve never pulled.
# It predicts James's shots no better (off by 1.13 points, against 1.14).
CURVE_APART = 2.0
CURVE_S = 35

# The newest shots the model learns from. Its memory grows with the square of
# them, for each page load: 18 MB at 500, 104 MB at 1,230.
MODEL_SHOTS = 500

START = {'grind': 13.0, 'dose_g': 18.0, 'ratio': 2.0, 'temp_f': 200.0}


def _groups(shots, key):
    groups = defaultdict(list)
    for s in shots:
        groups[key(s)].append(s)
    return groups


def _clip(value, low, high):
    return min(max(value, low), high)


def _average(values):
    values = list(values)
    return sum(values) / len(values) if values else None


def scored(shots):
    """The shots that say something about taste: tasted, and not channeled
    or gushed."""
    return [s for s in shots if not s['bad'] and s['taste'] is not None]


def _flow(shot):
    """A shot's seconds of flow, as the scale would have them."""
    flow = shot['flow_s']
    return flow + SCALE_RAN_ON if flow and shot['pulled_at'] >= TAPPED_SINCE else flow


# A first drip tapped less than this many seconds before the machine went off
# was missed, and the tap meant the machine: no real shot flows for so little.
DRIP_MISSED = 5


def first_drip(shot):
    """The second its first drip fell, or None if it wasn't timed. Before
    TAPPED_SINCE the flow is the scale's, which ran on after the machine
    stopped."""
    if not shot['total_s'] or not shot['flow_s']:
        return None
    ran_on = SCALE_RAN_ON if shot['pulled_at'] < TAPPED_SINCE else 0
    return max(0, shot['total_s'] - shot['flow_s'] + ran_on)


def _usual(shots):
    """The grind these shots say their bean usually takes: the one that would
    have had them flow for about FLOW_USUAL. Grinding finer flows for longer,
    so this stays put as suggestions move the grind, where a plain average
    would follow them. No one shot says it's more than MOST_FROM_ONE_SHOT
    from its own grind."""
    return _average(s['grind'] + _clip(GRIND_PER_SECOND * ((_flow(s) or FLOW_USUAL) - FLOW_USUAL),
                                       -MOST_FROM_ONE_SHOT, MOST_FROM_ONE_SHOT)
                    for s in shots)


def _usuals(shots):
    """{(bean, grind era): its usual grind}"""
    return {key: _usual(group) for key, group in _groups(shots, lambda s: (s['bean'], s['grind_era'])).items()}


def zeroed_since(shots, zeroed, at=None):
    """The times the grinder was re-zeroed after the latest of these shots
    (oldest first), and no later than `at` if given. `shots` are oldest first;
    `zeroed` is when each re-zero was."""
    latest = shots[-1]['pulled_at'] if shots else None
    return sorted(z for z in zeroed if (latest is None or z > latest) and (at is None or z <= at))


def grind_era(shots, zeroed, at=None):
    """The grind era a shot pulled now (or at `at`) is in: the latest one's,
    or the next if the grinder was re-zeroed since that shot. Its numbers
    mean nothing next to the ones before a re-zero. One logged late goes by
    the shots before it, not by any pulled since; with none before it, it's in
    the first one's."""
    if at is not None and shots:
        shots = [s for s in shots if s['pulled_at'] <= at] or [{**shots[0], 'pulled_at': at}]
    return max((s['grind_era'] for s in shots), default=1) + bool(zeroed_since(shots, zeroed, at))


def days_off_roast(bag, day):
    """Days from the roast to `day`, less any spent in the freezer, which all
    but stops the clock; None with no roast date."""
    if not bag['roast_date']:
        return None
    return (day - bag['roast_date']).days - freezer_days(bag, day)


def freezer_days(bag, day):
    """Days the bag spent in the freezer by `day`."""
    if not bag['frozen'] or bag['frozen'] > day:
        return 0
    return (min(bag['thawed'] or day, day) - bag['frozen']).days


##### pressure profiles #####

LETTERS = ('A', 'B', 'C', 'D', 'E')   # the machine's five profile slots
STEPS = range(1, 6)                   # a profile's steps


def steps_of(profile):
    """[(seconds, bar)] of a profile's steps, without the unused ones."""
    return [(profile[f't{i}'], profile[f'p{i}']) for i in STEPS if profile[f't{i}']]


def curve(steps):
    """The bar at each half second of a shot's first CURVE_S. The last step's
    holds until the machine is turned off."""
    ends, bars = np.cumsum([t for t, _ in steps]), np.array([p for _, p in steps], float)
    at = np.arange(0.25, CURVE_S, 0.5)
    return bars[np.minimum(np.searchsorted(ends, at), len(bars) - 1)]


def curves_of(profiles):
    """{profile id: its curve}"""
    return {p['id']: curve(steps_of(p)) for p in profiles}


def _gap(a, b):
    """How far apart two curves are, in bar."""
    return float(np.sqrt(((a - b) ** 2).mean()))


def drops_off(profile):
    """The second at which the pump drops to 0 bar and stays there, or None
    for a profile that holds pressure to the end."""
    steps = steps_of(profile)
    if not steps or steps[-1][1]:
        return None
    while steps and not steps[-1][1]:
        steps.pop()
    return sum(t for t, _ in steps)


def _day(when):
    return (when - datetime(2023, 1, 1)).total_seconds() / 86400


def _curves_alike(curves):
    """({profile: its place}, how alike each two profiles' curves are): worked
    out once, since there are a dozen profiles and hundreds of shots."""
    bars = np.array(list(curves.values()))
    apart = ((bars[:, None] - bars[None]) ** 2).mean(2)
    return {p: i for i, p in enumerate(curves)}, np.exp(-0.5 * apart / CURVE_APART ** 2)


##### how long the next shot will take #####

# In log seconds, so a grind step is the same share of a long shot as of a
# short one. Measured within a bag on one profile: a step finer takes 15%
# longer (+/- 2), and a gram more 9% longer (+/- 3).
PER_STEP, PER_GRAM = -0.15, 0.09
TYPICAL = {'total_s': np.log(30), 'flow_s': np.log(FLOW_USUAL)}
# How much of the difference between two shots' times each thing explains (log
# seconds, squared), fitted to the first 150 timed shots and tested on the
# rest. 'shot' is what's left: the same settings on the same bag vary by 14%.
TIME_FROM = {'all': 0.04, 'era': 0.036, 'bean': 0.036, 'bag': 0.009, 'profile': 0.025, 'lately': 0.045,
             'step': 0.0041, 'gram': 0.0015, 'shot': 0.020}
TIME_DAYS = 42


def moved_at(shots, rezeros):
    """{era: how far the grind numbers moved at the re-zero that started it},
    for the re-zeros that say. `moved` is the old number less the new one for
    the same grind: 4.5 when what was 13 is 8.5 now."""
    moved, latest = {}, max((s['grind_era'] for s in shots), default=1)
    for z in rezeros:
        if z['moved'] is not None:
            era = next((s['grind_era'] for s in shots if s['pulled_at'] >= z['zeroed_at']), latest + 1)
            moved[era] = moved.get(era, 0) + z['moved']
    return moved


def grind_middles(shots, moved):
    """{era: a grind in the middle of its shots', which its steps are counted
    from}. Too few to say, it's the last era's, less how far the numbers moved
    at that re-zero ({era: steps}) if that was noted."""
    grinds = _groups(shots, lambda s: s['grind_era'])
    middles, middle = {}, START['grind']
    for era in range(1, max([1, *grinds, *moved]) + 2):
        few = len(grinds[era]) < 5
        middle = middle - moved.get(era, 0) if few else float(np.median([s['grind'] for s in grinds[era]]))
        middles[era] = middle
    return middles


class Times:
    """How long a shot takes on a bag, learned from everyone's shots: tasted
    or not, each says the same about the beans. It's an average that leans on
    what's most alike: this bag, then these beans, then lately, then all.
    After a re-zero the beans still differ from each other as they did."""

    def __init__(self, shots, curves, what='total_s', moved=None):
        self.what, self.middles = what, grind_middles(shots, moved or {})
        self.place, self.curves_alike = _curves_alike(curves)
        self.shots = shots = [s for s in shots if s[what]]
        if not shots:
            return
        self.x = self._x([{**s, 'day': _day(s['pulled_at'])} for s in shots])
        seconds = [_flow(s) if what == 'flow_s' else s[what] for s in shots]
        self.inverse = np.linalg.inv(self._alike(self.x, self.x) + TIME_FROM['shot'] * np.eye(len(shots)))
        self.weights = self.inverse @ (np.log(seconds) - self._by_rule(self.x))

    def _x(self, rows):
        columns = {'era': 'grind_era', 'bean': 'bean', 'bag': 'bag_id', 'day': 'day'}
        return {**{name: np.array([r[column] for r in rows]) for name, column in columns.items()},
                'step': np.array([r['grind'] - self.middles[r['grind_era']] for r in rows]),
                'gram': np.array([r['dose_g'] - 18.0 for r in rows]),
                'profile': np.array([self.place[r['profile_id']] for r in rows])}

    def _by_rule(self, x):
        return TYPICAL[self.what] + PER_STEP * x['step'] + PER_GRAM * x['gram']

    def _alike(self, a, b):
        same = {k: a[k][:, None] == b[k][None, :] for k in ('era', 'bean', 'bag')}
        apart = np.abs(a['day'][:, None] - b['day'][None, :])
        return (TIME_FROM['all'] + sum(TIME_FROM[k] * same[k] for k in same)
                + TIME_FROM['profile'] * self.curves_alike[a['profile']][:, b['profile']]
                + TIME_FROM['lately'] * same['era'] * np.exp(-apart / TIME_DAYS)
                + TIME_FROM['step'] * same['era'] * np.outer(a['step'], b['step'])
                + TIME_FROM['gram'] * np.outer(a['gram'], b['gram']))

    def predict(self, settings, bag, era, now):
        """(the log seconds to expect, how far out one shot could be, squared)
        for each setting on this bag."""
        there = {'grind_era': era, 'bean': bag['bean'], 'bag_id': bag['id'], 'day': _day(now)}
        x = self._x([{**s, **there} for s in settings])
        spread = (sum(TIME_FROM[k] for k in ('all', 'era', 'bean', 'bag', 'profile', 'lately', 'shot'))
                  + TIME_FROM['step'] * x['step'] ** 2 + TIME_FROM['gram'] * x['gram'] ** 2)
        if not self.shots:
            return self._by_rule(x), spread
        alike = self._alike(x, self.x)
        spread = np.maximum(spread - (alike @ self.inverse * alike).sum(1), TIME_FROM['shot'])
        return self._by_rule(x) + alike @ self.weights, spread

    def grinds_for(self, log_seconds, settings, bag, era, now):
        """The grind at which each of these settings would take that long on
        this bag. The forecast is a straight line in the grind, so two points
        on it give the answer."""
        middle = self.middles[era]
        at, _ = self.predict([{**s, 'grind': middle} for s in settings], bag, era, now)
        finer, _ = self.predict([{**settings[0], 'grind': middle - 1}], bag, era, now)
        per_step = min(at[0] - finer[0], PER_STEP / 3)     # coarser never takes longer
        return middle + (log_seconds - at) / per_step

    def lines(self, profile_ids, bag, era, now):
        """{profile: [a, b, c]}: on this bag a shot takes e^(a + b * grind +
        c * dose) seconds. The forecast is a straight line in both, so three
        points on it say it for any grind and dose the page is set to."""
        points = [{'profile_id': p, 'grind': grind, 'dose_g': dose}
                  for p in profile_ids for grind, dose in ((0, 0), (1, 0), (0, 1))]
        at = self.predict(points, bag, era, now)[0].reshape(-1, 3)
        return {p: [float(a), float(finer - a), float(more - a)] for p, (a, finer, more) in zip(profile_ids, at)}


##### the taste to expect #####

def _own_doubts(spread):
    """How far out each of these scores could be by itself, given how they
    vary together (their covariance). What moves them all at once, like how
    strictly he scores, is left out: any two of these, squared and added, make
    the doubt about the gap between those two, as near as can be."""
    n = len(spread)
    pairs = list(combinations(range(n), 2))
    if not pairs:
        return np.zeros(n)
    gaps = [spread[i, i] + spread[j, j] - 2 * spread[i, j] for i, j in pairs]
    ends = [[float(k in pair) for k in range(n)] for pair in pairs]
    return np.sqrt(np.maximum(np.linalg.lstsq(np.array(ends), np.array(gaps), rcond=None)[0], 0))


class Taste:
    """The taste to expect from a setting that takes so long. `shots` are one
    taster's scored ones, at least one; `times` is Times() of everyone's.
    One that wasn't timed counts as long as it should have taken."""

    def __init__(self, shots, times, curves, now):
        self.now = _day(now)
        self.place, self.curves_alike = _curves_alike(curves)
        took = [np.log(s['total_s']) if s['total_s'] else
                times.predict([s], {'id': s['bag_id'], 'bean': s['bean']}, s['grind_era'], s['pulled_at'])[0][0]
                for s in shots]
        self.x = self._x(took, [{**s, 'ratio': s['out_g'] / s['dose_g']} for s in shots])
        self.beans = np.array([s['bean'] for s in shots])
        self.days = np.array([_day(s['pulled_at']) for s in shots])
        self.profiles = self._places(shots)
        self.taste = taste = np.array([s['taste'] for s in shots], float)
        alike = self._alike(self.x, np.zeros(len(shots)), self.beans, self.profiles)[0] + self._lately(self.days)
        self.inverse = np.linalg.inv(alike + NOISE * np.eye(len(shots)))
        # An average that knows 20 shots in one good month aren't 20 good months.
        share = self.inverse.sum(1)
        self.mean = share @ taste / share.sum()
        self.weights = self.inverse @ (taste - self.mean)

    @staticmethod
    def _x(log_seconds, settings):
        return np.array([[t, s['ratio'], s['temp_f'], s['dose_g']] for t, s in zip(log_seconds, settings)]) / SPREAD

    def _places(self, settings):
        return np.array([self.place[s['profile_id']] for s in settings])

    def _lately(self, days):
        return FROM_LATELY * np.exp(-np.abs(days[:, None] - self.days[None, :]) / LATELY_DAYS)

    def _alike(self, x, unsure, beans, profiles):
        """(how alike each of these settings is to each shot, about how many
        shots were like it). `unsure` is how far out its log seconds could be,
        squared: the likeness is averaged over that, so it's wider and lower."""
        wide = (1 + unsure / SPREAD[0] ** 2)[:, None]
        mine, theirs = x[:, 1:], self.x[:, 1:]
        rest = (mine ** 2).sum(1)[:, None] + (theirs ** 2).sum(1)[None, :] - 2 * mine @ theirs.T
        settings = np.exp(-0.5 * ((x[:, :1] - self.x[None, :, 0]) ** 2 / wide + np.maximum(rest, 0))) / np.sqrt(wide)
        bean = beans[:, None] == self.beans[None, :]
        curve = self.curves_alike[profiles][:, self.profiles]
        alike = settings * (ACROSS_BEANS + (1 - ACROSS_BEANS) * bean)
        return FROM_BEAN * bean + FROM_PROFILE * curve + FROM_SETTINGS * alike, (settings * curve).sum(1)

    def predict(self, settings, bean, log_seconds, unsure):
        """Three numbers for each setting on this bean: the taste to expect,
        how far out that could be, and about how many shots were like it."""
        alike, near = self._alike(self._x(log_seconds, settings), unsure, np.array([bean] * len(settings)),
                                  self._places(settings))
        alike = alike + self._lately(np.array([self.now]))
        doubt = FROM_BEAN + FROM_PROFILE + FROM_LATELY + self.settings_say(unsure)
        doubt = np.sqrt(np.maximum(doubt - (alike @ self.inverse * alike).sum(1), 0))
        return self.mean + alike @ self.weights, doubt, near

    def coffees(self, setting, log_seconds):
        """{bean: (the taste to expect of it today at this setting, how far
        out what's its own could be)}, so each is judged on the same recipe,
        profile and day. Few shots pull a coffee toward the usual."""
        x = self._x([log_seconds], [setting])
        close = np.exp(-0.5 * ((self.x - x) ** 2).sum(1))
        own = FROM_BEAN + FROM_SETTINGS * (1 - ACROSS_BEANS) * close
        usual = float(self.predict([setting], None, np.array([log_seconds]), np.zeros(1))[0][0])
        out = {}
        for bean in sorted(set(self.beans)):
            alike = own * (self.beans == bean)
            left = FROM_BEAN + FROM_SETTINGS * (1 - ACROSS_BEANS) - alike @ self.inverse @ alike
            out[bean] = usual + float(alike @ self.weights), math.sqrt(max(left, 0))
        return out

    def flavors(self, families):
        """{family: (what a coffee in it should score, how far out that could
        be)}, on the taster's usual recipe and in a usual month, so it can sit
        beside plain averages. `families` says which each shot's coffee is in,
        in words."""
        names = [name for name in FAMILIES if name in families]
        x = np.array([[float(f == name) for name in names] for f in families])
        spread = np.linalg.inv(x.T @ self.inverse @ x)
        score = spread @ x.T @ self.inverse @ self.taste
        # What the recipe, profile and month did for each shot, which `score`
        # leaves out: put back as it was on average, each coffee counting once.
        no_bean = np.array([''] * len(self.beans))
        shared = self._alike(self.x, np.zeros(len(no_bean)), no_bean, self.profiles)[0] + self._lately(self.days)
        did = shared @ self.inverse @ (self.taste - x @ score)
        usual = np.mean([did[self.beans == bean].mean() for bean in sorted(set(self.beans))])
        return {name: (float(at + usual), float(out)) for name, at, out in zip(names, score, _own_doubts(spread))}

    def profile_doubts(self, setting, log_seconds, profile_ids):
        """{profile id: how far out its score at this setting could be, next
        to the others'}."""
        n = len(profile_ids)
        settings = [{**setting, 'profile_id': p} for p in profile_ids]
        places = self._places(settings)
        alike = (self._alike(self._x([log_seconds] * n, settings), np.zeros(n), np.array([''] * n), places)[0]
                 + self._lately(np.full(n, self.now)))
        spread = FROM_PROFILE * self.curves_alike[places][:, places] - alike @ self.inverse @ alike.T
        return dict(zip(profile_ids, map(float, _own_doubts(spread))))

    @staticmethod
    def settings_say(unsure):
        """FROM_SETTINGS, less what not knowing the time leaves to chance."""
        return FROM_SETTINGS / np.sqrt(1 + 2 * unsure / SPREAD[0] ** 2)


##### the next shot #####

def _grind_limits(usual):
    """The lowest and highest half step allowed for a bean."""
    lowest, highest, _moves = KNOBS['grind']
    usual = _clip(usual, lowest, highest)
    low = max(lowest, usual - GRIND_FROM_USUAL)
    high = min(highest, usual + GRIND_FROM_USUAL)
    return float(np.ceil(low * 2) / 2), float(np.floor(high * 2) / 2)


def _inside(setting, usual):
    """The nearest setting inside the limits."""
    low, high = _grind_limits(usual)
    return {'grind': _clip(round(setting['grind'] * 2) / 2, low, high),
            'profile_id': setting['profile_id'],
            **{k: _clip(setting[k], KNOBS[k].low, KNOBS[k].high) for k in ('ratio', 'temp_f', 'dose_g')}}


def _of_shot(shot):
    return {'grind': shot['grind'], 'ratio': shot['out_g'] / shot['dose_g'], 'temp_f': shot['temp_f'],
            'dose_g': shot['dose_g'], 'profile_id': shot['profile_id']}


def _around(setting, usual, profile_ids):
    """This setting, and every change of one or two of its knobs that stays
    inside the limits."""
    changes = []
    for knob, (low, high, moves) in KNOBS.items():
        if knob == 'grind':
            low, high = _grind_limits(usual)
        for move in moves:
            value = setting[knob] + move
            if knob == 'temp_f':
                value = round(value)
            if low - 1e-9 <= value <= high + 1e-9:
                changes.append((knob, value))
    changes += [('profile_id', p) for p in profile_ids if p != setting['profile_id']]
    out = [dict(setting)] + [{**setting, knob: value} for knob, value in changes]
    for i, (knob, value) in enumerate(changes):
        out += [{**setting, knob: value, other: theirs} for other, theirs in changes[i + 1:] if other != knob]
    return out


def _reachable(setting, last):
    """Within one shot's biggest moves of the last one?"""
    slack = {'temp_f': 0.5}   # suggestions are in whole degrees
    return all(abs(setting[k] - last[k]) <= max(KNOBS[k].moves) + slack.get(k, 0) + 1e-9 for k in KNOBS)


def _way(shot):
    """1 to move away from sour, -1 away from bitter, 0 for neither, or for a
    shot as sour as it was bitter: moving one knob would only trade one for
    the other."""
    lean = (shot['sour'] or 0) - (shot['bitter'] or 0)
    return (lean > 0) - (lean < 0)


# Said after a shot that was sour and bitter at once.
UNEVEN = ('Sour and bitter at once usually means the water ran through unevenly, '
          'so check the puck prep (even spread, level tamp) too.')


def _no_worse(setting, last, way):
    """Not a change that makes a sour shot sourer, or a bitter one bitterer?
    Coarser, cooler and shorter all pull toward sour."""
    return (way * (last['grind'] - setting['grind']) > -1e-9
            and way * (setting['temp_f'] - last['temp_f']) > -1e-9
            and way * (setting['ratio'] - last['ratio']) > -1e-9)


def _grind_fix(last, mine=True):
    """Which way to move the grind after a shot that ran far too fast or slow
    (-1 finer, 1 coarser), what the shot did ('ran fast (13 s)'), and that way
    in words; None when it ran all right, or tasted good anyway. Someone
    else's shot (not `mine`) says how the beans run but not what this taster
    likes, so tasting good to them doesn't let it off, and nor does one nobody
    tasted."""
    flow = _flow(last)
    if not flow or (mine and last['taste'] is not None and last['taste'] >= TASTED_GOOD):
        return None
    ran = f"{last['flow_s']:.0f} s"
    if flow < FLOW_FAST:
        return -1, f'ran fast ({ran})', 'finer'
    if flow > FLOW_SLOW:
        return 1, f'ran slow ({ran})', 'coarser'
    return None


def _say_reset(knobs):
    """What to tell James about knobs set too far outside the limits, as a
    list of no sentences or one."""
    names = [{'grind': 'grind', 'ratio': 'grams out', 'temp_f': 'water temp', 'dose_g': 'dose'}[k] for k in knobs]
    return [f"The last shot's {' and '.join(names)} went far outside the limits, so reset to this."] if names else []


def _settable(setting, way=0):
    """A setting in numbers the grinder, scale and machine can be set to, and
    the ratio those make: what's scored is what's shown. Grams out round to
    the nearest, or the way of _way, so rounding alone never makes a sour shot
    shorter or a bitter one longer."""
    low, high, _moves = KNOBS['ratio']
    dose_g = round(setting['dose_g'], 1)
    out_g = dose_g * setting['ratio']
    out_g = math.ceil(out_g - 1e-6) if way > 0 else math.floor(out_g + 1e-6) if way < 0 else round(out_g)
    out_g = _clip(out_g, math.ceil(low * dose_g - 1e-6), math.floor(high * dose_g + 1e-6))
    return {'grind': round(setting['grind'] * 2) / 2, 'dose_g': dose_g, 'out_g': out_g, 'ratio': out_g / dose_g,
            'temp_f': round(setting['temp_f'], 1), 'profile_id': setting['profile_id']}


def suggest(shots, bag, profile_ids, curves, now, taster, era=None, moved=None):
    """What to set for this taster's next shot from this bag: {'next': ...,
    'safe': ..., 'why': ..., 'times': ...}, or None with no profile to use.

    `shots` is everyone's every shot, oldest first; `bag` has its id and bean;
    `profile_ids` are the profiles on the machine; `curves` is curves_of()
    every profile, on or off; `era` is the grind era the next shot is in
    (grind_era), the latest shot's unless said; `moved` is {era: how far the
    grind numbers moved at the re-zero that started it}. 'next' and 'safe' are
    settings (see _settable), each with the `seconds` it should take, and the
    taste to `expect`, how far `out` that could be and how many shots were
    `near` it, all three None where they mean nothing. 'why' is what a rule
    had to say about them, if one did. 'times' is Times.lines, for settings
    changed by hand.
    """
    if not profile_ids:
        return None
    good = [s for s in shots if not s['bad']]
    theirs = [s for s in shots if s['taster'] == taster]
    latest_era = max((s['grind_era'] for s in shots), default=1)
    era = latest_era if era is None else era
    last = next((s for s in reversed(theirs) if s['bag_id'] == bag['id'] and s['grind_era'] == era), None)
    known = scored(theirs)[-MODEL_SHOTS:]
    # The next shot's era is always in there, though it may be several past the
    # last good shot's: re-zeroed, a gusher, and re-zeroed again.
    told = era in (moved or {})
    moved = {era: 0, **(moved or {})}
    times, flows = (Times(good[-MODEL_SHOTS:], curves, what, moved) for what in ('total_s', 'flow_s'))
    model = Taste(known, times, curves, now) if known else None
    lines = times.lines(profile_ids, bag, era, now)

    # The grind these beans usually take: the one that should flow for the
    # usual time. No suggestion goes far from it.
    recent = last or (known[-1] if known else None)
    on = recent['profile_id'] if recent and recent['profile_id'] in profile_ids else profile_ids[0]
    start = {**START, 'profile_id': on}
    usual = float(flows.grinds_for(np.log(FLOW_USUAL), [start], bag, era, now)[0])

    def score(settings):
        at, unsure = times.predict(settings, bag, era, now)
        return model.predict(settings, bag['bean'], at, unsure)

    def pick(setting):
        expected = doubt = near = None
        if model:
            expected, doubt, near = (float(v[0]) for v in score([setting]))
            expected = _clip(expected, 1, 10)
        seconds = float(np.exp(times.predict([setting], bag, era, now)[0][0]))
        return {**setting, 'expect': expected, 'out': doubt, 'near': near, 'seconds': seconds}

    why = []
    if era > latest_era and shots:
        why.append('The grinder was re-zeroed since the last shot, so '
                   + ('this grind is in the new numbers.' if told else "grinds from before don't count."))
    # After a shot that ran far too fast or slow, the grind goes the other way
    # whatever the model says: it may never have seen one like it. Whoever
    # pulled it, since the grinder and the beans are everyone's.
    newest = next((s for s in reversed(good) if s['bag_id'] == bag['id'] and s['grind_era'] == era), None)
    fix = _grind_fix(newest, mine=newest['taster'] == taster) if newest else None

    def fixed(options):
        """The options that way from it, or if none are, those a step that way."""
        if not fix:
            return options
        move, ran, finer = fix
        step = _clip(round((newest['grind'] + move) * 2) / 2, KNOBS['grind'].low, KNOBS['grind'].high)
        whose = 'Your' if newest['taster'] == taster else f"{newest['taster']}'s"
        ran = f"{whose} last shot from this bag {ran}"
        if (step - newest['grind']) * move <= 0:
            why.insert(0, f"{ran}, but the grind is at its limit and can't go {finer}.")
            return options
        why.insert(0, f'{ran}, so this one is ground {finer}.')
        return ([s for s in options if (s['grind'] - newest['grind']) * move > 0]
                or [{**s, 'grind': step} for s in options])

    if not model:
        only = pick(fixed([_settable(_inside({**start, 'grind': usual}, usual))])[0])
        why.append('Nothing tasted yet, so this is a standard starting point.')
        return {'next': only, 'safe': only, 'why': ' '.join(why), 'times': lines}

    # The best shot pulled so far, as it would be on this bag: ground to take
    # as long as it took.
    pulled = [s for s in known if s['profile_id'] in profile_ids and s['total_s']]
    if pulled:
        settings = [_of_shot(s) for s in pulled]
        grinds = times.grinds_for(np.log([s['total_s'] for s in pulled]), settings, bag, era, now)
        pulled = [_inside({**s, 'grind': g}, usual) for s, g in zip(settings, grinds)]
    pulled = pulled or [_inside({**start, 'grind': usual}, usual)]
    best = pulled[int(np.argmax(score(pulled)[0]))]

    options, way = _around(best, usual, profile_ids), 0
    if last:
        # What it was, and the nearest to that a suggestion may ask for. A
        # knob too far outside the limits to step back in goes there at once.
        # Its grind may be past these beans' usual range: that's where the
        # next one is looked for.
        logged = _of_shot(last)
        near = _clip(usual, logged['grind'] - GRIND_FROM_USUAL, logged['grind'] + GRIND_FROM_USUAL)
        was = _inside(logged, near)
        reset = [k for k in KNOBS if not _reachable({**logged, k: was[k]}, logged)]
        back = {**logged, **{k: was[k] for k in reset}}
        options = [s for s in options + _around(was, near, profile_ids)
                   if s['profile_id'] in profile_ids and _reachable(s, back)]
        way = _way(last) if not last['bad'] else 0
        why += _say_reset(reset)
        if not last['bad'] and last['sour'] and last['bitter']:
            why.append(UNEVEN)
    options = [_settable(s, way) for s in options]
    if way:
        # The rule for a fast or slow shot has the last word on the grind.
        options = [s for s in options
                   if _no_worse({**s, 'grind': was['grind']} if fix else s, was, way)] or options
    options = fixed(options)
    expected, doubt, _near = score(options)
    return {'next': pick(options[int(np.argmax(expected + EXPLORE * doubt))]),
            'safe': pick(options[int(np.argmax(expected))]),
            'why': ' '.join(why) or None, 'times': lines}


# What isn't worth calling a change from the bag's last shot (the page's "was"
# notes): about what a scale or the machine is off by.
CHANGE_WITHIN = {'grind': 0.01, 'dose_g': 0.31, 'out_g': 3.01, 'temp_f': 0.51}
SETTINGS = (*CHANGE_WITHIN, 'profile_id')

# How close a shot must be to a suggestion to count as following it. What's
# set before the shot has to match: the same grind, profile and water temp,
# and a dose short of the smallest change a suggestion makes (0.5 g). Grams
# out is where the shot stopped, which the page doesn't let you choose, so
# only missing it by more than 4 g counts as going your own way: about as far
# as a shot runs on. Each shot keeps the suggestions it was shown
# (routes/espresso.py), so if this changes every shot can be labelled again.
FOLLOW_WITHIN = {'grind': 0.01, 'dose_g': 0.41, 'temp_f': 0.51, 'out_g': 4.01}


def followed(shot, suggestion):
    """Was this shot pulled the way the suggestion said?"""
    return (shot['profile_id'] == suggestion['profile_id']
            and all(abs(shot[k] - suggestion[k]) <= by for k, by in FOLLOW_WITHIN.items()))


# Grams that still land in the cup after the number the page says to stop at:
# what the first shots averaged, counted as this many until there are more.
RUN_ON, RUN_ON_AS = 1.6, 5


def run_on(shots):
    """How many grams shots run on by, from the newest 30 pulled on a
    suggestion. Each keeps what it was shown, as JSON in `shown`: 'stop_g' is
    the number it was told to stop at, and before there was one, 'out_g' was.
    Measured from the grams it was meant to make, this would learn its own
    allowance away."""
    over = []
    for s in [s for s in shots if s['pick'] and s['shown'] and not s['bad']][-30:]:
        said = json.loads(s['shown'])[s['pick']]
        over.append(s['out_g'] - said.get('stop_g', said['out_g']))
    return _clip((RUN_ON * RUN_ON_AS + sum(over)) / (RUN_ON_AS + len(over)), 0, 4)


##### a profile to try #####

# Curves worth programming, all of known shapes: the only ones
# profile_to_try offers, so it never makes one up. All five steps are given,
# as the machine asks for them, and the last is held until you stop. `why` is
# what the curve is for.
Curve = namedtuple('Curve', 'label why steps')
KNOWN_CURVES = (
    Curve('Long soak, 9 bar, 6 bar tail', 'A long gentle soak and a short peak, then easing off late, a common fix for '
          'bitterness.', ((12.5, 1), (2, 3), (2, 6), (10, 9), (30, 6))),
    Curve('6 bar all the way', 'Never over 6 bar: gentler on the puck, so a fine grind is less likely to clog.',
          ((3.5, 2), (30, 6), (2, 6), (2, 6), (2, 6))),
    Curve('Long soak, then 6 bar', 'A long gentle soak that never goes over 6 bar.',
          ((12.5, 1), (2, 3), (30, 6), (2, 6), (2, 6))),
    Curve('Lever style, 9 falling to 6', 'Peaks early and falls the whole way, as a spring lever machine does.',
          ((6, 3), (8, 9), (5, 8), (5, 7), (30, 6))),
    Curve('Short start, 9 bar held', 'The classic: a short soak, then 9 bar to the end.',
          ((5, 3), (30, 9), (2, 9), (2, 9), (2, 9))),
)
# Nearer than this to a profile that was ever saved, a curve isn't new.
SAME_CURVE = 0.5
# Scored shots the newest profile gets before another is offered. Programming
# one takes a while at the machine and a few shots say little, so this is a
# thing for every month or so, not every day (James, 2026-12-24).
FAIR_TRY = 10


def profile_to_try(shots, profiles, now, taster):
    """A profile to program next, from KNOWN_CURVES; None when there's nothing
    to go on, or none left. `shots` is everyone's every shot, oldest first;
    `profiles` is every one saved.

    While the newest profile on the machine hasn't had its FAIR_TRY, just
    {'waiting': that profile, 'tried': its scored shots}. After that:
    {'curves': the ones never saved, best first, 'letter': the slot to put it
    in, 'replaces': the profile there now, if one is, 'like': the saved
    profile most like the first curve among those with scored shots}. Best is
    as for "Try next": the taste to expect, plus credit for doubt."""
    on = [p for p in profiles if p['active']]
    known = scored(s for s in shots if s['taster'] == taster)[-MODEL_SHOTS:]
    if not on or not known:
        return None
    newest = max(on, key=lambda p: p['id'])
    tried = sum(s['profile_id'] == newest['id'] for s in known)
    if tried < FAIR_TRY:
        return {'waiting': newest, 'tried': tried}
    saved = curves_of(profiles)
    fresh = {c: curve(c.steps) for c in KNOWN_CURVES}
    fresh = {c: bars for c, bars in fresh.items() if all(_gap(bars, theirs) >= SAME_CURVE for theirs in saved.values())}
    if not fresh:
        return None

    # Each on the latest shot's bean and settings, taking as long as it took,
    # so only the curve differs.
    last, curves = known[-1], {**saved, **fresh}
    times = Times([s for s in shots if not s['bad']][-MODEL_SHOTS:], curves)
    took = np.log(last['total_s']) if last['total_s'] else TYPICAL['total_s']
    asked = list(fresh) + [p['id'] for p in on]
    expected, doubt, _near = Taste(known, times, curves, now).predict(
        [{**_of_shot(last), 'profile_id': key} for key in asked], last['bean'],
        np.full(len(asked), took), np.zeros(len(asked)))
    worth = dict(zip(asked, expected + EXPLORE * doubt))
    expected = dict(zip(asked, expected))
    best = sorted(fresh, key=lambda c: -worth[c])

    # Into a slot with nothing on; else over one whose pump drops off early;
    # else over the one expected to taste worst. Never over the best.
    free = [letter for letter in LETTERS if letter not in {p['letter'] for p in on}]
    ranked = sorted(on, key=lambda p: expected[p['id']])
    replaces = None if free else min(ranked[:-1] or ranked, key=lambda p: drops_off(p) is None)
    pulled = {s['profile_id'] for s in known}
    return {'curves': best, 'letter': free[0] if free else replaces['letter'], 'replaces': replaces,
            'like': min((p for p in profiles if p['id'] in pulled), key=lambda p: _gap(saved[p['id']], fresh[best[0]]))}


##### comparing prep tools #####

def steadiness(times, used):
    """How much shots vary in time on the same settings, with a prep tool and
    without: {'with': share of the time, 'without': the same, 'ratio': one
    over the other, 'low' and 'high': where the ratio is, 8 times in 10,
    'longer': how much longer shots take with it}. `used` says for each of
    times.shots whether it had the tool; None leaves a shot out.

    Each shot is held against what all the others say it should have taken,
    so a slow bag or a new grind isn't taken for unsteadiness."""
    own = np.diag(times.inverse)
    out = times.weights / own                      # log seconds past what the rest say
    z = times.weights / np.sqrt(own)               # the same, over how far out that could be
    used = np.array([-1 if u is None else int(u) for u in used])
    groups = [z[used == 1], z[used == 0]]
    if min(map(len, groups)) < 2:
        return None
    # About the group's own average: running longer isn't running unsteadily.
    spread = [math.sqrt(((g - g.mean()) ** 2).sum() / (len(g) - 1)) for g in groups]
    if not spread[1]:
        return None     # two or three shots alike to the second: nothing to divide by
    ratio, reach = spread[0] / spread[1], 1.282 * math.sqrt(sum(1 / (2 * (len(g) - 1)) for g in groups))
    shot = math.sqrt(TIME_FROM['shot'])
    return {'with': shot * spread[0], 'without': shot * spread[1], 'ratio': ratio, 'low': ratio * math.exp(-reach),
            'high': ratio * math.exp(reach), 'longer': math.expm1(out[used == 1].mean() - out[used == 0].mean())}


def prep_turn(compared, n):
    """Which of the prep tools being compared (one or two ids) the next shot
    uses, n shots into the log: its id, or None for neither. Two take turns,
    and one alone is used every other shot. Each two shots have one of each,
    in a random order, so neither gets all of a bag's first shots."""
    pair, place = divmod(n, 2)
    return random.Random(pair).sample([*compared, None][:2], 2)[place]


def prep_sides(used, compared):
    """For each shot, True if it used the first tool being compared, False if
    the other one (or none, for one tool alone), and None if it doesn't count:
    prep wasn't asked, it used both or neither, or it's from before the two
    ran side by side. `used` is each shot's set of prep ids, oldest first, or
    None."""
    first, other = [*compared, None][:2]
    sides = [None if ids is None or (other is not None and (first in ids) == (other in ids)) else first in ids
             for ids in used]
    if True not in sides or False not in sides:
        return [None] * len(sides)
    start = max(sides.index(True), sides.index(False))
    return [side if i >= start else None for i, side in enumerate(sides)]


##### coffees, profiles and flavors, judged alike #####

# The words on a bag that put it in a flavor family.
SWEET = re.compile('choc|cocoa|cacao|nut|almond|hazel|pecan|caramel|toffee|brown sugar|molasses|praline|fudge'
                   '|brownie')
FRUIT = re.compile('berry|berries|fruit|citrus|lemon|lime|orange|peach|apricot|plum|cherry|grape|floral|jasmine|apple'
                   '|melon|mango|currant|tangerine|wine|tropical|hibiscus|bergamot')
FAMILIES = ('Chocolate, nut or caramel', 'Chocolate and fruit', 'Fruit or floral', 'Neither')
LIKELY = 1.96     # doubts each side of a score that hold the true one 19 times in 20


def flavor_family(notes):
    """What a bag's tasting notes promise, in words for the History page."""
    sweet, fruit = SWEET.search(notes.lower()), FRUIT.search(notes.lower())
    return FAMILIES[1 if sweet and fruit else 0 if sweet else 2 if fruit else 3]


def fair_scores(shots, profiles, notes, now, taster, beside=()):
    """What each coffee and each profile should score for this taster today,
    all on one recipe: the safe pick for a new bag, taking as long as that
    should. And how each flavor family does. `notes` is {bag id: its tasting
    notes}; `beside` is the profiles to hold against each other. None with
    nothing scored or no profile on; else {'coffees': {bean: (score, how far
    out what's its own could be)}, 'profiles': {id: score}, 'beside': {id: how
    far out that could be, next to the others there}, 'flavors': [{'name',
    'score', 'doubt', 'coffees': [(bean, average, scored shots)]}]}, the
    families in one order."""
    on = [p['id'] for p in profiles if p['active']]
    known = scored(s for s in shots if s['taster'] == taster)[-MODEL_SHOTS:]
    if not on or not known:
        return None
    curves = curves_of(profiles)
    recipe = suggest(shots, {'id': 0, 'bean': ''}, on, curves, now, taster)['safe']
    model = Taste(known, Times([s for s in shots if not s['bad']][-MODEL_SHOTS:], curves), curves, now)
    pulled, took = sorted({s['profile_id'] for s in known} | set(beside)), np.log(recipe['seconds'])
    scores, _doubt, _near = model.predict([{**recipe, 'profile_id': p} for p in pulled], None,
                                          np.full(len(pulled), took), np.zeros(len(pulled)))
    # A coffee is in one family, by what all its bags say.
    said = {bean: ' '.join(notes.get(bag) or '' for bag in sorted(bags))
            for bean, bags in bags_of(known, lambda s: s['bean']).items()}
    family = {bean: flavor_family(text) for bean, text in said.items()}
    coffees = averages(known, lambda s: s['bean'])
    flavors = [{'name': name, 'score': score, 'doubt': doubt,
                'coffees': [(bean, average, n) for bean, n, average, _best in coffees if family[bean] == name]}
               for name, (score, doubt) in model.flavors([family[s['bean']] for s in known]).items()]
    return {'coffees': model.coffees(recipe, took), 'profiles': dict(zip(pulled, map(float, scores))),
            'beside': model.profile_doubts(recipe, took, list(beside)) if beside else {}, 'flavors': flavors}


##### upkeep #####

def upkeep_state(kind, done, shots, now):
    """How this kind of upkeep stands: {'last': when it was last done, 'days'
    and 'shots': how many since, 'due'}. None if it never was: he may not do
    it, and nothing says since when. `kind` has every_days and every_shots,
    either or both None; whichever comes round first makes it due."""
    if not done:
        return None
    last = max(done)
    days, since = (now.date() - last.date()).days, sum(s['pulled_at'] > last for s in shots)
    due = any(every and passed >= every for every, passed in ((kind['every_days'], days), (kind['every_shots'], since)))
    return {'last': last, 'days': days, 'shots': since, 'due': due}


##### how it's going #####

def summary(shots):
    """The numbers at the top of the history page. `pick` is None on shots
    from before there were suggestions."""
    good = scored(shots)
    taken = [s['taste'] for s in good if s['pick']]
    own = [s['taste'] for s in good if s['pick'] == '']
    return {'last_10': _average(s['taste'] for s in good[-10:]), 'all': _average(s['taste'] for s in good),
            'taken': _average(taken), 'taken_n': len(taken), 'own': _average(own), 'own_n': len(own)}


def averages(shots, key):
    """[(key, shots, average taste, best taste)] over the scored shots, the
    best average first."""
    rows = [(k, len(group), _average(s['taste'] for s in group), max(s['taste'] for s in group))
            for k, group in _groups(scored(shots), key).items()]
    return sorted(rows, key=lambda row: -row[2])


def bags_of(shots, key):
    """{key: the ids of the bags its scored shots came from}: the bags behind
    each row of averages(shots, key)."""
    return {k: {s['bag_id'] for s in group} for k, group in _groups(scored(shots), key).items()}


# What the history page can plot taste against: its name, and how wide a band
# of it is averaged together.
PLOTS = {
    'grind': ('Grind, against the bean\'s usual', 0.5),
    'ratio': ('Ratio: g out per g in', 0.2),
    'temp_f': ('Water temp, F', 1),
    'dose_g': ('Dose, g', 0.5),
    'flow_s': ('Flow time, s', 4),
    'total_s': ('Total time, s', 5),
}


def against(shots, knob):
    """(points, bands) for taste against a knob. A point is (value, taste
    above its bag's average, shot): a bag James just didn't like doesn't count
    against its settings. Bags with under 3 shots are left out. A band is
    (middle value, average, shots), at least 3 shots each."""
    usual = _usuals([s for s in shots if not s['bad']])
    points = []
    for group in _groups(scored(shots), lambda s: s['bag_id']).values():
        if len(group) < 3:
            continue
        mean = _average(s['taste'] for s in group)
        for s in group:
            if knob == 'grind':
                value = s['grind'] - usual[s['bean'], s['grind_era']]
            elif knob == 'ratio':
                value = s['out_g'] / s['dose_g']
            else:
                value = s[knob]
            if value is not None:
                points.append((value, s['taste'] - mean, s))
    width = PLOTS[knob][1]
    bands = [(_average(p[0] for p in band), _average(p[1] for p in band), len(band))
             for _, band in sorted(_groups(points, lambda p: round(p[0] / width)).items()) if len(band) >= 3]
    return points, bands


def running(values, over=10):
    """The average of each value and up to `over` - 1 before it."""
    return [_average(values[max(0, i - over + 1):i + 1]) for i in range(len(values))]
