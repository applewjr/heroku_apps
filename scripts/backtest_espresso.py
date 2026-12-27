"""Backtest the espresso suggestions (functions/espresso.py).

    python scripts/backtest_espresso.py             all of it, about a minute
    python scripts/backtest_espresso.py time        or one part
    python scripts/backtest_espresso.py forward
    python scripts/backtest_espresso.py simulate

Reads the shots from MySQL (SELECT only) and reports:

- Time: how long the page would have said each shot takes, from the shots
  before it, against how long it took. `Inside its range` should be near 80%.
- Forward: what the page would have said before each of James's shots, from
  the shots before it, against what happened. No model gets single cups right
  (the same settings on the same bag move the taste by about 1.2 points), so
  look at the rest: `too high by` should be near 0, `in its range` near 80%,
  and `log score` as high as it goes. It rewards being close and honest about
  the doubt, and 0.05 more is a real gain.
- Simulated: 8 new bags of 8 shots, pulled from today on in made-up worlds.
  Each world is one way coffee could be that agrees with every shot in the
  log, so its effects are the size the log shows. What a shot is worth there
  is known exactly, so this is what a change to the suggestions is judged by.
  What decides taste isn't known, so there are two kinds of world: one where
  it's how long the shot takes, and one where it's the grind setting.

Run it before and after a change, on the same log. A gain smaller than twice
its +/- is no gain.
"""

import os

os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')   # the worlds run side by side instead

import math  # noqa: E402
import multiprocessing  # noqa: E402
import sys  # noqa: E402
from datetime import datetime, timedelta  # noqa: E402

import numpy as np  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))

from functions import espresso as esp  # noqa: E402
from routes.espresso import JAMES, REZEROS_SQL, _read, _rows  # noqa: E402

FIRST = 80                # scored shots to learn from before the first forecast
WORLDS = 40
BAGS, SHOTS = 8, 8        # new bags in each world, and shots from each
WORKERS = max((os.cpu_count() or 2) // 2, 1)
GRINDS_FROM = 3           # the grind era of December 2026, whose numbers the grinds below are in

##### the log #####


class Log:
    """What the tests start from."""

    def __init__(self, profiles, shots, rezeros):
        self.shots, self.rezeros = shots, rezeros
        self.curves = esp.curves_of(profiles)
        self.on = [p['id'] for p in profiles if p['active']]
        self.ran = [s for s in shots if not s['bad']]
        self.usual = esp._usuals(self.ran)
        self.scored = [s for s in esp.scored(shots) if s['taster'] == JAMES]
        self.timed = [s for s in self.scored if s['total_s']]     # all a world can be bent to
        # What the next shot's grind is in, as the page works it out: the next
        # era already, if the grinder was re-zeroed since the last shot.
        self.era = esp.grind_era(shots, [z['zeroed_at'] for z in rezeros])
        self.moved = esp.moved_at(shots, rezeros)
        self.renumbered = sum(steps for era, steps in self.moved.items() if era > GRINDS_FROM)
        waits = esp._groups([s for s in self.ran if s['total_s'] and s['flow_s']], lambda s: s['profile_id'])
        self.waits = {p: float(np.median([max(s['total_s'] - s['flow_s'], 0) for s in group])) for p, group in waits.items()}

    def before(self, shot):
        """(every shot before this one, how far the grind numbers had moved at
        each re-zero by then), as the page would have read them. The shot's own
        era is always in there, as in esp.suggest: the last good shot's may be
        several back."""
        shots = [s for s in self.shots if s['pulled_at'] < shot['pulled_at']]
        rezeros = [z for z in self.rezeros if z['zeroed_at'] <= shot['pulled_at']]
        return shots, {shot['grind_era']: 0, **esp.moved_at(shots, rezeros)}


def page_times(before, curves, moved):
    """How long shots take, learned from what the page would learn it from."""
    return esp.Times([s for s in before if not s['bad']][-esp.MODEL_SHOTS:], curves, moved=moved)


def _day(when):
    return (when - datetime(2023, 1, 1)).total_seconds() / 86400


##### shot times #####

FIRST_TIMED = 60          # timed shots to learn from before the first forecast


def shot_times(log):
    """Each timed shot's total seconds, from the shots before it."""
    rows = []
    for s in [s for s in log.ran if s['total_s'] and s['flow_s']][FIRST_TIMED:]:
        before, moved = log.before(s)
        times = page_times(before, log.curves, moved)
        at, spread = times.predict([s], {'id': s['bag_id'], 'bean': s['bean']}, s['grind_era'], s['pulled_at'])
        waits = [p['total_s'] - p['flow_s'] for p in times.shots if p['flow_s'] and p['profile_id'] == s['profile_id']]
        rows.append((s['total_s'], np.exp(at[0]), np.median(waits or [8]) + esp.FLOW_USUAL,
                     abs(np.log(s['total_s']) - at[0]) < 1.2816 * np.sqrt(spread[0]), s['pulled_at'] >= esp.TAPPED_SINCE))
    if not rows:
        return print('Shot time: not enough shots')
    took, said, usual, inside, since = np.array(rows, float).T
    for title, which in (('all', since >= 0), (f'since {esp.TAPPED_SINCE:%Y-%m-%d}', since == 1)):
        if which.any():
            miss = [np.abs(guess - took)[which].mean() for guess in (said, usual)]
            print(f'Shot time, {title} ({which.sum()} shots): misses by {miss[0]:.1f} s, always saying the usual by {miss[1]:.1f}; '
                  f'inside its range {inside[which].mean():.0%}')


##### forward #####

def forecast(before, shot, curves, moved):
    """(the taste the page would have expected of this shot, how far out one
    cup could be, squared). Keep it in step with functions/espresso.py."""
    times = page_times(before, curves, moved)
    theirs = [s for s in esp.scored(before) if s['taster'] == shot['taster']][-esp.MODEL_SHOTS:]
    setting = {**shot, 'ratio': shot['out_g'] / shot['dose_g']}
    at, unsure = times.predict([setting], {'id': shot['bag_id'], 'bean': shot['bean']}, shot['grind_era'], shot['pulled_at'])
    expected, doubt, _near = esp.Taste(theirs, times, curves, shot['pulled_at']).predict([setting], shot['bean'], at, unsure)
    chance = esp.FROM_SETTINGS - esp.Taste.settings_say(unsure)      # it may not take as long as that
    return float(expected[0]), float(doubt[0]) ** 2 + float(chance[0]) + esp.NOISE


def report(name, expected, spread, real):
    """One line on how these forecasts did, `spread` being each one's squared
    doubt about a single cup."""
    miss, z = expected - real, (expected - real) / np.sqrt(spread)
    print(f'  {name:36s} miss {np.abs(miss).mean():.2f}   too high by {miss.mean():+.2f}   in its range {np.mean(np.abs(z) < 1.2816):4.0%}   '
          f'log score {np.mean(-0.5 * np.log(2 * np.pi * spread) - 0.5 * z ** 2):.3f}')


def forward(log, forecasts):
    """Each of `forecasts`, {name: a function like forecast}, on every shot
    after the FIRST."""
    asked = log.scored[FIRST:]
    if not asked:
        return print('Forward: not enough shots')
    real = np.array([s['taste'] for s in asked], float)
    past = [log.before(s) for s in asked]
    rows = {name: np.array([f(before, s, log.curves, moved) for (before, moved), s in zip(past, asked)]) for name, f in forecasts.items()}
    lately = np.array([np.mean([s['taste'] for s in log.scored[:i]][-20:]) for i in range(FIRST, len(log.scored))])
    rows['the average of the last 20'] = np.c_[lately, np.full(len(asked), 2.0)]
    since = np.array([s['pulled_at'] >= esp.TAPPED_SINCE for s in asked])   # the log had stopped for two years
    for title, which in (('all', since | True), (f'since {esp.TAPPED_SINCE:%Y-%m-%d}', since)):
        if not which.any():
            continue
        print(f'Forward, {title} ({which.sum()} shots)')
        for name, row in rows.items():
            report(name, row[which, 0], row[which, 1], real[which])


##### simulated #####

# How much of the difference between two shots' tastes each thing explains, in
# points squared, and how far apart two settings are before one says little
# about the other: log seconds or grind steps, ratio, degrees, grams. Fitted to
# the 245 scored shots of 2026-12-26, twice: once with how long a shot took,
# once with its grind against the bean's usual.
KINDS = {
    'shot time': {'bean': 0.19, 'profile': 0.72, 'settings': 0.81, 'cup': 1.2, 'lately': 0.46, 'apart': (0.25, 0.24, 2.6, 1.8)},
    'grind': {'bean': 0.22, 'profile': 0.58, 'settings': 0.69, 'cup': 1.35, 'lately': 0.48, 'apart': (1.77, 0.37, 2.3, 1.34)},
}
ACROSS_BEANS, LATELY_DAYS, CURVE_APART = 0.6, 147, 1.8
WAVES = 400                   # to draw a smooth random surface from; more is smoother and slower
TIME_SCATTER = 0.145          # of a shot's log seconds, on the same settings and bag
OVER, OVER_SCATTER = 1.7, 0.9   # grams out past what was asked for


class World:
    """One way taste could depend on the settings: a random smooth surface,
    then bent to agree with the log as closely as a cup's own noise lets it."""

    def __init__(self, seed, log, kind):
        rng = self.rng = np.random.default_rng(seed)
        self.log, self.kind, self.of = log, kind, KINDS[kind]
        shots = log.timed
        taste = np.array([s['taste'] for s in shots], float)
        self.apart = np.array(self.of['apart'])
        self.x = np.array([self._x(np.log(s['total_s']) if kind == 'shot time' else s['grind'] - log.usual[s['bean'], s['grind_era']], s)
                           for s in shots])
        self.ids = sorted(log.curves)
        bars = np.array([log.curves[p] for p in self.ids])
        self.curves_alike = np.exp(-0.5 * ((bars[:, None] - bars[None]) ** 2).mean(2) / CURVE_APART ** 2)
        self.at = np.array([self.ids.index(s['profile_id']) for s in shots])
        beans = sorted({s['bean'] for s in shots})
        bean = np.array([beans.index(s['bean']) for s in shots])

        # The random surface: one part for every bean, one for each bean.
        self.turns, self.starts = rng.normal(size=(WAVES, 4)), rng.uniform(0, 2 * np.pi, WAVES)
        size = np.sqrt(2 * self.of['settings'] / WAVES)
        self.every = rng.normal(size=WAVES) * size * math.sqrt(ACROSS_BEANS)
        own = rng.normal(size=(len(beans) + BAGS, WAVES)) * size * math.sqrt(1 - ACROSS_BEANS)
        liking = rng.normal(size=len(beans) + BAGS) * math.sqrt(self.of['bean'])
        self.own, self.liking = own[len(beans):], liking[len(beans):]
        self.profile = np.linalg.cholesky(self.of['profile'] * self.curves_alike + 1e-8 * np.eye(len(self.ids))) @ rng.normal(size=len(self.ids))
        days = np.r_[[_day(s['pulled_at']) for s in shots], _day(shots[-1]['pulled_at']) + 1 + np.arange(BAGS * SHOTS)]
        near = self.of['lately'] * np.exp(-np.abs(days[:, None] - days[None]) / LATELY_DAYS)
        lately = np.linalg.cholesky(near + 1e-8 * np.eye(len(days))) @ rng.normal(size=len(days))
        self.mean = 5.5 + 2 * rng.normal()

        # Bend it: what the surface says of the log's shots, against their scores.
        n = len(shots)
        waves = self._waves(self.x)
        drawn = self.mean + waves @ self.every + (waves * own[bean]).sum(1) + self.profile[self.at] + liking[bean] + lately[:n]
        same = bean[:, None] == bean[None]
        alike = (4 + self.of['bean'] * same + self.of['profile'] * self.curves_alike[self.at][:, self.at] + near[:n, :n]
                 + self.of['settings'] * self._close(self.x) * (ACROSS_BEANS + (1 - ACROSS_BEANS) * same))
        cups = rng.normal(size=n) * math.sqrt(self.of['cup'])
        self.bend = np.linalg.solve(alike + self.of['cup'] * np.eye(n), taste - drawn - cups)
        self.mean += 4 * self.bend.sum()
        self.lately = lately[n:] + near[n:, :n] @ self.bend
        self.grinds = rng.normal(8.6 - log.renumbered, 1.3, BAGS)   # the new beans' usual, about as they were in December 2026

    def _x(self, first, s):
        return np.array([first, s['out_g'] / s['dose_g'], s['temp_f'], s['dose_g']]) / self.apart

    def _waves(self, x):
        return np.cos(x @ self.turns.T + self.starts)

    def _close(self, x):
        return np.exp(-0.5 * ((x[:, None] - self.x[None]) ** 2).sum(2))

    def log_seconds(self, s, bag):
        """How long this setting takes on a new bag, on average."""
        wait = self.log.waits.get(s['profile_id'], 10)
        return math.log(wait + 24) - 0.16 * (s['grind'] - self.grinds[bag]) + 0.09 * (s['dose_g'] - 18) + 0.35 * math.log(s['out_g'] / 36)

    def taste(self, s, bag, log_seconds):
        """How good this is at each of these times, without what no setting
        changes: whether he likes the bean, and how coffee tastes lately."""
        first = log_seconds if self.kind == 'shot time' else np.full(len(log_seconds), s['grind'] - self.grinds[bag])
        x = np.array([self._x(f, s) for f in first])
        p = self.ids.index(s['profile_id'])
        return (self.mean + self._waves(x) @ (self.every + self.own[bag]) + self.profile[p]
                + (self.of['profile'] * self.curves_alike[p][self.at] + self.of['settings'] * ACROSS_BEANS * self._close(x)) @ self.bend)


def same_recipe(shots, bag, log, _now):
    """What to beat: the recipe that did best in the log, on every bag, with
    the grind moved a step after a fast or slow shot and nothing else."""
    last = shots[-1] if shots[-1]['bag_id'] == bag['id'] else None
    s = {'grind': 8.5 - log.renumbered, 'dose_g': 19.0, 'out_g': 35.0, 'temp_f': 199.9, 'profile_id': log.on[-1]}
    if last:
        flow = esp._flow(last)
        s['grind'] = last['grind'] + (flow > esp.FLOW_SLOW) - (flow < esp.FLOW_FAST)
    return s


class Suggested:
    """What the page suggests: its 'next' or its 'safe'. (A class, since the
    workers can't be sent a function made inside another.)"""

    def __init__(self, which):
        self.which = which

    def __call__(self, shots, bag, log, now):
        pick = esp.suggest(shots, bag, log.on, log.curves, now, JAMES, log.era, log.moved)[self.which]
        return {k: pick[k] for k in esp.SETTINGS}


def _use(log, policies):
    """In each worker: what every world needs."""
    global LOG, POLICIES
    LOG, POLICIES = log, policies


def _pull(job):
    """What each shot was really worth in one world, one policy pulling."""
    name, seed, kind = job
    world, rng = World(seed, LOG, kind), np.random.default_rng(seed + 1000)
    shots, real = list(LOG.shots), []
    now = shots[-1]['pulled_at']
    points, weights = np.polynomial.hermite_e.hermegauss(7)
    for i in range(BAGS * SHOTS):
        b = i // SHOTS
        bag = {'id': -1 - b, 'bean': f'new bean {b}'}
        now += timedelta(days=1)
        s = POLICIES[name](shots, bag, LOG, now)
        middle = world.log_seconds(s, b)
        took = middle + rng.normal() * TIME_SCATTER
        # Worth what was poured, not what was asked for: it always runs over.
        s = {**s, 'out_g': max(s['out_g'] + rng.normal(OVER, OVER_SCATTER), 8)}
        real.append(weights @ world.taste(s, b, middle + points * TIME_SCATTER) / weights.sum())
        cup = world.taste(s, b, np.array([took]))[0] + world.liking[b] + world.lately[i] + rng.normal() * math.sqrt(world.of['cup'])
        total = float(np.clip(math.exp(took), 10, 110))
        shots.append({**s, 'bag_id': bag['id'], 'bean': bag['bean'], 'grind_era': LOG.era, 'pulled_at': now, 'total_s': total,
                      'flow_s': max(total - LOG.waits.get(s['profile_id'], 10), 2), 'taste': float(np.clip(round(cup), 1, 10)),
                      'sour': None, 'bitter': None, 'bad': 0, 'taster': JAMES})
    return name, real


def simulate(log, policies, against, worlds=WORLDS, kinds=tuple(KINDS)):
    """Each of `policies`, {name: a function like same_recipe}, in the same
    worlds, compared with the one named `against`."""
    with multiprocessing.Pool(WORKERS, _use, (log, policies)) as pool:
        for kind in kinds:
            pulled = pool.map(_pull, [(name, seed, kind) for seed in range(worlds) for name in policies], chunksize=2)
            real = {name: np.array([r for n, r in pulled if n == name]) for name in policies}
            print(f'Simulated, {worlds} worlds where taste depends on the {kind}: what a shot was worth')
            print(f"  {'':36s} shots 1-16  17-64    all    against {against}")
            for name, r in real.items():
                gain = r.mean(1) - real[against].mean(1)
                print(f'  {name:36s} {r[:, :16].mean():10.2f} {r[:, 16:].mean():6.2f} {r.mean():6.2f}    '
                      f'{gain.mean():+.2f} +/- {gain.std() / math.sqrt(worlds):.2f}')


def main():
    from extensions import db_cursor
    with db_cursor() as (_conn, cursor):
        _bags, profiles, shots = _read(cursor)
        rezeros = _rows(cursor, REZEROS_SQL)
    log, only = Log(profiles, shots, rezeros), sys.argv[1:]
    if not only or 'time' in only:
        shot_times(log)
    if not only or 'forward' in only:
        forward(log, {'the page': forecast})
    if not only or 'simulate' in only:
        simulate(log, {'one recipe, fixing only the grind': same_recipe, 'Try next': Suggested('next'), 'Safe pick': Suggested('safe')},
                 against='one recipe, fixing only the grind')


if __name__ == '__main__':
    main()
