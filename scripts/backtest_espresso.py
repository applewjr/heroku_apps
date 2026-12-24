"""Backtest the espresso suggestions (functions/espresso.py).

    python scripts/backtest_espresso.py

Reads James's shots from MySQL (SELECT only) and reports two things:

- Forward: each shot's taste, predicted from the shots before it. Expect this
  to look poor. The same settings on the same bag move the taste by about 1.1
  points, so no model can explain more than 30 to 45% of it.
- Simulated: shots pulled in made-up worlds, each with its own best settings,
  beans and that same noise. Each starts with a log like James's, pulled two
  years ago by habit (grind moved half a step now and then, nothing else),
  then goes on by habit or by the suggestions at several EXPLOREs. This is
  what the suggestions are for, and it's only as good as the made-up worlds:
  the order matters more than the sizes.
"""

import os
import sys
from datetime import datetime, timedelta

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))

from functions import espresso as esp  # noqa: E402
from routes.espresso import JAMES, _read  # noqa: E402

FIRST = 60             # shots to learn from before the first prediction
WORLDS = 60
OLD_BAGS, BAGS, SHOTS = 18, 8, 8   # bags logged before the suggestions, bags since, and shots in each
NOISE = 1.15           # how far taste moves on the same settings
PROFILES = (1, 2, 3, 4)
CURVES = {i: esp.curve(known.steps) for i, known in zip(PROFILES, esp.KNOWN_CURVES)}
EXPLORES = (0.0, 0.3, 0.7, 1.0)


def forward(shots, curves):
    # As the page does: how the beans ran (the usual grind) is every shot but
    # the bad ones, tasted or not; taste is learned from the tasted ones.
    ran = [s for s in shots if not s['bad']]
    place = {id(s): i for i, s in enumerate(ran)}
    good = esp.scored(shots)
    if len(good) <= FIRST:
        print(f'Forward: not enough shots to test on ({len(good)}, and it learns from {FIRST} first)')
        return
    predicted, guessed, real = [], [], []
    for i in range(FIRST, len(good)):
        past, shot = good[:i], good[i]
        before = ran[:place[id(shot)]]   # nothing from after the shot
        usual = esp.usual_grind(before, shot['bean'], shot['grind_era'])
        setting = {**shot, 'ratio': shot['out_g'] / shot['dose_g']}
        predicted.append(esp.Model(past, shot['pulled_at'], esp._usuals(before), curves).predict([setting], shot['bean'], usual)[0][0])
        guessed.append(np.mean([s['taste'] for s in past]))
        real.append(shot['taste'])
    predicted, guessed, real = map(np.array, (predicted, guessed, real))
    print(f'Forward, {len(real)} shots')
    print(f'  average miss: model {np.abs(predicted - real).mean():.2f}, '
          f'always guessing the average {np.abs(guessed - real).mean():.2f}')
    spread = ((guessed - real) ** 2).sum()
    print('  R2 against that guess: '
          + (f'{1 - ((predicted - real) ** 2).sum() / spread:.2f}' if spread else 'none, that guess was never wrong'))


class World:
    """Somewhere coffee has a best setting, unknown to the page."""

    def __init__(self, rng):
        self.rng = rng
        self.best = {'grind': rng.uniform(-1, 1), 'ratio': rng.uniform(1.8, 2.6),
                     'temp_f': rng.uniform(197, 204), 'dose_g': rng.uniform(17.7, 18.8)}
        self.width = {'grind': 1.4, 'ratio': 0.45, 'temp_f': 6.0, 'dose_g': 1.2}
        self.profiles = dict(zip(PROFILES, rng.normal(0, 0.6, len(PROFILES))))
        self.beans = [(rng.normal(0, 0.5), rng.normal(12, 0.8)) for _ in range(OLD_BAGS + BAGS)]   # (liking, its grind)

    def taste(self, s, bean):
        """How good this setting really is: (what's measured, without the
        bean James can't change)."""
        x = {'grind': s['grind'] - self.beans[bean][1], 'ratio': s['out_g'] / s['dose_g'],
             'temp_f': s['temp_f'], 'dose_g': s['dose_g']}
        off = sum(min(((x[k] - self.best[k]) / self.width[k]) ** 2, 2.2) for k in x)
        return 6 + self.profiles[s['profile_id']] - off

    def flow(self, s, bean):
        """Seconds: finer runs longer, and every shot a bit differently."""
        return float(np.clip(round(23 - 2.3 * (s['grind'] - self.beans[bean][1]) + self.rng.normal(0, 3.4)), 8, 60))

    def sip(self, s, bean):
        taste = self.taste(s, bean) + self.beans[bean][0] + self.rng.normal(0, NOISE)
        return float(np.clip(round(taste * 2) / 2, 1, 10))


def habit(shots, bag, _now, rng):
    """What the log shows before there were suggestions: 2 shots in 3 the
    same as the last, else half a grind step."""
    last = shots[-1] if shots and shots[-1]['bag_id'] == bag['id'] else None
    s = {'grind': 12.0, 'dose_g': 18.0, 'out_g': 34.0, 'temp_f': 200.0, 'profile_id': 1}
    if last:
        s = {k: last[k] for k in s}
        if rng.random() > 0.68:
            s['grind'] += rng.choice([-0.5, 0.5])
    return s


def suggested(shots, bag, now, _rng):
    pick = esp.suggest(shots, bag, PROFILES, CURVES, now, JAMES)['next']
    return {k: pick[k] for k in esp.SETTINGS}


def simulate(policy):
    """Real taste by shot number, averaged over the worlds."""
    runs = []
    for seed in range(WORLDS):
        rng = np.random.default_rng(seed)
        world, shots, real, now = World(rng), [], [], datetime(2024, 1, 1)
        for b in range(OLD_BAGS + BAGS):
            if b == OLD_BAGS:
                now += timedelta(days=700)
            bag = {'id': b, 'bean': f'bean {b}'}
            for _ in range(SHOTS):
                now += timedelta(days=1)
                s = (habit if b < OLD_BAGS else policy)(shots, bag, now, rng)
                if b >= OLD_BAGS:
                    real.append(world.taste(s, b))
                shots.append({**s, 'bag_id': b, 'bean': bag['bean'], 'grind_era': 1,
                              'pulled_at': now, 'flow_s': world.flow(s, b), 'taste': world.sip(s, b), 'sour': None, 'bitter': None,
                              'bad': 0, 'taster': JAMES})
        runs.append(real)
    by_shot = np.mean(runs, axis=0)
    return [by_shot[i:j].mean() for i, j in ((0, 16), (16, 32), (32, 48), (48, 64))]


def main():
    from extensions import db_cursor
    with db_cursor() as (_conn, cursor):
        _bags, profiles, shots = _read(cursor)
    forward([s for s in shots if s['taster'] == JAMES], esp.curves_of(profiles))
    print(f'\nSimulated, {WORLDS} worlds: real taste over shots   1-16  17-32  33-48  49-64')
    rows = [('old habits', habit, esp.EXPLORE)] + [(f'suggestions, EXPLORE {e}', suggested, e) for e in EXPLORES]
    for name, policy, esp.EXPLORE in rows:
        print(f'  {name:44s}' + '  '.join(f'{v:5.2f}' for v in simulate(policy)))


if __name__ == '__main__':
    main()
