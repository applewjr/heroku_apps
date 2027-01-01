"""The espresso pages: what the model may suggest (functions/espresso.py), and
that shots, bags and profiles are saved right (routes/espresso.py).

The pages run on the tables mysql_tables/espresso_log.sql makes, in SQLite, in
memory: a column the code uses and the SQL lacks fails here. Nothing reaches a
real database.
"""

import html
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import urlencode

import mysql.connector
import numpy as np
import pytest
from markupsafe import escape

import routes.espresso as route
from functions import espresso as esp

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NOW = datetime(2026, 12, 10, 8, 0)


##### the model #####

BAG = {'id': 1, 'bean': 'roaster beans'}


def _shot(**changes):
    shot = {'pulled_at': NOW - timedelta(days=1), 'bag_id': 1, 'profile_id': 1, 'grind': 13.0, 'grind_era': 1,
            'dose_g': 18.0, 'out_g': 38.0, 'temp_f': 200.0, 'total_s': 33, 'flow_s': 23, 'taste': 6.0,
            'sour': None, 'bitter': None, 'bad': 0, 'pick': None, 'bean': 'roaster beans', 'taster': 'James', **changes}
    return shot


def _profile(profile_id, letter, *steps, active=1):
    profile = {'id': profile_id, 'version': f'{letter}{profile_id}', 'letter': letter, 'active': active}
    for i in esp.STEPS:
        profile[f't{i}'], profile[f'p{i}'] = steps[i - 1] if i <= len(steps) else (0, 0)
    return profile


PROFILES = [_profile(1, 'A', (30, 9)), _profile(2, 'B', (9, 2), (30, 6)), _profile(3, 'C', (15, 1), (30, 9)),
            _profile(4, 'D', (5, 3), (30, 3), active=0)]
CURVES = esp.curves_of(PROFILES)


def _suggest(shots, bag=BAG, profiles=(1, 2, 3), taster='James', **kwargs):
    return esp.suggest(shots, bag, list(profiles), CURVES, NOW, taster, **kwargs)


def _picks(*args, **kwargs):
    out = _suggest(*args, **kwargs)
    return out['next'], out['safe']


def _ran(usual=13.0, days=1, **changes):
    """A shot that took as long as its grind and dose say it should, on beans
    whose usual grind is `usual`: 15% longer a step finer, 9% a gram more."""
    s = _shot(pulled_at=NOW - timedelta(days=days), **changes)
    total = changes.get('total_s') or 33 * np.exp(-0.15 * (s['grind'] - usual) + 0.09 * (s['dose_g'] - 18))
    return {**s, 'total_s': round(total), 'flow_s': max(round(total - 10), 2)}


def test_no_suggestion_ever_leaves_the_limits():
    # Histories far outside them, at random: one bad or odd shot must never
    # turn into "set the water to 90".
    rng = np.random.default_rng(7)
    for _ in range(150):
        shots = [_shot(pulled_at=NOW - timedelta(days=int(400 - 10 * i)), bag_id=int(rng.integers(1, 4)),
                       profile_id=int(rng.integers(1, 5)), grind=float(rng.uniform(0, 50)),
                       grind_era=1 + (i > 15), dose_g=float(rng.uniform(5, 30)), out_g=float(rng.uniform(5, 120)),
                       temp_f=float(rng.uniform(185, 212)), flow_s=[None, int(rng.integers(1, 90))][i % 2],
                       taste=float(rng.integers(1, 11)), sour=[None, 0, 1, 2][int(rng.integers(0, 4))],
                       bitter=[None, 0, 1, 2][int(rng.integers(0, 4))],
                       bad=int(rng.random() < 0.2), bean=f'bean {rng.integers(1, 4)}')
                 for i in range(int(rng.integers(1, 30)))]
        for pick in _picks(shots):
            assert 4 <= pick['grind'] <= 24
            assert 195 <= pick['temp_f'] <= 205
            assert 17.5 <= pick['dose_g'] <= 19
            assert 1.6 * pick['dose_g'] - 1e-6 <= pick['out_g'] <= 2.8 * pick['dose_g'] + 1e-6
            assert pick['profile_id'] in (1, 2, 3)   # 4 is off


def test_a_suggestion_is_never_far_from_the_last_shot():
    # Even with the best shots on record far away from it.
    shots = ([_shot(grind=12, out_g=50, temp_f=205, taste=9.0)] * 8
             + [_shot(grind=13.5, out_g=30, temp_f=195, taste=6.0, sour=0, bitter=0)])
    for pick in _picks(shots):
        assert abs(pick['grind'] - 13.5) <= 1
        assert abs(pick['temp_f'] - 195) <= 4
        assert abs(pick['out_g'] - 30) <= 0.4 * 18 + 0.6


@pytest.mark.parametrize('total, finer', [(20, True), (24, True), (55, False), (70, False)])
def test_a_shot_that_ran_fast_or_slow_moves_the_grind_the_right_way(total, finer):
    # Whoever pulled it: the grinder and the beans are everyone's.
    for whose in ({}, {'taster': 'Sam', 'taste': None}):
        shots = [_ran(days=30 - i, bag_id=2 + i % 3, bean=f'bean {i % 3}', grind=12.5 + i % 3 / 2) for i in range(20)]
        shots += [_ran(days=2), _ran(days=1, total_s=total, taste=4.0) | whose]
        for pick in _picks(shots):
            assert (pick['grind'] < 13) is finer and abs(pick['grind'] - 13) <= 2
    # Not when it tasted good anyway, unless that was to someone else.
    fix = esp._grind_fix(_ran(total_s=total, taste=8.0), mine=False)
    assert fix[0] == (-1 if finer else 1) and esp._grind_fix(_ran(total_s=total, taste=8.0)) is None


def test_flows_tapped_on_the_page_compare_with_the_scales():
    # The scale ran on to the last drip, so the same shot's flow was longer.
    tapped = {'pulled_at': datetime(2026, 12, 11)}
    assert esp._usual([_shot(flow_s=23, **tapped)]) == esp._usual([_shot(flow_s=23 + esp.SCALE_RAN_ON)])
    assert esp._grind_fix(_shot(flow_s=15)) and not esp._grind_fix(_shot(flow_s=15, **tapped))
    move, ran, _way = esp._grind_fix(_shot(flow_s=40, **tapped))
    assert move > 0 and '40 s' in ran   # what was timed, not what it's taken as


def test_a_grind_at_the_end_of_the_dial_still_gets_a_suggestion():
    for grind, total in ((4, 20), (24, 70)):
        out = _suggest([_ran(days=9 - i, grind=grind, usual=grind) for i in range(5)] + [_ran(grind=grind, total_s=total)])
        assert 'at its limit' in out['why'] and 4 <= out['next']['grind'] <= 24


@pytest.mark.parametrize('temp_f, reset', [(188, True), (193, False), (200, False)])
def test_a_shot_far_outside_the_limits_says_to_reset(temp_f, reset):
    out = _suggest([_shot()] * 5 + [_shot(temp_f=temp_f)], profiles=[1])
    assert bool(out['why'] and 'water temp' in out['why'] and 'reset' in out['why']) is reset
    if not reset:
        for pick in (out['next'], out['safe']):
            assert abs(pick['temp_f'] - temp_f) <= 4.5


def test_a_grind_outside_the_usual_range_is_stepped_from_where_it_was():
    for pick in _picks([_ran(days=20 - i, grind=11, usual=11) for i in range(12)] + [_ran(grind=15, usual=11)]):
        assert 13 <= pick['grind'] < 15


def test_a_retired_profile_changes_only_the_profile():
    # The best shots on record are far off, on a profile that's still there.
    shots = [_shot(grind=12, out_g=50, temp_f=205, taste=9.0)] * 8 + [_shot(profile_id=4, grind=13.5, out_g=30, temp_f=195)]
    for pick in _picks(shots):
        assert pick['profile_id'] in (1, 2, 3)
        assert abs(pick['grind'] - 13.5) <= 1 and abs(pick['temp_f'] - 195) <= 4
    after, _ = _picks([_shot()] * 5 + [_shot(profile_id=4, flow_s=12)])
    assert after['grind'] == 11 and after['profile_id'] in (1, 2, 3)


def test_the_taste_to_expect_is_of_the_numbers_shown():
    shots = [_ran(days=9 - i, dose_g=18.2, out_g=36.4 + i, taste=5.0 + i) for i in range(4)]
    times = esp.Times(shots, CURVES)
    model = esp.Taste(shots, times, CURVES, NOW)
    for pick in _picks(shots):
        at, unsure = times.predict([pick], BAG, 1, NOW)
        assert pick['ratio'] == pick['out_g'] / pick['dose_g'] and pick['seconds'] == pytest.approx(np.exp(at[0]))
        assert pick['expect'] == pytest.approx(model.predict([pick], BAG['bean'], at, unsure)[0][0])


@pytest.mark.parametrize('sour, bitter, out_g', [(1, 0, 39), (0, 1, 38)])
def test_rounding_the_grams_out_never_makes_a_shot_worse(sour, bitter, out_g):
    # 38.4 g rounds to 38: shorter, so sourer.
    last = _shot(out_g=38.4, sour=sour, bitter=bitter)
    for pick in _picks([_shot(out_g=38.4)] * 5 + [last], profiles=[1]):
        assert (pick['out_g'] / pick['dose_g'] - 38.4 / 18) * (sour - bitter) >= 0
    assert _suggest([last], profiles=[1])['safe']['out_g'] == out_g


def test_the_model_learns_from_the_newest_shots_only(monkeypatch):
    # Its memory grows with the square of them: 104 MB at 1,230.
    learned, real = [], esp.Taste
    monkeypatch.setattr(esp, 'Taste', lambda shots, *args: learned.append(shots) or real(shots, *args))
    shots = [_ran(days=600 - i, id=i) for i in range(esp.MODEL_SHOTS + 50)]
    _picks(shots)
    assert learned == [shots[50:]]


@pytest.mark.parametrize('sour, bitter', [(2, 0), (1, None), (0, 1), (None, 2), (2, 1), (1, 2)])
def test_a_sour_or_bitter_shot_is_never_made_worse(sour, bitter):
    # Coarser, cooler and shorter pull toward sour, so the history says those
    # taste best after a sour shot, and the opposite after a bitter one. A
    # shot that was more one than the other counts as that one.
    way = 1 if (sour or 0) > (bitter or 0) else -1
    lure = [_shot(grind=13 + way, temp_f=200 - 4 * way, out_g=38 - 6 * way, taste=10.0)] * 10
    for pick in _picks(lure + [_shot(sour=sour, bitter=bitter, taste=4.0)]):
        assert way * (13 - pick['grind']) >= 0
        assert way * (pick['temp_f'] - 200) >= 0
        assert way * (pick['out_g'] - 38) >= 0


def test_a_shot_both_sour_and_bitter_points_to_the_puck_not_one_knob():
    before = [_ran(days=9 - i) for i in range(5)]
    assert esp.UNEVEN in _suggest(before + [_ran(sour=1, bitter=1, taste=4.0)])['why']
    # Said too when it ran fast, after that.
    why = _suggest(before + [_ran(sour=2, bitter=1, total_s=20, taste=3.0)])['why']
    assert why.startswith('Your last shot from this bag ran fast') and why.endswith(esp.UNEVEN)
    # Not after a shot that went wrong anyway, nor one that was only sour.
    for changes in ({'sour': 1, 'bitter': 1, 'bad': 1}, {'sour': 2, 'bitter': 0}):
        assert esp.UNEVEN not in (_suggest(before + [_ran(**changes)])['why'] or '')


def test_a_new_bag_of_a_known_bean_starts_from_its_best_shots():
    shots = [_ran(days=30 - i, grind=12 if i % 2 else 14, taste=9.0 if i % 2 else 4.0) for i in range(12)]
    _, safe = _picks(shots, {**BAG, 'id': 2})
    assert safe['grind'] <= 12.5


def test_a_new_bean_starts_from_the_grind_of_late():
    shots = ([_ran(days=400 - i, usual=18, grind=18, bean='long gone', taste=9.0) for i in range(20)]
             + [_ran(days=12 - i, usual=11, grind=11, bag_id=2, bean='another') for i in range(10)])
    for pick in _picks(shots, {'id': 3, 'bean': 'never pulled'}):
        assert abs(pick['grind'] - 11) <= 2.5


def test_the_first_shot_ever_gets_a_suggestion():
    after, safe = _picks([])
    assert after == safe and after['grind'] == esp.START['grind'] and after['expect'] is None
    assert _suggest([], profiles=[]) is None   # no profiles to pull it on


@pytest.mark.parametrize('grind, flow, usual', [(6.5, 45, 8.5), (12, 10, 10)])
def test_one_wild_shot_moves_the_usual_grind_two_steps_at_most(grind, flow, usual):
    wild = _shot(grind=grind, flow_s=flow)
    assert esp._usual([wild]) == usual
    # So Sam, who hasn't pulled from this bag, starts near the fix and not
    # far past it (6.5 choking once gave a 12).
    sams = [_shot(bag_id=2, bean='another', grind=9, taster='Sam')] * 5
    for pick in _picks(sams + [wild], taster='Sam'):
        assert abs(pick['grind'] - usual) <= esp.GRIND_FROM_USUAL


def test_following_the_suggestions_doesnt_walk_the_grind_away():
    # It did once: the bean's usual grind was a plain average, so it followed
    # each suggestion, and every shot came out a little finer than the last.
    shots = [_shot(pulled_at=NOW - timedelta(days=100))]
    for i in range(40):
        pick = _suggest(shots, profiles=[1])['next']
        shots.append(_shot(pulled_at=NOW - timedelta(days=99 - i), taste=6.0,
                           flow_s=round(23 + 2.3 * (13 - pick['grind'])), **{k: pick[k] for k in esp.SETTINGS}))
    assert abs(esp._usual(shots) - 13) < 1 and abs(pick['grind'] - 13) <= 2


def test_grind_numbers_from_before_a_re_zero_are_not_used():
    old = [_shot(grind=20, grind_era=1, taste=10.0)] * 10
    for pick in _picks(old + [_shot(grind=12, grind_era=2)] * 2):
        assert abs(pick['grind'] - 12) <= 1


def test_a_re_zero_said_between_shots_starts_the_next_one_over():
    shots = [_shot(pulled_at=NOW - timedelta(days=2)), _shot(pulled_at=NOW - timedelta(days=1), grind_era=2)]
    hour = timedelta(hours=1)
    assert esp.grind_era(shots, []) == 2
    # Since the last shot, once or twice, is one more. Before it, or after
    # the shot being saved, is none.
    assert esp.grind_era(shots, [NOW - hour]) == 3
    assert esp.grind_era(shots, [NOW - 2 * hour, NOW - hour]) == 3
    assert esp.grind_era(shots, [NOW - timedelta(days=3)]) == 2
    assert esp.grind_era(shots, [NOW - hour], at=NOW - 2 * hour) == 2
    # One logged late is in the era of its own time, not of the newest shot.
    late = [*shots, _shot(pulled_at=NOW, grind_era=3)]
    assert esp.grind_era(late, [NOW - hour], at=NOW - 2 * hour) == 2
    assert esp.grind_era(late, [NOW - 2 * hour], at=NOW - hour) == 3
    assert esp.grind_era(late, [], at=NOW - timedelta(days=9)) == 1
    # The suggestion made right after it says so.
    assert 're-zeroed' in _suggest([_shot(grind=20)] * 10, era=2)['why']


def test_days_in_the_freezer_dont_count_toward_days_off_roast():
    bag = {'roast_date': date(2026, 11, 1), 'frozen': date(2026, 11, 3), 'thawed': date(2026, 11, 23)}
    day = date(2026, 11, 30)
    assert esp.days_off_roast(bag, day) == 29 - 20
    # Still in there: its clock stopped the day it went in.
    assert esp.days_off_roast({**bag, 'thawed': None}, day) == 2
    assert esp.days_off_roast({**bag, 'frozen': None, 'thawed': None}, day) == 29
    assert esp.days_off_roast({**bag, 'roast_date': None}, day) is None


def test_a_bad_shot_teaches_it_nothing():
    good = [_shot(taste=5.0), _shot(grind=14, taste=6.0), _shot(temp_f=202, taste=7.0)]
    elsewhere = _shot(bag_id=9, grind=16, temp_f=195, taste=10.0, bad=1)
    assert _picks([elsewhere] + good) == _picks(good)


def test_each_taster_gets_suggestions_from_their_own_taste():
    james = [_ran(days=60 - i, temp_f=198 + 4 * (i % 2), taste=9.0 - 6 * (i % 2)) for i in range(16)]
    sam = [_ran(days=60 - i, temp_f=202 - 4 * (i % 2), taste=9.0 - 6 * (i % 2), taster='Sam') for i in range(16)]
    assert _picks(james + sam)[1]['temp_f'] < 200 < _picks(james + sam, taster='Sam')[1]['temp_f']
    # A first shot is suggested without anyone else's taste, on the grind
    # everyone's shots say.
    after, safe = _picks(james, taster='Sam')
    assert after == safe and after['expect'] is None and abs(after['grind'] - 13) <= 1


@pytest.mark.parametrize('total, sour, bitter', [(20, 0, 2), (20, 0, 1), (55, 2, 0), (70, 1, 0)])
def test_a_fast_shot_goes_finer_though_it_was_bitter_and_the_rest_is_made_no_worse(total, sour, bitter):
    # Finer pulls toward bitter, but nothing else can fix how it ran.
    way = 1 if bitter else -1       # which way is finer, cooler and shorter
    out = _suggest([_ran(days=20 - i) for i in range(8)] + [_ran(total_s=total, sour=sour, bitter=bitter, taste=4.0)])
    assert 'limit' not in out['why']
    for pick in (out['next'], out['safe']):
        assert (13 - pick['grind']) * way > 0
        assert (200 - pick['temp_f']) * way >= 0 and (38 / 18 - pick['ratio']) * way > -1e-9


def test_someone_elses_fast_shot_counts_however_far_it_was_from_yours():
    james = [_ran(days=20 - i) for i in range(8)]
    sams = _ran(grind=8, total_s=20, taster='Sam')
    for shots in (james + [sams], [sams], [{**s, 'taste': None} for s in james] + [sams]):
        out = _suggest(shots)
        assert out['why'].startswith("Sam's last shot from this bag ran fast (10 s), so this one is ground finer.")
        assert all(4 <= pick['grind'] < 8 for pick in (out['next'], out['safe']))


def test_only_the_newest_good_shot_from_the_bag_moves_the_grind():
    james = [_ran(days=20 - i) for i in range(6)]
    sams = _ran(total_s=20, taste=9.0, taster='Sam')
    said = "Sam's last shot from this bag ran fast (10 s), so this one is ground finer."
    assert _suggest(james + [sams])['why'] == said
    # On a bag James hasn't pulled from yet, too.
    assert _suggest([{**s, 'bag_id': 2} for s in james] + [sams])['why'] == said
    # Not once someone has pulled from it since, nor from a shot that gushed,
    # nor one from another bag.
    for after in ([sams, _ran(days=0)], [{**sams, 'bad': 1}], [{**sams, 'bag_id': 2}]):
        assert _suggest(james + after)['why'] is None


def test_a_shot_nobody_tasted_says_how_the_beans_ran_but_not_how_they_taste(monkeypatch):
    learned, real = [], esp.Taste
    monkeypatch.setattr(esp, 'Taste', lambda shots, *args: learned.append(shots) or real(shots, *args))
    tasted = [_ran(days=9 - i, taste=5.0 + i % 3) for i in range(6)]
    out = _suggest(tasted + [_ran(total_s=20, taste=None)])
    assert learned == [tasted]
    # One that ran fast still moves the grind; one that tasted good is let off.
    assert out['why'] == 'Your last shot from this bag ran fast (10 s), so this one is ground finer.'
    assert out['next']['grind'] < 13 and _suggest(tasted + [_ran(total_s=20, taste=9.0)])['why'] is None
    # Someone who has only ever had untasted shots starts from the standard.
    out = _suggest([_shot(taster='Sam', taste=None)], taster='Sam')
    assert out['next']['expect'] is None and out['why'] == 'Nothing tasted yet, so this is a standard starting point.'


def test_a_shot_nobody_tasted_is_in_no_taste_average():
    tasted = [_shot(taste=5.0, pick=''), _shot(grind=14, taste=6.0, pick='next'), _shot(temp_f=202, taste=7.0)]
    shots = tasted + [_shot(taste=None, pick=''), _shot(bag_id=2, taste=None)]
    assert esp.summary(shots) == esp.summary(tasted)
    assert esp.averages(shots, lambda s: s['bag_id']) == esp.averages(tasted, lambda s: s['bag_id'])
    assert esp.against(shots, 'temp_f') == esp.against(tasted, 'temp_f')


def test_versions_of_a_profile_teach_each_other():
    # Matched by curve, one never pulled starts from the one it's most like.
    profiles = [_profile(1, 'E', (15, 1), (4, 3), (30, 9)), _profile(2, 'E', (12.5, 1), (4, 3), (30, 9)),
                _profile(3, 'B', (3, 2), (6, 6), (30, 9)), _profile(4, 'B', (4, 2), (6, 6), (30, 9))]
    shots = [_shot(profile_id=1, taste=9.0)] * 5 + [_shot(profile_id=3, taste=3.0)] * 5
    curves = esp.curves_of(profiles)
    settings = [{**esp._of_shot(shots[0]), 'profile_id': i} for i in (1, 2, 3, 4)]
    # All taking as long, so only the curve differs.
    expected, _doubt, near = esp.Taste(shots, esp.Times(shots, curves), curves, NOW).predict(
        settings, BAG['bean'], np.full(4, np.log(33)), np.zeros(4))
    assert expected[0] > expected[1] > 6 > expected[3] > expected[2]
    assert 0 < near[1] < near[0]


@pytest.mark.parametrize('steps, at', [
    (((5, 3), (25, 9), (5, 0), (5, 0), (5, 0)), 30), (((40, 9), (5, 0)), 40),
    (((30, 9),), None), (((5, 3), (5, 0), (30, 6)), None), (((30, 9), (0, 0)), None)])
def test_a_profile_that_ends_at_0_bar_says_when_the_pump_drops_off(steps, at):
    # An unused step has no seconds, and a pause in the middle comes back up.
    assert esp.drops_off(_profile(1, 'D', *steps)) == at


def _to_try(shots, profiles=PROFILES):
    return esp.profile_to_try(shots, profiles, NOW, 'James')


def test_a_profile_to_try_waits_for_the_newest_one_to_get_a_fair_try():
    # Not a daily thing (James, 2026-12-24).
    tried = [_shot(profile_id=3)] * esp.FAIR_TRY
    assert _to_try(tried)['curves']
    # Shots that teach nothing, or are someone else's or another profile's,
    # don't count.
    others = [_shot(profile_id=3, bad=1), _shot(profile_id=3, taste=None), _shot(profile_id=3, taster='Sam'), _shot()]
    waiting = _to_try(tried[1:] + others * 10)
    assert waiting == {'waiting': PROFILES[2], 'tried': esp.FAIR_TRY - 1}
    # One turned off isn't waited for, so a dud can't end the offers.
    dud = _profile(5, 'D', (30, 5), active=0)
    assert _to_try(tried, PROFILES + [dud])['curves']
    assert _to_try(tried, PROFILES + [{**dud, 'active': 1}])['tried'] == 0
    assert _to_try([]) is None and _to_try(tried, []) is None


def test_a_profile_to_try_is_never_one_already_saved():
    tried = [_shot(profile_id=3)] * esp.FAIR_TRY
    profiles, seen = PROFILES, []
    while found := _to_try(tried, profiles):
        first = found['curves'][0]
        assert first in esp.KNOWN_CURVES and first not in seen
        seen.append(first)
        # On or off, it's been saved. (An older id, so there's no waiting.)
        profiles = [_profile(-len(seen), 'E', *first.steps, active=0)] + profiles
    assert len(seen) == len(esp.KNOWN_CURVES)


def test_a_profile_to_try_goes_where_it_costs_least():
    tried = [_shot(profile_id=3, taste=8.0)] * esp.FAIR_TRY + [_shot(profile_id=2, taste=2.0)] * 5
    found = _to_try(tried)
    assert found['letter'] == 'D' and found['replaces'] is None   # nothing's on there
    full = PROFILES[:3] + [_profile(-1, 'D', (5, 3), (30, 9)), _profile(-2, 'E', (10, 2), (30, 9))]
    assert _to_try(tried, full)['replaces']['id'] == 2   # what tasted worst
    fading = full[:4] + [_profile(-2, 'E', (10, 2), (20, 9), (5, 0))]
    assert _to_try(tried, fading)['letter'] == 'E'
    # Never over the best, even if its pump drops off.
    best = full[:2] + [_profile(3, 'C', (15, 1), (18, 9), (5, 0))] + full[3:]
    assert _to_try(tried, best)['replaces']['id'] == 2


def _seconds(shots, bag=BAG, era=1, moved=None, **setting):
    """What Times expects of a shot: (seconds, how far out in log seconds)."""
    at, spread = esp.Times(shots, CURVES, moved=moved).predict([_shot(**setting)], bag, era, NOW)
    return float(np.exp(at[0])), float(np.sqrt(spread[0]))


def test_finer_and_fuller_shots_take_longer():
    shots = [_ran(days=40 - i, grind=12 + i % 4 / 2) for i in range(12)]
    usual, _ = _seconds(shots)
    assert _seconds(shots, grind=12)[0] > usual * 1.08 > usual > _seconds(shots, grind=14)[0] * 1.08
    assert _seconds(shots, dose_g=19)[0] > usual * 1.04


def test_a_bag_that_runs_slow_is_known_after_two_shots():
    others = [_ran(days=60 - i, bag_id=2 + i % 3, bean=f'bean {i % 3}') for i in range(30)]
    slow = [_ran(days=2 - i, usual=15) for i in range(2)]      # it takes 45 s at 13, not 33
    before, unsure = _seconds(others)
    after, surer = _seconds(others + slow)
    assert before < 36 and after > 39 and surer < unsure
    # And only these beans: another new bag starts from the rest.
    assert _seconds(others + slow, {'id': 9, 'bean': 'never pulled'})[0] < after - 2


def test_every_shot_says_how_the_beans_run_whoever_tasted_it():
    sams = [_ran(days=3, usual=15, taster='Sam', taste=None)] * 3
    assert _seconds(sams)[0] > 37


def test_nothing_logged_or_timed_still_gives_a_time():
    for shots in ([], [_shot(total_s=None, flow_s=None)]):
        seconds, unsure = _seconds(shots)
        assert 25 < seconds < 40 and unsure > 0.3


def test_after_a_re_zero_the_beans_still_differ_as_they_did():
    old = [_ran(days=60 - i, usual=15 if i % 2 else 12, bag_id=1 + i % 2, bean=f'bean {i % 2}') for i in range(40)]
    new = [_ran(days=9 - i, usual=8, grind=8, grind_era=2, bag_id=5, bean='another') for i in range(8)]
    slow, fast = (_seconds(old + new, {'id': 7 + i, 'bean': f'bean {i}'}, era=2, grind=8)[0] for i in (1, 0))
    assert slow > fast * 1.15


def test_how_far_the_numbers_moved_at_a_re_zero_gives_the_first_grind_after_it():
    old = [_ran(days=40 - i) for i in range(20)]
    # The old 13 is 8.5 now, so a shot at 8.5 should run as 13 did.
    assert _seconds(old, era=2, moved={2: 4.5}, grind=8.5)[0] == pytest.approx(_seconds(old)[0], rel=0.12)
    told = _suggest(old, era=2, moved={2: 4.5})
    assert abs(told['safe']['grind'] - 8.5) <= 1.5 and 'in the new numbers' in told['why']
    assert "don't count" in _suggest(old, era=2)['why']


def test_a_re_zero_belongs_to_the_shots_after_it():
    shots = [_ran(days=9), _ran(days=5, grind_era=2), _ran(days=4, grind_era=2)]
    day = timedelta(days=1)
    rezeros = [{'zeroed_at': shots[1]['pulled_at'], 'moved': 4.5},      # at that shot's own time
               {'zeroed_at': NOW - 2 * day, 'moved': 1.0}, {'zeroed_at': NOW - day, 'moved': -0.5},   # both since the last shot
               {'zeroed_at': NOW - 8 * day, 'moved': None}]
    assert esp.moved_at(shots, rezeros) == {2: 4.5, 3: 0.5}


def test_two_re_zeros_with_only_a_gusher_between_them_still_get_a_suggestion():
    # No good shot is in either of the last two eras.
    out = _suggest([_ran(days=40 - i) for i in range(10)] + [_ran(days=2, grind_era=2, bad=1)], era=3)
    assert 're-zeroed' in out['why'] and 4 <= out['next']['grind'] <= 24


def test_the_grind_for_a_time_takes_that_time():
    shots = [_ran(days=40 - i, grind=12 + i % 4 / 2) for i in range(12)]
    times = esp.Times(shots, CURVES)
    grinds = times.grinds_for(np.log([30, 45]), [_shot(), _shot(dose_g=19)], BAG, 1, NOW)
    at, _ = times.predict([_shot(grind=grinds[0]), _shot(grind=grinds[1], dose_g=19)], BAG, 1, NOW)
    assert np.exp(at) == pytest.approx([30, 45])


def test_it_learns_the_time_that_tastes_best_not_the_number_on_the_dial():
    # On one bean 40 s is grind 12, on another 15. Each tastes best there.
    shots = []
    for i in range(36):
        usual, bean = ((13.3, 'a'), (16.3, 'b'))[i % 2]
        shot = _ran(days=40 - i, usual=usual, grind=usual - 1.3 + (i // 2 % 5 - 2), bag_id=2 + i % 2, bean=bean)
        shots.append({**shot, 'taste': 8.0 - 12 * abs(np.log(shot['total_s'] / 40))})
    shots += [_ran(days=2, usual=10.3, grind=10.3, taste=6.0)] * 3      # a third bean: 33 s at 10.3, so 40 s is 9
    pick = _suggest(shots, profiles=[1])['safe']
    assert 36 <= pick['seconds'] <= 45 and 8.5 <= pick['grind'] <= 9.5


def test_the_page_can_work_out_the_time_of_any_grind_and_dose():
    shots = [_shot(days=30 - i, grind=12 + i % 3, dose_g=17.5 + i % 2, total_s=30 + i, profile_id=1 + i % 2)
             for i in range(12)]
    for log in (shots, []):
        lines = _suggest(log)['times']
        assert sorted(lines) == [1, 2, 3]
        for profile_id, (at, finer, more) in lines.items():
            for grind, dose in ((9, 18), (13.5, 16.2)):
                assert np.exp(at + finer * grind + more * dose) == pytest.approx(
                    _seconds(log, profile_id=profile_id, grind=grind, dose_g=dose)[0])


def test_a_run_of_low_scores_lowers_what_to_expect_and_keeps_what_was_learned():
    good = [_ran(days=700 - i, temp_f=198 + 4 * (i % 2), taste=8.0 - 3 * (i % 2)) for i in range(40)]
    low = [_ran(days=20 - i, temp_f=200, taste=3.0, bag_id=2, bean='another') for i in range(15)]
    pick = _suggest(good + low, {'id': 3, 'bean': 'never pulled'}, profiles=[1])['safe']
    assert pick['expect'] < 5.5 and pick['temp_f'] < 200


def test_a_shot_that_wasnt_timed_still_teaches_taste():
    shots = [_ran(days=30 - i, temp_f=198 + 4 * (i % 2), taste=9.0 - 5 * (i % 2)) for i in range(16)]
    shots = [{**s, 'total_s': None, 'flow_s': None} for s in shots]
    assert _suggest(shots, profiles=[1])['safe']['temp_f'] < 200


def test_not_knowing_the_time_makes_it_less_sure_of_the_taste():
    shots = [_ran(days=30 - i, taste=6.0 + i % 2) for i in range(20)]
    model = esp.Taste(shots, esp.Times(shots, CURVES), CURVES, NOW)
    at = np.log([33.0, 33.0])
    expected, doubt, near = model.predict([{**_shot(), 'ratio': 38 / 18}] * 2, BAG['bean'], at, np.array([0.0, 0.1]))
    assert near[0] > near[1] and expected[0] == pytest.approx(expected[1], abs=0.3) and (doubt > 0).all()


def _varied(seed, with_it, without):
    """120 shots on six bags, every other one with the tool, varying by these."""
    rng = np.random.default_rng(seed)
    shots = [_ran(days=120 - i, grind=12.5 + i % 3 / 2, bag_id=i // 20, bean=f'bean {i // 20}', usual=12 + i // 20 / 2) for i in range(120)]
    return [{**s, 'total_s': s['total_s'] * np.exp(rng.normal(0, without if i % 2 else with_it))} for i, s in enumerate(shots)]


def test_a_tool_that_steadies_shots_shows_and_one_that_doesnt_says_so():
    used = [i % 2 == 0 for i in range(120)]
    better = [esp.steadiness(esp.Times(_varied(seed, 0.08, 0.16), CURVES), used) for seed in range(20)]
    same = [esp.steadiness(esp.Times(_varied(seed, 0.145, 0.145), CURVES), used) for seed in range(20)]
    assert sum(s['high'] < 1 for s in better) >= 18 and sum(s['low'] > 1 for s in better) == 0
    assert sum(s['high'] < 1 or s['low'] > 1 for s in same) <= 8      # 1 in 5 by luck
    assert np.mean([s['with'] for s in better]) < 0.11 < 0.13 < np.mean([s['without'] for s in better])
    assert abs(np.mean([s['longer'] for s in same])) < 0.03


def test_a_tool_with_too_few_shots_has_no_verdict():
    times = esp.Times([_ran(days=9 - i) for i in range(8)], CURVES)
    assert esp.steadiness(times, [True] + [False] * 6 + [None]) is None


def test_two_shots_alike_to_the_second_give_no_verdict_rather_than_an_error():
    times = SimpleNamespace(inverse=np.eye(4), weights=np.array([0.1, 0.3, 0.2, 0.2]))
    assert esp.steadiness(times, [True, True, False, False]) is None
    assert esp.steadiness(times, [False, False, True, True])['ratio'] == 0


def test_compared_tools_take_turns_in_pairs_in_no_set_order():
    for compared, both in (([4, 7], {4, 7}), ([4], {4, None})):
        turns = [esp.prep_turn(compared, n) for n in range(200)]
        assert all(set(turns[i:i + 2]) == both for i in range(0, 200, 2))
        assert 35 <= sum(turns[i] == 4 for i in range(0, 200, 2)) <= 65      # which goes first is a coin toss


def test_only_shots_from_when_both_were_in_use_are_compared():
    used = [{1}, None, {1}, {1, 2}, {2, 9}, {1}, set(), {2}]
    assert esp.prep_sides(used, [2, 1]) == [None, None, None, None, True, False, None, True]
    assert esp.prep_sides(used, [2]) == [None, None, None, True, True, False, False, True]
    assert esp.prep_sides(used[:3], [2, 1]) == [None] * 3 == esp.prep_sides(used[:3], [2])


def test_a_coffee_is_judged_on_the_same_recipe_and_by_how_many_shots_it_had():
    # Beans a and b taste the same, but b was pulled far too fast.
    shots = [_ran(days=60 - i, bean='ab'[i % 2], bag_id=i % 2, total_s=33 if i % 2 == 0 else 18, taste=7.0 if i % 2 == 0 else 4.0) for i in range(30)]
    shots += [_ran(days=90 - i, bean='c', bag_id=3, total_s=33 if i % 2 else 18, taste=7.0 if i % 2 else 4.0) for i in range(20)]
    shots += [_ran(days=2, bean='lucky', bag_id=4, taste=10.0)]
    coffees = esp.fair_scores(shots, PROFILES, {}, NOW, 'James')['coffees']
    assert coffees['a'][0] - coffees['b'][0] < 1.0          # not the 3 their averages say
    assert coffees['lucky'][0] < 8.5 and coffees['lucky'][1] > coffees['a'][1]


def test_a_profile_is_judged_apart_from_the_coffees_it_was_pulled_on():
    # Profile 1 got the good beans, 2 the poor ones, and both were pulled on c,
    # where 2 did better.
    def shots(bean, bag, profile, taste):
        return [_ran(days=60 - i, bean=bean, bag_id=bag, profile_id=profile, taste=taste) for i in range(12)]
    log = shots('a', 1, 1, 9.0) + shots('b', 2, 2, 5.0) + shots('c', 3, 1, 5.0) + shots('c', 3, 2, 7.0)
    raw = {p: average for p, _n, average, _best in esp.averages(log, lambda s: s['profile_id'])}
    fair = esp.fair_scores(log, PROFILES, {}, NOW, 'James')['profiles']
    assert raw[1] - raw[2] == 1.0 and fair[1] - fair[2] < 0.5
    assert esp.fair_scores([_ran(taste=None)], PROFILES, {}, NOW, 'James') is None
    assert esp.fair_scores(log, [{**p, 'active': 0} for p in PROFILES], {}, NOW, 'James') is None


@pytest.mark.parametrize('notes, family', [('Milk Chocolate, Toasted Almond', 'Chocolate, nut or caramel'), ('blackberry & lime', 'Fruit or floral'),
                                           ('Cherry, cocoa', 'Chocolate and fruit'), ('Balanced', 'Neither'), ('', 'Neither')])
def test_a_bags_notes_put_it_in_a_flavor_family(notes, family):
    assert esp.flavor_family(notes) == family


def test_the_flavors_he_likes_show_once_enough_bags_say_so():
    rng = np.random.default_rng(3)
    shots = [_ran(days=200 - i, bag_id=i // 8, bean=f'bean {i // 8}', taste=float(np.clip(round(6.5 - 1.5 * (i // 8 % 2) + rng.normal()), 1, 10)))
             for i in range(160)]
    notes = {bag: 'Lemon, jasmine' if bag % 2 else 'Dark chocolate' for bag in range(20)}
    sweet, fruity = esp.fair_scores(shots, PROFILES, notes, NOW, 'James')['flavors']
    assert (sweet['name'], fruity['name']) == ('Chocolate, nut or caramel', 'Fruit or floral')
    assert 0.7 < sweet['score'] - fruity['score'] < 2.3
    for flavor, usual in ((sweet, 6.5), (fruity, 5.0)):
        # Two standard errors hold the truth, and ten coffees say it to a point or so.
        assert abs(flavor['score'] - usual) < 2 * flavor['doubt'] and 0.1 < flavor['doubt'] < 0.6
        # Each of its coffees, with its own plain average.
        assert len(flavor['coffees']) == 10 and all(n == 8 and abs(average - usual) < 1.5 for _bean, average, n in flavor['coffees'])
    # Two bags of one coffee are one coffee.
    again = [{**s, 'bean': 'bean 0'} if s['bag_id'] == 2 else s for s in shots]
    sweet = esp.fair_scores(again, PROFILES, notes, NOW, 'James')['flavors'][0]
    assert len(sweet['coffees']) == 9 and max(n for _bean, _average, n in sweet['coffees']) == 16


@pytest.mark.parametrize('every_days, every_shots, due', [(7, None, True), (8, None, False), (None, 3, True), (None, 4, False),
                                                          (8, 3, True), (None, None, False)])
def test_upkeep_is_due_by_days_or_shots_whichever_comes_first(every_days, every_shots, due):
    kind, day = {'every_days': every_days, 'every_shots': every_shots}, timedelta(days=1)
    shots = [_shot(pulled_at=NOW - n * day) for n in (9, 8, 3, 2, 1)]
    state = esp.upkeep_state(kind, [NOW - 30 * day, NOW - 7 * day], shots, NOW)
    assert state == {'last': NOW - 7 * day, 'days': 7, 'shots': 3, 'due': due}
    assert esp.upkeep_state(kind, [], shots, NOW) is None


def test_the_known_curves_can_be_programmed_and_hold_pressure():
    curves = [esp.curve(c.steps) for c in esp.KNOWN_CURVES]
    for known in esp.KNOWN_CURVES:
        assert len(known.steps) == len(esp.STEPS) and len(known.label) <= 60
        assert all(0 < t <= 99 and 0 < p <= 9 for t, p in known.steps)
        assert sum(t for t, _ in known.steps) > esp.CURVE_S
    assert all(esp._gap(a, b) >= esp.SAME_CURVE for i, a in enumerate(curves) for b in curves[:i])


def test_a_suggestion_counts_as_followed_when_what_was_set_matches():
    pick = {'grind': 13.0, 'dose_g': 18.0, 'out_g': 38, 'temp_f': 200.0, 'profile_id': 1}
    # A little more coffee, and a shot stopped a few grams off the target
    # either way: still following it.
    assert esp.followed(_shot(dose_g=18.4, out_g=42.0), pick)
    assert esp.followed(_shot(out_g=34.0), pick)
    # A setting chosen differently, or a shot nowhere near the target, is not.
    for changed in ({'grind': 13.5}, {'temp_f': 202.0}, {'profile_id': 2}, {'dose_g': 18.5},
                    {'out_g': 42.5}, {'out_g': 33.5}):
        assert not esp.followed(_shot(**changed), pick)


def test_what_drips_after_the_stop_is_learned_from_the_shots():
    def pulled(out_g, pick='next', **shown):
        return _shot(out_g=out_g, pick=pick, shown=json.dumps({'next': {'out_g': 38, **shown}, 'safe': {'out_g': 36, **shown}}))
    # Before there are any, what the first ones averaged.
    assert esp.run_on([]) == esp.RUN_ON
    # Measured from where the page said to stop, whichever pick it was, or
    # from the target when that's all it said.
    assert abs(esp.run_on([pulled(39.0, stop_g=36.0)] * 30) - 3) < 0.3
    assert abs(esp.run_on([pulled(39.0, pick='safe')] * 30) - 3) < 0.3
    # Told to stop sooner and landing on the target, it goes on saying so.
    assert abs(esp.run_on([pulled(38.0, stop_g=35.5)] * 60) - 2.5) < 0.2
    # Shots on his own settings, and bad ones, say nothing about it.
    others = [_shot(out_g=48, pick='', shown=None), _shot(out_g=48, pick=None, shown=None), {**pulled(48.0), 'bad': 1}]
    assert esp.run_on(others * 30) == esp.RUN_ON
    # And it's never told to stop after the target, or silly early.
    assert esp.run_on([pulled(35.0)] * 30) == 0 and esp.run_on([pulled(42.0, stop_g=34.0)] * 30) == 4


##### the pages #####

sqlite3.register_converter('DATE', lambda v: date.fromisoformat(v.decode()))
sqlite3.register_converter('DATETIME', lambda v: datetime.fromisoformat(v.decode()))


def _tables():
    """The statements that make espresso_log.sql's tables, as SQLite takes them."""
    with open(os.path.join(ROOT, 'mysql_tables', 'espresso_log.sql'), encoding='utf-8') as f:
        sql = re.sub(r'--.*', '', f.read())
    found = re.findall(r'CREATE TABLE (\w+) \((.*?)\n\) ENGINE', sql, re.S)
    assert [name for name, _ in found] == ['espresso_bags', 'espresso_profiles', 'espresso_shots', 'espresso_rezeros',
                                           'espresso_prep', 'espresso_upkeep_kinds', 'espresso_upkeep', 'espresso_pours']
    for name, body in found:
        lines = [line.strip() for line in re.split(r',\s*\n', body)]
        lines = [re.sub(r'^id\s+INT\s+NOT NULL AUTO_INCREMENT', 'id INTEGER', line) for line in lines]
        lines = [re.sub(r'^UNIQUE KEY \w+', 'UNIQUE', line) for line in lines if not line.startswith('KEY ')]
        yield f"CREATE TABLE {name} ({', '.join(lines)})"


class _Tables:
    """Stands in for extensions.db_cursor. A statement containing `fail`
    fails."""

    def __init__(self):
        # Any thread: tests/browser/test_espresso_page.py's server has its own.
        self.conn = sqlite3.connect(':memory:', detect_types=sqlite3.PARSE_DECLTYPES, isolation_level=None, check_same_thread=False)
        self.fail = None
        self.locked = False     # by someone else (extensions.named_lock)
        self.conn.create_function('GET_LOCK', 2, lambda name, seconds: int(not self.locked))
        self.conn.create_function('RELEASE_LOCK', 1, lambda name: 1)
        for sql in _tables():
            self.conn.execute(sql)

    @contextmanager
    def __call__(self):
        db, cursor = self, self.conn.cursor()

        class Cursor:
            lastrowid = property(lambda self: cursor.lastrowid)
            description = property(lambda self: cursor.description)
            fetchall = staticmethod(cursor.fetchall)
            fetchone = staticmethod(cursor.fetchone)

            def execute(self, sql, params=()):
                if db.fail and db.fail in sql:
                    raise RuntimeError('the statement failed')
                sql = {'START TRANSACTION': 'BEGIN'}.get(sql, sql).replace('%s', '?')
                try:
                    cursor.execute(sql, [str(p) if isinstance(p, date) else p for p in params])
                except sqlite3.OperationalError as e:
                    if 'no such table' in str(e):
                        raise mysql.connector.ProgrammingError(str(e), errno=1146) from e
                    raise
                except sqlite3.IntegrityError as e:
                    if 'UNIQUE' in str(e):
                        raise mysql.connector.IntegrityError(str(e), errno=1062) from e
                    raise

        yield self.conn, Cursor()

    def rows(self, sql):
        cursor = self.conn.execute(sql)
        names = [column[0] for column in cursor.description]
        return [dict(zip(names, row)) for row in cursor.fetchall()]

    def shots(self):
        return self.rows('SELECT * FROM espresso_shots ORDER BY id')


@pytest.fixture
def db(monkeypatch):
    tables = _Tables()
    tables.conn.execute("INSERT INTO espresso_upkeep_kinds (id, name, rezero) VALUES (1, 'Grinder re-zero', 1)")
    monkeypatch.setattr(route, 'db_cursor', tables)
    return tables


@pytest.fixture
def admin(client, monkeypatch):
    """The test client, logged in with the admin password."""
    from support import _admin_headers
    client.environ_base['HTTP_AUTHORIZATION'] = _admin_headers(monkeypatch)['Authorization']
    return client


@pytest.fixture
def log(db):
    """A bag, three profiles and a shot to start from."""
    db.conn.executescript("""
        INSERT INTO espresso_bags (id, roaster, name, roast, opened) VALUES (1, 'Roaster', 'Beans', 'Medium', '2026-12-01');
        INSERT INTO espresso_profiles (id, version, letter, label, t1, p1, active)
        VALUES (1, 'A1', 'A', 'Flat', 30, 9, 0), (2, 'A2', 'A', 'Flat', 35, 9, 1), (3, 'B1', 'B', 'Soft', 30, 6, 1);
        INSERT INTO espresso_shots (id, pulled_at, bag_id, profile_id, grind, grind_era, dose_g, out_g, temp_f, total_s, flow_s, taste)
        VALUES (1, '2026-12-02 08:00:00', 1, 2, 13, 2, 18, 38, 200, 33, 23, 6);
    """)
    return db


# What the log form sends for a shot.
FORM = {'form_id': 'abcd1234abcd1234', 'bag_id': '1', 'profile_id': '2', 'grind': '12.5', 'dose_g': '18',
        'out_g': '40.5', 'temp_f': '200', 'total_s': '34', 'flow_s': '25', 'taste': '7', 'sour': '1', 'bitter': '0',
        'notes': 'ok', 'pulled_at': '2026-12-03T08:30', 'suggestions': '{}'}

GETS = ['/espresso', '/espresso/history', '/espresso/setup']
POSTS = ['/espresso/log', '/espresso/delete', '/espresso/bag', '/espresso/bag_finish', '/espresso/bag_thaw',
         '/espresso/upkeep', '/espresso/upkeep_kind', '/espresso/prep', '/espresso/prep_link', '/espresso/prep_order',
         '/espresso/profile', '/espresso/profile_active', '/espresso/lost_pour']
DATA = ['/espresso/from_scale?ago=5', '/espresso/shot_pour?shot=1']     # what the pages' scripts ask for


def test_nothing_opens_without_the_password(client):
    # conftest.py's fixture fails any of them that reaches the database first.
    for path in GETS + DATA:
        assert client.get(path).status_code == 401, path
    for path in POSTS:
        assert client.post(path, data=FORM).status_code == 401, path
        assert client.get(path).status_code in (404, 405), path   # a link can't change anything


def test_every_page_opens_with_nothing_logged(admin, db):
    for path in GETS:
        assert admin.get(path).status_code == 200, path


def test_every_page_opens_with_shots_logged(admin, log):
    for day in range(3, 9):
        resp = admin.post('/espresso/log', data={**FORM, 'form_id': f'form{day}', 'pulled_at': f'2026-12-0{day}T08:30'})
        assert resp.status_code == 302
    assert [s['pulled_at'].day for s in log.shots()] == [2, 3, 4, 5, 6, 7, 8]
    for path in GETS + ['/espresso?edit=1', '/espresso?bag=1', '/espresso?bag=99', '/espresso?edit=x',
                        '/espresso/setup?edit=1', '/espresso?who=Nobody', '/espresso/history?who=Nobody']:
        assert admin.get(path).status_code == 200, path


def test_a_shot_is_saved(admin, log):
    resp = admin.post('/espresso/log', data={**FORM, 'out_g': '40.3', 'temp_f': '200.1'})
    assert resp.status_code == 302 and resp.headers['Location'].startswith('/espresso?bag=1')
    shot = log.shots()[-1]
    assert {k: shot[k] for k in ('bag_id', 'profile_id', 'grind', 'dose_g', 'out_g', 'temp_f', 'total_s', 'flow_s',
                                 'taste', 'sour', 'bitter', 'bad', 'notes', 'grind_era', 'pick')} == {
        'bag_id': 1, 'profile_id': 2, 'grind': 12.5, 'dose_g': 18, 'out_g': 40.3, 'temp_f': 200.1, 'total_s': 34,
        'flow_s': 25, 'taste': 7, 'sour': 1, 'bitter': 0, 'bad': 0, 'notes': 'ok', 'grind_era': 2, 'pick': ''}
    assert shot['pulled_at'] == datetime(2026, 12, 3, 8, 30)


def test_taste_is_scored_whole_but_a_half_from_before_is_kept(admin, log):
    log.conn.execute('UPDATE espresso_shots SET taste = 6.5 WHERE id = 1')
    assert 'name="taste_half"' not in _page(admin, '/espresso')
    # Changing a shot scored in halves shows its half, so saving keeps it.
    assert 'name="taste_half" value="1" checked' in _page(admin, '/espresso?edit=1')
    form = {**FORM, 'id': '1', 'taste': '6', 'taste_half': '1', 'pulled_at': ''}
    assert admin.post('/espresso/log', data=form).status_code == 302
    assert log.shots()[0]['taste'] == 6.5


def test_only_the_settings_and_the_taste_are_needed(admin, log):
    skipped = dict.fromkeys(('total_s', 'flow_s', 'sour', 'bitter', 'notes', 'pulled_at', 'suggestions', 'form_id'), '')
    assert admin.post('/espresso/log', data={**FORM, **skipped}).status_code == 302
    shot = log.shots()[-1]
    assert shot['total_s'] is None and shot['flow_s'] is None and shot['sour'] is None and shot['bitter'] is None
    assert abs(shot['pulled_at'] - route._now()) < timedelta(minutes=1)


def test_a_shot_nobody_tasted_is_saved_and_can_be_tasted_later(admin, log):
    # Said on purpose: a taste left out is still refused (test_a_typo_...).
    assert admin.post('/espresso/log', data={**FORM, 'taste': 'none', 'taste_half': '1'}).status_code == 302
    shot = log.shots()[-1]
    # How it ran is kept; sour and bitter, greyed out on the page, aren't.
    assert shot['taste'] is None and (shot['sour'], shot['bitter'], shot['flow_s']) == (None, None, 25)
    for path in ('/espresso', '/espresso/history'):
        assert 'title="Not tasted">-<' in _page(admin, path)
    _page(admin, '/espresso/setup')
    # Changing it shows it untasted, with no half to keep, and it can be
    # given a taste after all.
    edit = _page(admin, f"/espresso?edit={shot['id']}")
    assert 'value="none" required checked' in edit and 'name="taste_half"' not in edit
    assert admin.post('/espresso/log', data={**FORM, 'id': str(shot['id']), 'pulled_at': ''}).status_code == 302
    assert log.shots()[-1]['taste'] == 7


@pytest.mark.parametrize('changes', [
    {'grind': ''}, {'grind': 'fine'}, {'grind': '60'}, {'grind': 'nan'}, {'dose_g': '180'}, {'out_g': '-1'},
    {'temp_f': '90'}, {'temp_f': 'inf'}, {'flow_s': '50'}, {'total_s': '999'},
    {'taste': ''}, {'taste': '11'}, {'taste': '10', 'taste_half': '1'}, {'taste': '0'}, {'sour': '3'}, {'bitter': '-1'},
    {'bag_id': '99'}, {'bag_id': ''}, {'profile_id': '99'}, {'profile_id': "1' OR 1=1"}, {'id': '99'}, {'id': 'x'},
    {'taster': 'Nobody'}, {'pulled_at': 'yesterday'}, {'pulled_at': '2999-01-01T08:00'}, {'pulled_at': '2026-12-03T08:30+02:00'},
])
def test_a_typo_is_refused_and_nothing_is_saved(admin, log, changes):
    before = log.shots()
    assert admin.post('/espresso/log', data={**FORM, **changes}).status_code == 400
    assert log.shots() == before


def test_a_shot_can_be_sour_and_bitter_and_the_form_to_change_it_says_so(admin, log):
    assert admin.post('/espresso/log', data={**FORM, 'sour': '1', 'bitter': '2'}).status_code == 302
    assert (log.shots()[-1]['sour'], log.shots()[-1]['bitter']) == (1, 2)
    page = _page(admin, '/espresso?edit=2')
    assert 'name="sour" value="1" checked' in page and 'name="bitter" value="2" checked' in page


def test_what_a_setting_was_shows_once_when_both_picks_are_the_same(admin, log, monkeypatch):
    # With no credit for doubt, both are the one expected to taste best.
    monkeypatch.setattr(esp, 'EXPLORE', 0)
    assert admin.post('/espresso/log', data={**FORM, 'flow_s': '12', 'taste': '3'}).status_code == 302
    page = _page(admin, '/espresso?bag=1')
    assert _suggested(page)['next'] == _suggested(page)['safe']
    assert len(re.findall(r'(?:finer|coarser), was 12\.5', page)) == 1


def test_a_fast_shot_can_drip_on_after_the_machine_stops(admin, log):
    assert admin.post('/espresso/log', data={**FORM, 'total_s': '16', 'flow_s': '22'}).status_code == 302
    assert log.shots()[-1]['flow_s'] == 22


def test_a_form_sent_twice_saves_one_shot(admin, log):
    first, again = (admin.post('/espresso/log', data=FORM) for _ in range(2))
    assert len(log.shots()) == 2
    # Either way the page opens on the shot it saved, and forgets the form.
    assert first.status_code == again.status_code == 302
    assert 'shot=2' in first.headers['Location'] and 'shot=2' in again.headers['Location']


def _rezeros(db):
    return db.rows('SELECT * FROM espresso_upkeep WHERE kind_id = 1')


def _rezero(admin, **form):
    return admin.post('/espresso/upkeep', data={'kind_id': '1', **form})


def test_a_re_zero_said_on_setup_starts_the_next_shot_over_once(admin, log):
    assert _rezero(admin, notes='burrs cleaned').status_code == 302
    assert _rezero(admin).status_code == 302   # a second tap
    assert [z['notes'] for z in _rezeros(log)] == ['burrs cleaned']
    for path in GETS:
        assert admin.get(path).status_code == 200, path
    # A shot from before it, logged late, is still in the old numbers.
    for form_id, pulled_at in (('late', FORM['pulled_at']), ('a', ''), ('b', '')):
        assert admin.post('/espresso/log', data={**FORM, 'form_id': form_id, 'pulled_at': pulled_at}).status_code == 302
    assert [s['grind_era'] for s in log.shots()] == [2, 2, 3, 3]
    # A shot has its era now, so it's too late to undo.
    assert 'name="delete"' not in _page(admin, '/espresso/setup')
    admin.post('/espresso/upkeep', data={'id': _rezeros(log)[0]['id'], 'delete': '1'})
    assert len(_rezeros(log)) == 1


def test_a_re_zero_said_by_mistake_can_be_undone_before_the_next_shot(admin, log):
    _rezero(admin)
    undo = {'id': _rezeros(log)[0]['id'], 'delete': '1'}
    assert f'name="id" value="{undo["id"]}"' in _page(admin, '/espresso/setup')
    assert admin.post('/espresso/upkeep', data=undo).status_code == 302
    assert _rezeros(log) == []
    admin.post('/espresso/log', data={**FORM, 'pulled_at': ''})
    assert log.shots()[-1]['grind_era'] == 2


def test_a_shot_is_logged_when_its_timer_stopped(admin, log):
    # Not when it's saved: scored after a re-zero, it would be in the wrong
    # era, and those grind numbers mean something else.
    log.conn.execute('INSERT INTO espresso_upkeep (kind_id, done_at) VALUES (1, ?)', (str(route._now() - timedelta(hours=1)),))

    def saved(form_id, ago, **form):
        sent = {**FORM, 'pulled_at': '', 'form_id': form_id, 'stopped_ago': ago, **form}
        assert admin.post('/espresso/log', data=sent).status_code == 302
        shot = log.rows('SELECT * FROM espresso_shots ORDER BY id DESC LIMIT 1')[0]
        return shot['pulled_at'], shot['grind_era']
    when, era = saved('a', '7200')
    assert abs(when - (route._now() - timedelta(hours=2))) < timedelta(minutes=1) and era == 2
    # A time typed counts over it.
    assert saved('b', '7200', pulled_at='2026-12-03T08:30') == (datetime(2026, 12, 3, 8, 30), 2)
    # One that can't be right isn't worth losing the shot over: it's now.
    for i, wrong in enumerate(('', 'x', '-5', '9' * 30, '1.5', '691201')):
        when, era = saved(f'c{i}', wrong)
        assert abs(when - route._now()) < timedelta(minutes=1) and era == 3, wrong


def _last(log):
    return log.rows('SELECT * FROM espresso_shots ORDER BY id DESC LIMIT 1')[0]


def _bag_picked(page):
    return re.search(r'name="bag_id" value="(\d+)"', page)[1]


def test_a_finished_bag_takes_no_new_shot(admin, log):
    # Every save leaves the address on its bag, and a phone opens that again.
    log.conn.execute("INSERT INTO espresso_bags (id, roaster, name, roast, opened) VALUES (2, 'Roaster', 'Others', 'Dark', '2026-12-02')")
    assert _bag_picked(_page(admin, '/espresso?bag=1')) == '1'
    log.conn.execute("UPDATE espresso_bags SET finished = '2026-12-05' WHERE id = 1")
    assert _bag_picked(_page(admin, '/espresso?bag=1')) == '2'
    # But a shot pulled before it was finished still goes on it, and the form
    # after that is for the open one.
    assert _bag_picked(_page(admin, '/espresso?bag=1&held=1')) == '1'
    after = admin.post('/espresso/log', data={**FORM, 'form_id': 'late'}, follow_redirects=True, base_url='https://localhost').get_data(as_text=True)
    assert _last(log)['bag_id'] == 1 and _bag_picked(after) == '2' and 'class="esp-saved' in after


def test_moving_a_shot_past_a_re_zero_moves_its_grind_numbers_too(admin, log):
    log.conn.execute("INSERT INTO espresso_upkeep (kind_id, done_at) VALUES (1, '2026-12-04 08:00:00')")
    edit = {**FORM, 'form_id': ''}
    admin.post('/espresso/log', data={**FORM, 'pulled_at': '2026-12-04T09:00:00'})
    assert _last(log)['grind_era'] == 3
    for when, era in (('2026-12-04T09:00:00', 3), ('2026-12-04T07:00:00', 2), ('2026-12-04T10:00:00', 3)):
        assert admin.post('/espresso/log', data={**edit, 'id': '2', 'pulled_at': when}).status_code == 302
        assert _last(log)['grind_era'] == era, when
    # The first shot of all, moved within its own day, isn't on the scale of the next one.
    for when in ('2026-12-02T07:00:00', '2026-12-02T10:00:00'):
        admin.post('/espresso/log', data={**edit, 'id': '1', 'pulled_at': when})
        assert log.rows('SELECT grind_era FROM espresso_shots WHERE id = 1')[0]['grind_era'] == 2, when
    # The only shot there is keeps its own: nothing says what it should be.
    log.conn.execute('DELETE FROM espresso_shots WHERE id = 2')
    admin.post('/espresso/log', data={**edit, 'id': '1', 'pulled_at': '2026-12-01T10:00:00'})
    assert _last(log)['grind_era'] == 2


def test_a_shot_corrected_later_followed_what_it_did(admin, log):
    said = {'grind': 12.5, 'dose_g': 18, 'out_g': 40, 'temp_f': 200, 'profile_id': 2}
    shown = json.dumps({'who': 'James', 'next': said, 'safe': {**said, 'grind': 14}})
    admin.post('/espresso/log', data={**FORM, 'suggestions': shown})
    edit = {**FORM, 'form_id': '', 'id': '2'}
    for change, pick in (({}, 'next'), ({'grind': '9'}, ''), ({'grind': '14'}, 'safe'), ({}, 'next')):
        admin.post('/espresso/log', data={**edit, **change})
        assert _last(log)['pick'] == pick, change


def test_a_shot_saved_twice_with_changes_says_they_werent_kept(admin, log):
    def saved(**form):
        return admin.post('/espresso/log', data={**FORM, **form}).headers['Location']
    saved()
    assert 'already+saved.' in saved() and 'Edit' not in saved()
    assert 'Edit' in saved(notes='another') and _last(log)['notes'] == 'ok'


def test_a_flow_longer_than_the_shot_is_refused(admin, log):
    # The two boxes swapped. Before the timer, the flow was the scale's, which ran on.
    for when, status in (('2026-12-03T08:30', 302), ('2026-12-12T08:30', 400)):
        assert admin.post('/espresso/log', data={**FORM, 'form_id': when[:10], 'pulled_at': when, 'total_s': '25', 'flow_s': '32'}).status_code == status


def test_a_flow_is_checked_by_when_its_shot_was_pulled(admin, log):
    # Its When cleared, a shot being changed keeps the time it has.
    edit = {**FORM, 'form_id': '', 'id': '1', 'pulled_at': '', 'total_s': '25', 'flow_s': '32'}
    for when, status in (('2026-12-02 08:00:00', 302), ('2026-12-12 08:00:00', 400)):
        log.conn.execute('UPDATE espresso_shots SET pulled_at = ?', (when,))
        assert admin.post('/espresso/log', data=edit).status_code == status
        assert str(_last(log)['pulled_at']) == when


def test_the_grind_isnt_compared_with_one_from_before_a_re_zero(admin, log):
    log.conn.execute('UPDATE espresso_shots SET grind = 20')
    assert 'finer, was 20<' in _page(admin, '/espresso')
    log.conn.execute("INSERT INTO espresso_upkeep (kind_id, done_at, moved) VALUES (1, '2026-12-04 08:00:00', 5)")
    assert 'was 20<' not in _page(admin, '/espresso')


def test_a_re_zero_the_other_way_round_the_dial(admin, log):
    # 48 at the mark is 2 short of 0 on a dial that goes round at 50.
    kind = {'kind_id': '1', 'moved_from': '48', 'moved_to': '0'}
    assert admin.post('/espresso/upkeep', data=kind).status_code == 302
    assert log.rows('SELECT moved FROM espresso_upkeep')[0]['moved'] == -2


def test_a_note_for_upkeep_already_done_today_is_kept(admin, log):
    log.conn.execute("INSERT INTO espresso_upkeep_kinds (id, name) VALUES (2, 'Backflush')")
    for note in ('', 'with powder', 'again'):
        assert admin.post('/espresso/upkeep', data={'kind_id': '2', 'notes': note}).status_code == 302
    assert [u['notes'] for u in log.rows('SELECT notes FROM espresso_upkeep')] == ['with powder']
    # And how far a re-zero moved the numbers, remembered after the tap.
    for form in ({}, {'moved_from': '3', 'moved_to': '0'}):
        assert _rezero(admin, **form).status_code == 302
    assert [z['moved'] for z in _rezeros(log)] == [3]


def test_opening_a_bag_twice_or_dated_back(admin, log):
    new = {'roaster': 'Roaster', 'name': 'More', 'roast': 'Dark', 'opened': '2026-11-20', 'finish': '1'}
    for _ in range(2):      # Back, and the button again
        assert admin.post('/espresso/bag', data=new).status_code == 302
    bags = log.rows('SELECT id, opened, finished FROM espresso_bags ORDER BY id')
    assert len(bags) == 2 and str(bags[0]['finished']) == str(bags[0]['opened']) == '2026-12-01'
    # Two of the same into the freezer are two bags.
    for _ in range(2):
        admin.post('/espresso/bag', data={**new, 'name': 'Frozen', 'opened': '', 'frozen': '2026-12-01', 'finish': ''})
    assert len(log.rows('SELECT id FROM espresso_bags')) == 4


def test_a_shot_can_be_moved_to_a_finished_bag(admin, log):
    log.conn.execute("INSERT INTO espresso_bags (id, roaster, name, roast, opened, finished) VALUES (2, 'Roaster', 'Others', 'Dark', '2026-11-02', '2026-11-30')")
    page = _page(admin, '/espresso?edit=1')
    assert '<option value="2">' in page and '<option value="1" selected>' in page


def _prep_list(admin, *items):
    """Prep listed on Setup: (name, state) each."""
    for name, state in items:
        assert admin.post('/espresso/prep', data={'name': name, 'state': state}).status_code == 302


def _offered(page):
    """The prep on the shot form: {id: ticked}."""
    return {int(i): bool(on) for i, on in re.findall(r'name="prep" value="(\d+)"( checked)?', page)}


def test_the_usual_prep_is_ticked_and_each_shot_keeps_what_it_used(admin, log):
    _prep_list(admin, ('WDT', 'usual'), ('Puck screen', 'usual'), ('Blind shaker', 'sometimes'), ('Old tamper', 'usual'))
    admin.post('/espresso/prep', data={'id': '4', 'state': 'off'})
    assert _offered(_page(admin, '/espresso')) == {1: True, 2: True, 3: False}
    # As ticked, with the shaker instead, and with nothing.
    for form_id, used in (('a', ['1', '2']), ('b', ['2', '3']), ('c', [])):
        form = {**FORM, 'form_id': form_id, 'prep_asked': '1', 'prep': used}
        assert admin.post('/espresso/log', data=form).status_code == 302
    # A form from before prep was asked (or with none listed) says nothing.
    admin.post('/espresso/log', data={**FORM, 'form_id': 'd'})
    assert [s['prep'] for s in log.shots()] == [None, '1,2', '2,3', '', None]
    # Changing a shot shows what it used, even prep that's off now.
    admin.post('/espresso/prep', data={'id': '3', 'state': 'off'})
    assert _offered(_page(admin, '/espresso?edit=3')) == {1: False, 2: True, 3: True}
    # One from before prep was asked isn't asked now, and keeps its NULL.
    assert _offered(_page(admin, '/espresso?edit=1')) == {}
    assert admin.post('/espresso/log', data={**FORM, 'id': '1', 'pulled_at': ''}).status_code == 302
    assert log.shots()[0]['prep'] is None
    # Changing which is usual changes new shots' form only.
    admin.post('/espresso/prep', data={'id': '1', 'state': 'sometimes'})
    assert _offered(_page(admin, '/espresso')) == {1: False, 2: True}
    assert [s['prep'] for s in log.shots()][1:3] == ['1,2', '2,3']


def test_prep_being_compared_takes_turns(admin, log):
    _prep_list(admin, ('WDT', 'compare'), ('Blind shaker', 'compare'), ('Puck screen', 'usual'))
    seen = []
    for i in range(4):
        page = _page(admin, '/espresso')
        offered = _offered(page)
        assert offered[3] and offered[1] != offered[2]      # exactly one of the two, and the usual ones as ever
        assert f"Comparing: {'WDT' if offered[1] else 'Blind shaker'} this time." in page
        seen.append(offered[1])
        used = [str(p) for p, on in offered.items() if on]
        assert admin.post('/espresso/log', data={**FORM, 'form_id': f'form{i}', 'prep_asked': '1', 'prep': used}).status_code == 302
    assert seen[1] != seen[2]      # shots 2 and 3 of the log are a pair
    # Two at a time, whether it's a new one or one on the list. One already on Compare can be told so again.
    assert admin.post('/espresso/prep', data={'name': 'Tamper', 'state': 'compare'}).status_code == 400
    assert admin.post('/espresso/prep', data={'id': '3', 'state': 'compare'}).status_code == 400
    assert admin.post('/espresso/prep', data={'id': '1', 'state': 'compare'}).status_code == 302
    # One alone is used every other shot.
    admin.post('/espresso/prep', data={'id': '1', 'state': 'off'})
    page = _page(admin, '/espresso')
    assert f"Comparing: {'' if _offered(page)[2] else 'without '}Blind shaker this time." in page
    admin.post('/espresso/prep', data={'id': '2', 'state': 'off'})
    assert 'Your usual is ticked.' in _page(admin, '/espresso')


@pytest.fixture
def linked(admin, log):
    """Two portafilters, a shot uses one of, and a puck screen."""
    _prep_list(admin, ('Naked', 'usual'), ('Puck screen', 'usual'), ('Spouted', 'usual'))
    assert admin.post('/espresso/prep_link', data={'first': '3', 'other': '1'}).status_code == 302
    return log


def _one_of(page):
    """The linked prep on the shot form: {id: picked}."""
    return {int(i): bool(on) for i, on in re.findall(r'type="radio" name="prep_1" value="(\d+)"( checked)?', page)}


def _states(db):
    return {p['id']: (p['state'], p['linked']) for p in db.rows('SELECT * FROM espresso_prep')}


def _pull(admin, form_id, *prep, **form):
    return admin.post('/espresso/log', data={**FORM, 'form_id': form_id, 'prep_asked': '1', 'prep': list(prep), **form}).status_code


def test_a_shot_uses_one_of_linked_prep_and_never_two(admin, linked):
    # Linked, only one can be the usual, and it's the one a shot starts on.
    assert _states(linked) == {1: ('usual', 1), 2: ('usual', None), 3: ('sometimes', 1)}
    page = _page(admin, '/espresso')
    assert _one_of(page) == {1: True, 3: False} and _offered(page) == {2: True}
    assert _pull(admin, 'a', '2', prep_1='3') == 302
    assert linked.shots()[-1]['prep'] == '2,3'
    # Neither is refused on a new shot, and both on any: here a page left
    # open from before they were linked, which sends each as a box.
    before = linked.shots()
    assert _pull(admin, 'b', '2') == _pull(admin, 'c', '1', '3') == _pull(admin, 'd', '1', prep_1='3') == 400
    assert _pull(admin, 'e', '1', '3', id='2', pulled_at='') == 400 and linked.shots() == before
    assert _pull(admin, 'f', '1') == 302 and linked.shots()[-1]['prep'] == '1'


def test_a_shot_from_before_prep_was_linked_can_still_be_changed(admin, log):
    _prep_list(admin, ('Naked', 'usual'), ('Puck screen', 'usual'), ('Spouted', 'sometimes'))
    assert _pull(admin, 'a', '2') == 302
    admin.post('/espresso/prep_link', data={'first': '1', 'other': '3'})
    # It says neither, and saving it says neither still.
    assert _one_of(_page(admin, '/espresso?edit=2')) == {1: False, 3: False}
    assert _pull(admin, 'b', '2', id='2', pulled_at='', notes='late') == 302 and log.shots()[-1]['prep'] == '2'


@pytest.mark.parametrize('prep', [['2'], ['1', '2', '3']])
def test_a_shot_saved_before_prep_was_linked_and_sent_again_is_known(admin, log, prep):
    # The answer to the first was lost, so to him it isn't saved yet: a
    # refusal would leave him no way on.
    _prep_list(admin, ('Naked', 'usual'), ('Puck screen', 'usual'), ('Spouted', 'usual'))
    form = {**FORM, 'prep_asked': '1', 'prep': prep}
    admin.post('/espresso/log', data=form)
    admin.post('/espresso/prep_link', data={'first': '1', 'other': '3'})
    again = admin.post('/espresso/log', data=form)
    assert again.status_code == 302 and 'already+saved.' in again.headers['Location']
    assert len(log.shots()) == 2 and _last(log)['prep'] == ','.join(prep)


def test_a_page_from_before_a_link_changed_still_says_what_was_used(admin, linked):
    # Its button has the name of the link as it was.
    admin.post('/espresso/prep_link', data={'unlink': '1'})
    assert _pull(admin, 'a', '2', prep_1='3') == 302 and linked.shots()[-1]['prep'] == '2,3'
    linked.conn.execute('UPDATE espresso_prep SET linked = 2')
    assert _pull(admin, 'b', prep_1='3') == 302 and linked.shots()[-1]['prep'] == '3'


def test_which_linked_prep_a_shot_starts_on(admin, linked):
    def said(prep_id, state):
        assert admin.post('/espresso/prep', data={'id': str(prep_id), 'state': state}).status_code == 302
    # A new usual one takes over from the last.
    said(3, 'usual')
    assert _states(linked)[1] == ('sometimes', 1) and _one_of(_page(admin, '/espresso')) == {1: False, 3: True}
    # With no usual one, whichever was used last.
    said(3, 'sometimes')
    for form_id, used in (('a', '3'), ('b', '1')):
        _pull(admin, form_id, prep_1=used)
        assert [i for i, on in _one_of(_page(admin, '/espresso')).items() if on] == [int(used)]
    # On Compare, whose turn it is; and one alone takes turns with the other.
    for compared in ((1, 3), (1,)):
        said(1, 'compare')
        said(3, 'compare' if 3 in compared else 'sometimes')
        seen = set()
        for i in range(4):
            page = _page(admin, '/espresso')
            now = [i for i, on in _one_of(page).items() if on]
            assert len(now) == 1 and ('Comparing: Naked' in page or 3 in now)
            seen.update(now)
            assert _pull(admin, f'{len(compared)}{i}', prep_1=str(now[0])) == 302
        assert seen == {1, 3}
    # The other one off, there's nothing to pick between: a box like any other.
    said(3, 'off')
    said(1, 'usual')
    page = _page(admin, '/espresso')
    assert _one_of(page) == {} and _offered(page) == {1: True, 2: True}
    assert _pull(admin, 'z', '2') == 302


def test_linking_a_third_and_taking_a_link_apart(admin, linked):
    _prep_list(admin, ('Another', 'usual'))
    assert admin.post('/espresso/prep_link', data={'first': '4', 'other': '3'}).status_code == 302
    assert _states(linked) == {1: ('usual', 1), 2: ('usual', None), 3: ('sometimes', 1), 4: ('sometimes', 1)}
    assert len(_one_of(_page(admin, '/espresso'))) == 3 and 'value="1" class="esp-chip">Unlink' in _page(admin, '/espresso/setup')
    before = _states(linked)
    for form in ({'first': '1', 'other': '1'}, {'first': '1', 'other': '9'}, {'first': '1'}, {}):
        assert admin.post('/espresso/prep_link', data=form).status_code == 400
    assert _states(linked) == before
    assert admin.post('/espresso/prep_link', data={'unlink': '1'}).status_code == 302
    assert {link for _state, link in _states(linked).values()} == {None}
    assert _offered(_page(admin, '/espresso')) == {1: True, 2: True, 3: False, 4: False}


def _order(admin, *ids):
    return admin.post('/espresso/prep_order', data={'ids': [str(i) for i in ids]}).status_code


def test_prep_is_listed_in_the_order_it_was_put_in(admin, log):
    _prep_list(admin, ('WDT', 'usual'), ('Old tamper', 'off'), ('Puck screen', 'usual'), ('Shaker', 'sometimes'))
    assert _order(admin, 1, 4, 3) == 302
    assert list(_offered(_page(admin, '/espresso'))) == [1, 4, 3]
    # A new one goes last, and so does one that was off when the order was saved.
    _prep_list(admin, ('Funnel', 'usual'))
    admin.post('/espresso/prep', data={'id': '2', 'state': 'usual'})
    assert list(_offered(_page(admin, '/espresso'))) == [1, 4, 3, 2, 5]
    # One that isn't on the list is refused, and nothing moves.
    assert _order(admin, 5, 9) == _order(admin, 5, 'x') == 400
    assert list(_offered(_page(admin, '/espresso'))) == [1, 4, 3, 2, 5]


def test_the_order_of_prep_changes_nothing_else(admin, linked):
    # Whose turn it is on Compare, what a shot says it used, and which of the
    # linked ones is the usual.
    _prep_list(admin, ('WDT', 'compare'), ('Shaker', 'compare'))
    page = _page(admin, '/espresso')
    before = _offered(page), _one_of(page), _states(linked)
    assert _order(admin, 5, 4, 3, 2, 1) == 302
    page = _page(admin, '/espresso')
    assert (_offered(page), _one_of(page), _states(linked)) == before
    assert list(_offered(page)) == [5, 4, 2] and list(_one_of(page)) == [3, 1]
    assert _pull(admin, 'a', '5', '2', prep_1='3') == 302 and linked.shots()[-1]['prep'] == '2,3,5'


def test_history_opens_with_prep_on_compare_before_anything_else_is_set_up(admin, db):
    _prep_list(admin, ('WDT', 'compare'))
    assert 'No shots logged yet.' in _page(admin, '/espresso/history')
    compared = route._comparison([], [], [{'id': 1, 'name': 'WDT', 'state': 'compare'}])
    assert compared['rows'] == [('WDT', 0, None), ('Without it', 0, None)] and 'Too early to say' in compared['said']


def test_history_compares_prep_only_while_some_is_on_compare(admin, log):
    _prep_list(admin, ('WDT', 'usual'), ('Blind shaker', 'usual'))
    for i in range(6):
        admin.post('/espresso/log', data={**FORM, 'form_id': f'form{i}', 'pulled_at': f'2026-12-03T08:{i + 10}', 'prep_asked': '1',
                                          'prep': [str(1 + i % 2)], 'total_s': str(30 + i)})
    assert 'Prep being compared' not in _page(admin, '/espresso/history')
    for i in ('1', '2'):
        admin.post('/espresso/prep', data={'id': i, 'state': 'compare'})
    page = _page(admin, '/espresso/history')
    assert 'Too early to say: it takes at least 15 shots each way.' in page
    # From the first shot when both had been used.
    assert re.findall(r'<tr><td>(WDT|Blind shaker)</td><td class="num">(\d)</td><td class="num">\d+%</td>', page) == [('WDT', '2'), ('Blind shaker', '3')]


@pytest.mark.parametrize('n, low, high, longer, other, said', [
    (14, 0.5, 0.8, 0.1, True, 'Too early to say: it takes at least 15 shots each way.'),
    (15, 0.5, 0.8, 0.06, True, 'Probably steadier with A. Shots with A take 6% longer.'),
    (15, 1.2, 1.9, -0.06, True, 'Probably steadier with B. Shots with A take 6% less time.'),
    (15, 1.2, 1.9, 0, False, 'Probably steadier without A. Shots with A take no longer or shorter.'),
    (44, 0.8, 1.2, 0.1, True, "Can't tell yet. Shots with A take 10% longer."),
    (45, 0.8, 1.2, 0.1, True, 'About the same: use whichever you like. Shots with A take 10% longer.')])
def test_the_verdict_on_prep_waits_for_enough_shots(monkeypatch, n, low, high, longer, other, said):
    monkeypatch.setattr(esp, 'steadiness', lambda times, used: {'with': 0.1, 'without': 0.14, 'low': low, 'high': high, 'longer': longer})
    prep = [{'id': 1, 'name': 'A', 'state': 'compare'}, {'id': 2, 'name': 'B', 'state': 'compare' if other else 'usual'}]
    # The first doesn't count: only one of them had been used by then.
    shots = [{**_ran(days=200 - i), 'prep': ['1', '2'][i % 2]} for i in range(2 * n + 1)]
    out = route._comparison(shots, PROFILES, prep)
    assert out['said'] == said and out['rows'] == [('A', n, 0.1), ('B' if other else 'Without it', n, 0.14)]


@pytest.mark.parametrize('form', [{'name': 'wdt'}, {'name': ' '}, {'name': 'New', 'state': 'always'},
                                  {'id': '9', 'state': 'off'}, {'id': '1', 'state': 'gone'}])
def test_prep_with_a_typo_is_refused(admin, log, form):
    _prep_list(admin, ('WDT', 'usual'))
    assert admin.post('/espresso/prep', data=form).status_code == 400
    assert log.rows('SELECT id, name, state FROM espresso_prep') == [{'id': 1, 'name': 'WDT', 'state': 'usual'}]


def test_a_shot_with_prep_that_isnt_listed_is_refused(admin, log):
    _prep_list(admin, ('WDT', 'usual'))
    for used in (['2'], ['x']):
        assert admin.post('/espresso/log', data={**FORM, 'prep_asked': '1', 'prep': used}).status_code == 400
    assert len(log.shots()) == 1


def test_a_re_zero_isnt_taken_while_the_latest_shot_is_logged_after_it(admin, log):
    # A shot's time can be typed a little ahead, and a re-zero only counts
    # after the latest shot, so it would be lost without a word.
    ahead = (route._now() + timedelta(minutes=5)).isoformat(timespec='minutes')
    admin.post('/espresso/log', data={**FORM, 'pulled_at': ahead})
    assert _rezero(admin).status_code == 400
    assert _rezeros(log) == []


@pytest.mark.parametrize('was, now, moved', [('13', '8.5', 4.5), ('48', '50', -2), ('', '', None)])
def test_a_re_zero_keeps_how_far_the_numbers_moved_and_the_next_grind_moves_with_them(admin, log, was, now, moved):
    before = _suggested(_page(admin, '/espresso'))['safe']['grind']
    assert _rezero(admin, moved_from=was, moved_to=now).status_code == 302
    assert _rezeros(log)[0]['moved'] == moved
    after = _suggested(_page(admin, '/espresso'))['safe']['grind']
    assert abs(before - after - (moved or 0)) <= 1.5


@pytest.mark.parametrize('form', [{'moved_from': '13'}, {'moved_to': '0'}, {'moved_from': '51', 'moved_to': '1'},
                                  {'moved_from': 'x', 'moved_to': '1'}, {'moved_from': '3', 'moved_to': '-1'},
                                  {'day': '2026-12-01'}])
def test_a_re_zero_with_a_typo_or_for_another_day_is_refused(admin, log, form):
    assert _rezero(admin, **form).status_code == 400
    assert _rezeros(log) == []


@pytest.fixture
def backflush(log):
    log.conn.execute("INSERT INTO espresso_upkeep_kinds (id, name, every_days) VALUES (2, 'Backflush', 7)")
    return log


def _done(db):
    return db.rows('SELECT kind_id, done_at, moved, notes FROM espresso_upkeep ORDER BY id')


def test_upkeep_is_logged_today_or_on_another_day_once(admin, backflush):
    today = route.pacific_today()
    earlier = today - timedelta(days=3)
    for day, notes in (('', ''), (today.isoformat(), 'again'), (earlier.isoformat(), 'late'), (earlier.isoformat(), '')):
        assert admin.post('/espresso/upkeep', data={'kind_id': '2', 'day': day, 'notes': notes}).status_code == 302
    now, late = _done(backflush)
    assert abs(now['done_at'] - route._now()) < timedelta(minutes=1) and now['notes'] == 'again'
    assert late['done_at'] == datetime(earlier.year, earlier.month, earlier.day, 12) and late['notes'] == 'late'
    # It says nothing about the grind numbers.
    admin.post('/espresso/log', data={**FORM, 'pulled_at': ''})
    assert backflush.shots()[-1]['grind_era'] == 2
    for form in ({'kind_id': '2', 'day': (today + timedelta(days=1)).isoformat()}, {'kind_id': '2', 'day': 'x'}, {'kind_id': '9'}, {}):
        assert admin.post('/espresso/upkeep', data=form).status_code == 400
    admin.post('/espresso/upkeep', data={'id': '1', 'delete': '1'})
    assert _done(backflush) == [late]


def test_due_upkeep_shows_under_the_shot_form_until_its_done(admin, backflush):
    # Never done, nothing says since when, so it isn't due.
    assert 'Due:' not in _page(admin, '/espresso')
    week = (route.pacific_today() - timedelta(days=7)).isoformat()
    admin.post('/espresso/upkeep', data={'kind_id': '2', 'day': week})
    page = _page(admin, '/espresso')
    assert re.search(r'<a href="/espresso/setup#upkeep"[^>]*>Due: Backflush</a>', page)
    assert page.index('</form>') < page.index('Due:') < page.index('This bag so far')
    assert '>Due</strong>' in _page(admin, '/espresso/setup')
    admin.post('/espresso/upkeep', data={'kind_id': '2'})
    for path in ('/espresso', '/espresso/setup'):
        assert 'Due:' not in _page(admin, path) and '>Due</strong>' not in _page(admin, path)


def _kinds(db):
    return [tuple(k.values()) for k in db.rows('SELECT name, every_days, every_shots, rezero, active FROM espresso_upkeep_kinds ORDER BY id')]


def test_a_kind_of_upkeep_is_added_changed_and_turned_off(admin, backflush):
    first = ('Grinder re-zero', None, None, 1, 1)
    assert admin.post('/espresso/upkeep_kind', data={'name': 'Descale', 'every_shots': '200', 'rezero': '1'}).status_code == 302
    assert _kinds(backflush) == [first, ('Backflush', 7, None, 0, 1), ('Descale', None, 200, 0, 1)]
    admin.post('/espresso/upkeep', data={'kind_id': '2', 'day': '2026-12-01'})
    assert '>Due</strong>' in _page(admin, '/espresso/setup')
    # Off, it's not due and not on the list, and what was done is kept.
    form = {'id': '2', 'name': 'Water backflush', 'every_days': '9', 'every_shots': '30', 'rezero': '1'}
    assert admin.post('/espresso/upkeep_kind', data=form).status_code == 302
    assert _kinds(backflush)[1] == ('Water backflush', 9, 30, 0, 0)
    page = _page(admin, '/espresso/setup')
    assert '>Due</strong>' not in page and '<strong>Water backflush</strong>, Dec 1' in page
    assert admin.post('/espresso/upkeep_kind', data={**form, 'active': '1'}).status_code == 302
    # The re-zero can have an interval, and stays what it is.
    assert admin.post('/espresso/upkeep_kind', data={'id': '1', 'name': 'Re-zero', 'every_days': '90', 'active': '1'}).status_code == 302
    assert _kinds(backflush)[:2] == [('Re-zero', 90, None, 1, 1), ('Water backflush', 9, 30, 0, 1)]


@pytest.mark.parametrize('form', [{'name': ' '}, {'name': 'BACKFLUSH'}, {'name': 'New', 'every_days': '0'}, {'name': 'New', 'every_days': '1000'},
                                  {'name': 'New', 'every_shots': 'x'}, {'name': 'New', 'every_shots': '10000'},
                                  {'id': '1', 'name': 'Backflush', 'active': '1'}, {'id': '1', 'name': 'Re-zero'}, {'id': '9', 'name': 'New'}])
def test_a_kind_of_upkeep_with_a_typo_is_refused(admin, backflush, form):
    before = _kinds(backflush)
    assert admin.post('/espresso/upkeep_kind', data=form).status_code == 400
    assert _kinds(backflush) == before


def test_the_taste_chart_marks_upkeep_between_the_shots_around_it(admin, backflush):
    for day in (4, 6):
        admin.post('/espresso/log', data={**FORM, 'form_id': f'form{day}', 'pulled_at': f'2026-12-0{day}T08:30'})
    # Before the first shot, twice in one gap, and after the last.
    for day in ('01', '02', '03', '09'):
        admin.post('/espresso/upkeep', data={'kind_id': '2', 'day': f'2026-12-{day}'})
    # An older re-zero can have a shot's own time: it was done before it.
    backflush.conn.execute("INSERT INTO espresso_upkeep (kind_id, done_at) VALUES (1, '2026-12-06 08:30:00')")
    page = _page(admin, '/espresso/history')
    marks = re.findall(r'<svg x="([\d.]+)%"[^>]*>\s*<path d="M0 3l5 8h-10z" class="mark" data-tip="([^"]*)"', page)
    assert [tip for _, tip in marks] == ['Dec 2: Backflush. Dec 3: Backflush', 'Dec 6: Grinder re-zero']
    dots = [float(x) for x in re.findall(r'<circle cx="([\d.]+)%"[^>]*class="dot', page)[:3]]
    assert dots[0] < float(marks[0][0]) < dots[1] < float(marks[1][0]) < dots[2]


def test_the_taste_chart_starts_again_for_another_roast_of_the_same_coffee():
    bags = {1: {'roast': 'Light'}, 2: {'roast': 'Light'}, 3: {'roast': 'Dark'}}
    shots = [{**_shot(bag_id=bag, title='Roaster Beans', name='Beans'), 'id': i} for i, bag in enumerate((1, 1, 2, 3, 3))]
    coffees = route._taste_chart(shots, [], bags)['coffees']
    assert [(c['roast'], c['from'], c['to']) for c in coffees] == [('Light', 0, 2), ('Dark', 3, 4)]


def test_the_log_knows_which_suggestion_was_pulled(admin, log):
    page = admin.get('/espresso').get_data(as_text=True)
    shown = html.unescape(re.search(r"id=\"esp-suggestions\" value='([^']*)'", page).group(1))
    picks = json.loads(shown)
    assert picks['next'] != picks['safe']
    tries = [('next', {}), ('safe', {}), ('next', {'grind': picks['next']['grind'] + 5})]
    for i, (name, extra) in enumerate(tries):
        form = {**FORM, **picks[name], **extra, 'form_id': f'form{i}', 'suggestions': shown}
        assert admin.post('/espresso/log', data=form).status_code == 302
    # Junk there isn't worth losing the shot over.
    for i, junk in enumerate(('{', '[]', '{"next": 3}', '{"next": {"grind": "x"}}')):
        assert admin.post('/espresso/log', data={**FORM, 'form_id': f'junk{i}',
                                                 'suggestions': junk}).status_code == 302
    assert [s['pick'] for s in log.shots()] == [None, 'next', 'safe', '', '', '', '', '']
    # What each was shown is kept, so the rule can change and every shot be
    # labelled again. Junk keeps nothing.
    kept = [json.loads(s['shown']) if s['shown'] else None for s in log.shots()]
    assert kept[1:4] == [picks] * 3 and kept[4:] == [None] * 4 and kept[0] is None
    assert all(esp.followed(shot, kept[1][name]) for shot, name in zip(log.shots()[1:3], ('next', 'safe')))


@pytest.fixture
def sam(log):
    """Someone else's shot in the log, too."""
    log.conn.execute("""
        INSERT INTO espresso_shots (id, pulled_at, bag_id, profile_id, grind, grind_era, dose_g, out_g, temp_f, taster, taste)
        VALUES (2, '2026-12-01 08:00:00', 1, 2, 14, 2, 18, 30, 198, 'Sam', 9)""")
    return log


def _page(admin, path):
    resp = admin.get(path)
    assert resp.status_code == 200, path
    return resp.get_data(as_text=True)


def _suggested(page):
    return json.loads(html.unescape(re.search(r"id=\"esp-suggestions\" value='([^']*)'", page).group(1)))


def test_what_a_shot_should_taste_like_is_said_only_once_its_scored(admin, log):
    # Seen before then, he'd score what it said and not the cup. (How long it
    # should take is said beside the timer: James, 2026-12-28.)
    page = _page(admin, '/espresso')
    said = re.sub(r'<script.*?</script>|<[^>]*>', ' ', page, flags=re.S)
    assert not re.search(r'expect', said, re.I)
    shown = _suggested(page)
    form = {**FORM, **{k: shown['next'][k] for k in esp.SETTINGS}, 'suggestions': json.dumps(shown)}
    saved = _page(admin, admin.post('/espresso/log', data=form).headers['Location'])
    assert f"Expected about {shown['next']['expect']:.1f}. Took 34 s, {shown['next']['seconds']} expected." in saved
    # Changed later, it still says so, until it's no longer what was suggested.
    note = {**form, 'id': '2', 'notes': 'late', 'pulled_at': ''}
    for change, said in (({}, True), ({'grind': shown['next']['grind'] + 5}, False)):
        admin.post('/espresso/log', data={**note, **change})
        assert ('Expected about' in _page(admin, '/espresso?bag=1&shot=2')) == said
    # A shot on his own settings had nothing expected of it.
    own = {**form, 'grind': shown['next']['grind'] + 5, 'form_id': 'own'}
    assert 'expected.' not in _page(admin, admin.post('/espresso/log', data=own).headers['Location'])


def test_the_page_says_to_stop_before_the_target_and_the_log_keeps_where(admin, log):
    shown = _suggested(_page(admin, '/espresso'))
    for pick in ('next', 'safe'):
        assert shown[pick]['stop_g'] == shown[pick]['out_g'] - 1.5     # 1.6 g to the half gram
    form = {**FORM, **{k: shown['next'][k] for k in esp.SETTINGS}, 'suggestions': json.dumps(shown)}
    admin.post('/espresso/log', data=form)
    # A page left open from before it said so, or one sending junk there.
    old = {name: {k: shown[name][k] for k in esp.SETTINGS} for name in ('next', 'safe')}
    admin.post('/espresso/log', data={**form, 'form_id': 'old', 'suggestions': json.dumps(old)})
    junk = {**shown, 'next': {**shown['next'], 'stop_g': 'soon'}}
    admin.post('/espresso/log', data={**form, 'form_id': 'junk', 'suggestions': json.dumps(junk)})
    kept = [json.loads(s['shown'])['next'].get('stop_g') if s['shown'] else None for s in log.shots()]
    assert kept == [None, shown['next']['stop_g'], None, None] and [s['pick'] for s in log.shots()] == [None, 'next', 'next', '']


def test_a_shot_is_james_unless_it_says_otherwise(admin, sam):
    for i, extra in enumerate(({}, {'taster': 'Sam'}, {'taster': 'James'})):
        assert admin.post('/espresso/log', data={**FORM, 'form_id': f'form{i}', **extra}).status_code == 302
    assert [s['taster'] for s in sam.shots()] == ['James', 'Sam', 'James', 'Sam', 'James']
    # One put down to the wrong taster can be changed.
    assert 'name="taster" value="Sam" checked' in _page(admin, '/espresso?edit=4')
    assert admin.post('/espresso/log', data={**FORM, 'id': '4', 'taster': 'James'}).status_code == 302
    assert sam.shots()[3]['taster'] == 'James'


def test_each_taster_has_their_own_pages(admin, sam):
    james, theirs = _page(admin, '/espresso'), _page(admin, '/espresso?who=Sam')
    assert _suggested(james)['next'] != _suggested(theirs)['next']
    # Whose suggestion it is stays with the form, so it's who a shot is saved for.
    assert 'name="taster" value="James" checked' in james and 'name="taster" value="Sam" checked' in theirs
    tiles = [re.findall(r'esp-tile-value">([^<]*)<', _page(admin, f'/espresso/history?who={who}'))[1]
             for who in ('James', 'Sam')]
    assert tiles == ['6.0', '9.0']


def _best(page, tab):
    """A Best coffee list on History: each row's (classes past its first, score, name, facts..., how many shots)."""
    panel = re.search(rf'id="esp-by-{tab}".*?</table>', page, re.S).group(0)
    return [(classes.strip(), *re.findall(r'>\s*([^<>]*[^<>\s])\s*<', row))
            for classes, row in re.findall(r'<tr class="esp-row-best([^"]*)"(>.*?</tr>)', panel, re.S)]


def test_history_ranks_roasters_and_coffees_as_well_as_bags(admin, db, monkeypatch):
    # James asked, to see which roasters and coffees are worth buying again
    # (2026-12-15). Two bags of one coffee, its roaster spelled two ways.
    db.conn.executescript("""
        INSERT INTO espresso_profiles (id, version, letter, label, t1, p1, active) VALUES (1, 'A1', 'A', 'Flat', 30, 9, 1);
        INSERT INTO espresso_bags (id, roaster, name, roast, opened) VALUES
            (1, 'Onyx', 'Geometry', 'Medium', '2026-11-01'), (2, 'onyx', 'Geometry', 'Light', '2026-12-01'),
            (3, 'Onyx', 'Southern', 'Dark', '2026-11-15'), (4, 'Other', 'Blend', 'Medium', '2026-11-20');
    """)
    tastes = [(1, 6), (1, 7), (2, 9), (2, 8), (2, 9), (2, 9), (3, 5), (4, 8), (4, 8), (4, 8), (4, 8), (4, 9)]
    shots = [(i, f'2026-12-{i:02d} 08:00:00', bag, taste, 'James', 0) for i, (bag, taste) in enumerate(tastes, 1)]
    shots += [(20, '2026-12-14 08:00:00', 3, 10, 'Sam', 0),        # someone else's taste
              (21, '2026-12-14 09:00:00', 4, 1, 'James', 1),       # a bad shot
              (22, '2026-12-14 10:00:00', 4, None, 'James', 0)]    # not tasted
    db.conn.executemany(
        'INSERT INTO espresso_shots (id, pulled_at, bag_id, profile_id, grind, grind_era, dose_g, out_g, temp_f,'
        ' taste, taster, bad) VALUES (?, ?, ?, 1, 13, 1, 18, 38, 200, ?, ?, ?)', shots)
    monkeypatch.setattr(route, 'BEST_SHOWN', 2)
    monkeypatch.setattr(route, 'pacific_today', lambda: date(2026, 12, 26))   # so its dates need no year
    page = _page(admin, '/espresso/history')
    # Best average first, over each scored shot; named and dated by the
    # newest bag; under FEW_SHOTS greyed.
    assert _best(page, 'roaster') == [
        ('', '8.2', 'Other', 'best 9, 1 bag, opened Nov 20', '8.2', '9', '1', 'Nov 20', '5 shots'),
        ('', '7.6', 'onyx', 'best 9, 3 bags, opened Dec 1', '7.6', '9', '3', 'Dec 1', '7 shots')]
    # Coffees go by their fair score, with its likely range.
    coffees = _best(page, 'coffee')
    assert [(row[0], *row[2:]) for row in coffees] == [
        ('', 'Other Blend', 'Average 8.2, best 9, 1 bag, opened Nov 20', '8.2', '9', '1', 'Nov 20', '5 shots'),
        ('', 'onyx Geometry', 'Average 8.0, best 9, 2 bags, opened Dec 1', '8.0', '9', '2', 'Dec 1', '6 shots'),
        ('more few', 'Onyx Southern', 'Average 5.0, best 5, 1 bag, opened Nov 15', '5.0', '5', '1', 'Nov 15', '1 shot')]
    fair = [row[1] for row in coffees]
    assert fair == sorted(fair, reverse=True) and page.count('aria-label="Likely between') == len(coffees)
    assert [row[1:] for row in _best(page, 'bag')][:2] == [
        ('8.8', 'onyx Geometry', 'best 9, opened Dec 1', '8.8', '9', 'Dec 1', '4 shots'),
        ('8.2', 'Other Blend', 'best 9, opened Nov 20', '8.2', '9', 'Nov 20', '5 shots')]
    assert [row[2] for row in _best(page, 'bag')][2:] == ['Onyx Geometry', 'Onyx Southern']
    # Past BEST_SHOWN rows wait for Show all; the roasters all fit.
    assert page.count('data-more="Show all') == 2 and 'Show all 4' in page and 'Show all 3' in page
    # Each taster's own.
    assert _best(_page(admin, '/espresso/history?who=Sam'), 'roaster') == [
        ('few', '10.0', 'Onyx', 'best 10, 1 bag, opened Nov 15', '10.0', '10', '1', 'Nov 15', '1 shot')]


def test_history_is_as_it_was_with_no_fair_scores_to_give(admin, log):
    assert 'aria-label="Likely between' in _page(admin, '/espresso/history')
    # None with no profile on, nor with nothing scored.
    log.conn.execute('UPDATE espresso_profiles SET active = 0')
    page = _page(admin, '/espresso/history')
    assert 'aria-label="Likely between' not in page and _best(page, 'coffee')[0][1] == '6.0'
    log.conn.executescript('UPDATE espresso_profiles SET active = 1; UPDATE espresso_shots SET taste = NULL')
    assert 'aria-label="Likely between' not in _page(admin, '/espresso/history')


def _flavor(name, coffees, score=5.0):
    return {'name': name, 'score': score, 'doubt': 0.3, 'coffees': [(f'{name} {i}', score, 6) for i in range(coffees)]}


def test_a_flavor_is_drawn_once_it_has_enough_coffees_and_another_beside_it():
    flavors = [_flavor('Sweet', 5), _flavor('Both', 2), _flavor('Fruity', 3, 4.0)]
    names = {bean: bean.title() for f in flavors for bean, _average, _n in f['coffees']}
    chart = route._flavor_chart(flavors, names)
    assert [(c['name'], len(c['dots'])) for c in chart['columns']] == [('Sweet', 5), ('Fruity', 3)]
    assert chart['columns'][0]['said']['tip'] == 'Sweet: 5.0, likely between 4.4 and 5.6'
    # Coffees that scored the same are all to be seen, none over another.
    assert len({(d['x'], d['y']) for d in chart['columns'][0]['dots']}) == 5
    for too_few in (flavors[:2], flavors[1:], []):
        assert route._flavor_chart(too_few, names) is None


def test_the_profiles_drawn_are_the_most_pulled_with_enough_shots():
    def pulled(counts):
        return [_shot(profile_id=p) for p, n in counts.items() for _ in range(n)]
    profiles = [{'id': i} for i in range(1, 9)]
    few = route.FEW_SHOTS
    assert route._profiles_beside(pulled({1: few, 2: few - 1}), profiles) == [1]
    # Five fit, in the order of their names; the least pulled is left out.
    assert route._profiles_beside(pulled({8: 12, 7: 11, 1: 10, 6: 9, 3: 8, 2: 7}), profiles) == [1, 3, 6, 7, 8]
    # A shot nobody tasted, or a bad one, doesn't help one get there.
    others = [_shot(profile_id=2, taste=None)] * 9 + [_shot(profile_id=2, bad=1)] * 9
    assert route._profiles_beside(others + pulled({1: few}), profiles) == [1]


def test_a_temperature_or_dose_used_once_has_its_own_place_on_its_chart():
    # Drawn on the edge with the rest, 204 looked like 199.9 (James, 2026-12-28).
    shots = [_ran(id=i, days=100 - i) for i in range(98)] + [_ran(id=98, temp_f=204, dose_g=16.1), _ran(id=99, temp_f=201.9, dose_g=19.3)]
    for knob in ('temp_f', 'dose_g'):
        chart = route._knob_chart(shots, knob)
        places = {d['x'] for d in chart['dots']}
        assert len(places) == 3 and {0, 100} <= places
    assert route._knob_chart(shots, 'temp_f')['xs'][-1] == '204.0'


def test_profiles_are_drawn_beside_each_other_with_or_without_a_likely_score(admin, log):
    for i in range(2 * route.FEW_SHOTS):
        form = {**FORM, 'profile_id': str(2 + i % 2), 'taste': str(5 + i % 3), 'form_id': f'form{i}'}
        assert admin.post('/espresso/log', data=form).status_code == 302
    page = _page(admin, '/espresso/history')
    assert re.search(r'A2: \d\.\d, likely between \d\.\d and \d', page) and 'Roaster Beans: 5.8 average, 5 shots' in page
    # One that's off has a score to expect like the others, with any on.
    log.conn.execute('UPDATE espresso_profiles SET active = 0 WHERE id = 2')
    assert re.search(r'A2: \d\.\d, likely between', _page(admin, '/espresso/history'))
    # With no profile on there's no telling what each should score: dots alone.
    log.conn.execute('UPDATE espresso_profiles SET active = 0')
    page = _page(admin, '/espresso/history')
    assert 'likely between' not in page and 'Roaster Beans: 5.8 average, 5 shots' in page


def test_someone_elses_suggestion_doesnt_count_as_followed_or_not(admin, sam):
    shown = _suggested(_page(admin, '/espresso'))
    form = {**FORM, **shown['next'], 'suggestions': json.dumps(shown)}
    for i, taster in enumerate(('James', 'Sam')):
        admin.post('/espresso/log', data={**form, 'form_id': f'form{i}', 'taster': taster})
    assert [s['pick'] for s in sam.shots()[2:]] == ['next', None]


def test_changing_a_shot_keeps_what_the_form_doesnt_ask(admin, log):
    _rezero(admin)
    admin.post('/espresso/log', data={**FORM, 'pulled_at': ''})
    before = log.shots()[-1]
    assert before['grind_era'] == 3
    form = {**FORM, 'id': before['id'], 'taste': '3', 'bad': '1', 'notes': 'gushed', 'pulled_at': '', 'form_id': 'another'}
    assert admin.post('/espresso/log', data=form).status_code == 302
    assert log.shots()[-1] == {**before, 'taste': 3, 'bad': 1, 'notes': 'gushed'}
    assert len(log.shots()) == 2


def test_a_shot_opened_from_history_goes_back_there(admin, sam):
    # Sam's shot, from Sam's list: saved, cancelled or deleted, the same list.
    shot = next(s for s in sam.shots() if s['taster'] == 'Sam')
    assert f'/espresso?edit={shot["id"]}&amp;from=history' in _page(admin, '/espresso/history?who=Sam')
    page = _page(admin, f'/espresso?edit={shot["id"]}&from=history')
    assert re.search(r'<a href="/espresso/history\?who=Sam#shots"[^>]*>Cancel</a>', page)
    assert page.count('name="from" value="history"') == 2   # the form to save, and the one to delete
    form = {**FORM, 'id': shot['id'], 'taster': 'Sam', 'from': 'history', 'form_id': 'another'}
    assert admin.post('/espresso/log', data=form).location == '/espresso/history?who=Sam&saved=Saved.#shots'
    assert admin.post('/espresso/delete', data=form).location == '/espresso/history?who=Sam&saved=Deleted.#shots'
    # From the Log page, back to it.
    assert 'name="from"' not in _page(admin, '/espresso?edit=1')


def test_a_finished_bag_with_no_opened_date_doesnt_break_setup(admin, log):
    # The form allows it: a finished bag given a frozen date, and Opened cleared.
    log.conn.execute("UPDATE espresso_bags SET opened = NULL, frozen = '2026-11-01', finished = '2026-12-01'")
    for path in ('/espresso/setup', '/espresso/history'):
        _page(admin, path)


def test_deleting_a_shot(admin, log):
    admin.post('/espresso/log', data=FORM)
    assert admin.post('/espresso/delete', data={'id': '1'}).status_code == 302
    assert [s['id'] for s in log.shots()] == [2]
    admin.post('/espresso/delete', data={})
    assert len(log.shots()) == 1


NEW_BAG = {'roaster': 'Roaster', 'name': 'New one', 'roast': 'Dark', 'opened': '2026-12-09', 'size_g': '340'}


def _bags(db):
    return {b['id']: b for b in db.rows('SELECT * FROM espresso_bags')}


def test_opening_a_bag_finishes_the_ones_ticked_and_starts_on_it(admin, log):
    resp = admin.post('/espresso/bag', data={**NEW_BAG, 'finish': '1'})
    assert resp.headers['Location'].startswith('/espresso?bag=2')
    bags = _bags(log)
    assert bags[1]['finished'] == date(2026, 12, 9) and bags[2]['finished'] is None
    assert (bags[2]['name'], bags[2]['roast'], bags[2]['size_g']) == ('New one', 'Dark', 340)
    page = admin.get(resp.headers['Location']).get_data(as_text=True)
    assert 'id="esp-suggestions"' in page   # it has something to suggest already


def test_a_bag_that_wont_save_changes_nothing(admin, log):
    log.fail = 'INSERT INTO espresso_bags'
    assert admin.post('/espresso/bag', data={**NEW_BAG, 'finish': '1'}).status_code == 500
    log.fail = None
    assert _bags(log)[1]['finished'] is None
    # And the next save isn't caught up in it.
    assert admin.post('/espresso/log', data=FORM).status_code == 302 and len(log.shots()) == 2


@pytest.mark.parametrize('changes', [{'roaster': ' '}, {'name': ''}, {'roast': 'Burnt'}, {'roast': ''}, {'opened': ''},
                                     {'opened': '12/9/2026'}, {'roast_date': '2026-02-30'}, {'size_g': 'big'},
                                     {'finish': 'x'}, {'id': '99'}, {'green_g': 'some'}, {'green_g': '300'},
                                     {'first_crack': '8.30'}, {'first_crack': '8:75'}, {'roast_time': '830'},
                                     {'first_crack': '9:00', 'roast_time': '8:59'},
                                     # Out of the freezer, but never in it; out before in; open but never out;
                                     # opened (2026-12-09) while still sealed in the freezer.
                                     {'thawed': '2026-12-01'}, {'frozen': '2026-12-05', 'thawed': '2026-12-01'},
                                     {'frozen': '2026-12-01'}, {'frozen': 'cold'},
                                     {'frozen': '2026-12-01', 'thawed': '2026-12-10'},
                                     {'id': '1', 'opening': '1', 'opened': ''}])
def test_a_bag_with_a_typo_is_refused(admin, log, changes):
    before = _bags(log)
    assert admin.post('/espresso/bag', data={**NEW_BAG, **changes}).status_code == 400
    assert _bags(log) == before


def test_a_bag_can_wait_in_the_freezer_then_be_opened(admin, log):
    # Put in sealed: the form sends no opened date.
    sealed = {k: v for k, v in NEW_BAG.items() if k != 'opened'}
    resp = admin.post('/espresso/bag', data={**sealed, 'roast_date': '2026-11-18', 'frozen': '2026-11-20', 'finish': '1'})
    assert resp.status_code == 302 and resp.headers['Location'].startswith('/espresso/setup')
    bags = _bags(log)
    assert bags[1]['finished'] is None   # the bag in use goes on
    assert (bags[2]['frozen'], bags[2]['thawed'], bags[2]['opened']) == (date(2026, 11, 20), None, None)
    for path in GETS + ['/espresso?bag=2', '/espresso/setup?edit=2', '/espresso/setup?open=2']:
        assert admin.get(path).status_code == 200, path
    # It isn't a bag to pull from until it's opened.
    assert 'bag=2' not in _page(admin, '/espresso') and 'bag=2' not in _page(admin, '/espresso?bag=2')
    assert admin.post('/espresso/log', data={**FORM, 'bag_id': '2'}).status_code == 400
    setup = _page(admin, '/espresso/setup')
    assert 'id="thawing"' not in setup and setup.index('?open=2') > setup.index('id="freezer"')
    # Taken out, it moves to Out of the freezer; then opened from there, it takes over.
    resp = admin.post('/espresso/bag_thaw', data={'id': '2'})
    assert resp.headers['Location'].endswith('#thawing')
    assert _bags(log)[2]['thawed'] == route.pacific_today()
    setup = _page(admin, '/espresso/setup')
    assert 'id="freezer"' not in setup and setup.index('?open=2') > setup.index('id="thawing"')
    opening = {**NEW_BAG, 'id': '2', 'opening': '1', 'roast_date': '2026-11-18', 'frozen': '2026-11-20',
               'thawed': '2026-12-08', 'opened': '2026-12-09', 'finish': '1'}
    resp = admin.post('/espresso/bag', data=opening)
    assert resp.headers['Location'].startswith('/espresso?bag=2')
    bags = _bags(log)
    assert bags[1]['finished'] == date(2026, 12, 9) and bags[2]['opened'] == date(2026, 12, 9)
    assert admin.post('/espresso/log', data={**FORM, 'bag_id': '2'}).status_code == 302
    # Changing it later finishes nothing.
    admin.post('/espresso/bag_finish', data={'id': '1', 'reopen': '1'})
    admin.post('/espresso/bag', data={**opening, 'opening': '', 'name': 'Renamed'})
    assert _bags(log)[1]['finished'] is None and _bags(log)[2]['name'] == 'Renamed'


def test_taking_a_bag_out_of_the_freezer_keeps_its_dates_in_order(admin, log):
    sealed = {k: v for k, v in NEW_BAG.items() if k != 'opened'}
    soon = route.pacific_today() + timedelta(days=3)
    admin.post('/espresso/bag', data={**sealed, 'frozen': soon.isoformat()})
    # Its frozen date was typed wrong: it can't come out before it went in.
    assert admin.post('/espresso/bag_thaw', data={'id': '2'}).status_code == 400
    assert _bags(log)[2]['thawed'] is None
    # Out already: tapping Take out again keeps the day it came out.
    admin.post('/espresso/bag', data={**sealed, 'id': '2', 'frozen': '2026-11-20', 'thawed': '2026-12-01'})
    assert admin.post('/espresso/bag_thaw', data={'id': '2'}).status_code == 302
    assert _bags(log)[2]['thawed'] == date(2026, 12, 1)


def test_what_a_label_says_is_kept_as_it_says_it(admin, log):
    said = {'origin': 'Ethiopia, Guji', 'process': 'Anaerobic natural, 72 h', 'variety': '74110 & 74112',
            'altitude': '1,900-2,100 masl', 'roast_label': 'Omni'}
    admin.post('/espresso/bag', data={**NEW_BAG, **said})
    assert {k: _bags(log)[2][k] for k in said} == said
    # Shown with the bag, and offered when the next label is typed in.
    page = _page(admin, '/espresso/setup')
    assert 'Ethiopia, Guji, Anaerobic natural, 72 h' in page and '<option value="Anaerobic natural, 72 h">' in page
    # A bag that says none of it is fine too.
    assert admin.post('/espresso/bag', data={**NEW_BAG, 'name': 'Plain'}).status_code == 302
    assert all(_bags(log)[3][k] == '' for k in said)


def test_a_home_roasts_numbers_are_saved_and_worked_out(admin, log):
    roast = {**NEW_BAG, 'roaster': 'Self', 'size_g': '88', 'green_g': '103', 'first_crack': '8:05',
             'roast_time': '10:05', 'roast_notes': 'fan 5', 'general_notes': 'from New York'}
    assert admin.post('/espresso/bag', data=roast).status_code == 302
    saved = {k: _bags(log)[2][k] for k in ('size_g', 'green_g', 'first_crack_s', 'roast_s', 'roast_notes', 'general_notes')}
    assert saved == {'size_g': 88, 'green_g': 103, 'first_crack_s': 485, 'roast_s': 605, 'roast_notes': 'fan 5',
                     'general_notes': 'from New York'}
    assert admin.post('/espresso/log', data={**FORM, 'bag_id': '2'}).status_code == 302
    for path in ('/espresso/setup', '/espresso/history'):
        page = _page(admin, path)
        assert '14.6%' in page and '20%' in page, path
    # The form to change it has them as they were typed, so saving that keeps them.
    page = _page(admin, '/espresso/setup?edit=2')
    for typed in ('103', '8:05', '10:05', 'fan 5', 'from New York'):
        assert f'value="{typed}"' in page
    # A bought bag has none of it, and needs none.
    assert admin.post('/espresso/bag', data=NEW_BAG).status_code == 302
    assert (_bags(log)[3]['green_g'], _bags(log)[3]['roast_s'], _bags(log)[3]['roast_date']) == (None, None, None)


def test_changing_finishing_and_reopening_a_bag(admin, log):
    admin.post('/espresso/bag', data={**NEW_BAG, 'id': '1', 'name': 'Renamed'})
    assert _bags(log)[1]['name'] == 'Renamed' and len(_bags(log)) == 1
    admin.post('/espresso/bag_finish', data={'id': '1'})
    assert _bags(log)[1]['finished'] == route.pacific_today()
    assert admin.get('/espresso').status_code == 200   # no bag open
    admin.post('/espresso/bag_finish', data={'id': '1', 'reopen': '1'})
    assert _bags(log)[1]['finished'] is None


def _on(db):
    return [p['version'] for p in db.rows('SELECT version FROM espresso_profiles WHERE active = 1 ORDER BY version')]


def test_a_new_profile_version_replaces_the_one_on_its_letter(admin, log):
    resp = admin.post('/espresso/profile', data={'letter': 'A', 'label': 'Longer', 't1': '40', 'p1': '9'})
    assert resp.status_code == 302
    assert _on(log) == ['A3', 'B1']
    for junk in ({'letter': 'Z', 't1': '1', 'p1': '1'}, {'letter': 'A'}, {'letter': 'A', 't1': 'x', 'p1': '9'}):
        assert admin.post('/espresso/profile', data=junk).status_code == 400
    assert _on(log) == ['A3', 'B1']


def test_a_profile_ending_at_0_bar_is_saved_with_a_warning(admin, log):
    assert 'the pump drops off at 30 s' not in _page(admin, '/espresso/setup')
    form = {'letter': 'D', 'label': 'Pre then 9', 't1': '5', 'p1': '3', 't2': '25', 'p2': '9', 't3': '5', 'p3': '0'}
    assert admin.post('/espresso/profile', data=form).status_code == 302
    assert 'the pump drops off at 30 s' in _page(admin, '/espresso/setup')


def test_setup_offers_a_profile_to_try_until_its_programmed(admin, log):
    assert 'id="try"' not in _page(admin, '/espresso/setup')
    for i in range(esp.FAIR_TRY):
        form = {**FORM, 'form_id': f'form{i}', 'profile_id': '3', 'pulled_at': f'2026-12-03T08:{i + 10}'}
        assert admin.post('/espresso/log', data=form).status_code == 302
    page = _page(admin, '/espresso/setup')
    assert 'id="try"' in page and '1 to try' in page
    assert 'id="try"' not in _page(admin, '/espresso')   # not where every shot is logged
    # Each is one tap into the form, and saves as it is.
    curves = [json.loads(html.unescape(c)) for c in re.findall(r"data-curve='([^']*)'", page)]
    assert len(curves) == len(esp.KNOWN_CURVES)
    first = curves[0]
    steps = {f'{k}{i}': str(v) for i, step in enumerate(first['steps'], 1) for k, v in zip('tp', step)}
    assert admin.post('/espresso/profile', data={'letter': first['letter'], 'label': first['label'], **steps}).status_code == 302
    page = _page(admin, '/espresso/setup')
    assert first['label'] in page and 'id="try"' not in page and "data-curve='" not in page


def test_one_profile_is_on_for_each_letter(admin, log):
    admin.post('/espresso/profile_active', data={'id': '1', 'on': '1'})
    assert _on(log) == ['A1', 'B1']
    admin.post('/espresso/profile_active', data={'id': '1'})
    assert _on(log) == ['B1']
    assert admin.post('/espresso/profile_active', data={'id': '99', 'on': '1'}).status_code == 400
    # Its shots keep it, and so does the form that changes one.
    admin.post('/espresso/profile_active', data={'id': '3'})
    for path in GETS + ['/espresso?edit=1']:
        assert admin.get(path).status_code == 200, path


def test_what_is_typed_in_is_never_run_as_html(admin, log):
    typed = {field: f'"><script>alert("{field}")</script>' for field in ('roaster', 'name', 'bag notes', 'roast notes', 'general notes',
                                                                         'label', 'shot notes', 'saved')}
    for path, data in (
            ('/espresso/bag', {**NEW_BAG, 'id': '1', 'roaster': typed['roaster'], 'name': typed['name'],
                               'notes': typed['bag notes'], 'roast_notes': typed['roast notes'],
                               'general_notes': typed['general notes']}),
            ('/espresso/profile', {'letter': 'A', 'label': typed['label'], 't1': '40', 'p1': '9'}),
            ('/espresso/log', {**FORM, 'profile_id': '4', 'notes': typed['shot notes']})):
        assert admin.post(path, data=data).status_code == 302, path
    # It's saved as typed, and made safe where it's shown.
    bag, profile, shot = _bags(log)[1], log.rows('SELECT * FROM espresso_profiles WHERE id = 4')[0], log.shots()[-1]
    assert [bag['roaster'], bag['name'], bag['notes'], profile['label'], shot['notes']] == [
        typed[field] for field in ('roaster', 'name', 'bag notes', 'label', 'shot notes')]
    for path, shown in (('/espresso', ('roaster', 'name', 'label', 'shot notes')),
                        ('/espresso?edit=2', ('roaster', 'name', 'label', 'shot notes')),
                        ('/espresso?' + urlencode({'saved': typed['saved']}), ('saved',)),
                        ('/espresso/history', ('roaster', 'name', 'label')),
                        ('/espresso/setup', ('roaster', 'name', 'label', 'bag notes', 'roast notes', 'general notes')),
                        ('/espresso/setup?edit=1', ('roaster', 'name', 'bag notes', 'roast notes', 'general notes'))):
        resp = admin.get(path)
        page = resp.get_data(as_text=True)
        assert resp.status_code == 200, path
        assert '<script>alert' not in page, path
        for field in shown:
            assert str(escape(typed[field])) in page, (path, field)
