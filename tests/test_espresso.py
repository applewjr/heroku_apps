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
from urllib.parse import urlencode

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


def _suggest(shots, bag=BAG, profiles=(1, 2, 3), taster='James', era=None):
    return esp.suggest(shots, bag, list(profiles), CURVES, NOW, taster, era=era)


def _picks(*args, **kwargs):
    out = _suggest(*args, **kwargs)
    return out['next'], out['safe']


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


@pytest.mark.parametrize('flow, grind', [(12, 11), (16, 12), (38, 14), (45, 15)])
def test_a_shot_that_ran_fast_or_slow_fixes_the_grind_first(flow, grind):
    after, safe = _picks([_shot()] * 5 + [_shot(flow_s=flow)])
    assert after == safe
    assert (after['grind'], after['out_g'], after['temp_f'], after['profile_id']) == (grind, 38, 200, 1)
    # Not when it tasted good anyway.
    assert esp._grind_fix(_shot(flow_s=flow, taste=8.0)) is None


def test_flows_tapped_on_the_page_compare_with_the_scales():
    # The scale ran on to the last drip, so the same shot's flow was longer.
    tapped = {'pulled_at': datetime(2026, 12, 11)}
    assert esp._usual([_shot(flow_s=23, **tapped)]) == esp._usual([_shot(flow_s=23 + esp.SCALE_RAN_ON)])
    assert esp._grind_fix(_shot(flow_s=15)) and not esp._grind_fix(_shot(flow_s=15, **tapped))
    move, ran, _way = esp._grind_fix(_shot(flow_s=40, **tapped))
    assert move > 0 and '40 s' in ran   # what was timed, not what it's taken as


@pytest.mark.parametrize('grind, flow, forced', [(8, 12, 6), (5, 12, 4), (4, 12, None), (23, 45, 24), (24, 45, None)])
def test_a_grind_already_at_its_limit_isnt_the_whole_suggestion(grind, flow, forced):
    out = _suggest([_shot(grind=grind)] * 5 + [_shot(grind=grind, flow_s=flow)])
    if forced:
        assert out['next'] == out['safe'] and out['next']['grind'] == forced
    else:
        # There's no finer (or coarser) to go, so it looks for something else.
        assert 'limit' in out['why'] and out['next'] != out['safe']


@pytest.mark.parametrize('temp_f, reset', [(188, True), (193, False), (200, False)])
def test_a_shot_far_outside_the_limits_says_to_reset(temp_f, reset):
    out = _suggest([_shot()] * 5 + [_shot(temp_f=temp_f)], profiles=[1])
    assert bool(out['why'] and 'water temp' in out['why'] and 'reset' in out['why']) is reset
    if not reset:
        for pick in (out['next'], out['safe']):
            assert abs(pick['temp_f'] - temp_f) <= 4.5


def test_a_grind_outside_the_limits_is_stepped_back_from_where_it_was():
    # The usual is about 11.2, so 13 is as coarse as it goes: one step from
    # 14, where 12 would be two.
    for pick in _picks([_shot(grind=11)] * 12 + [_shot(grind=14)]):
        assert pick['grind'] == 13


def test_a_retired_profile_changes_only_the_profile():
    # The best shots on record are far off, on a profile that's still there.
    shots = [_shot(grind=12, out_g=50, temp_f=205, taste=9.0)] * 8 + [_shot(profile_id=4, grind=13.5, out_g=30, temp_f=195)]
    for pick in _picks(shots):
        assert pick['profile_id'] in (1, 2, 3)
        assert abs(pick['grind'] - 13.5) <= 1 and abs(pick['temp_f'] - 195) <= 4
    after, _ = _picks([_shot()] * 5 + [_shot(profile_id=4, flow_s=12)])
    assert after['grind'] == 11 and after['profile_id'] in (1, 2, 3)


def test_the_taste_to_expect_is_of_the_numbers_shown():
    shots = [_shot(dose_g=18.2, out_g=36.4 + i, taste=5.0 + i) for i in range(4)]
    model, usual = esp.Model(shots, NOW, esp._usuals(shots), CURVES), esp.usual_grind(shots, BAG['bean'], 1)
    for pick in _picks(shots):
        shown = {**pick, 'ratio': pick['out_g'] / pick['dose_g']}
        assert pick['expect'] == pytest.approx(model.predict([shown], BAG['bean'], usual)[0][0])


@pytest.mark.parametrize('sour, bitter, out_g', [(1, 0, 39), (0, 1, 38)])
def test_rounding_the_grams_out_never_makes_a_shot_worse(sour, bitter, out_g):
    # 38.4 g rounds to 38: shorter, so sourer.
    last = _shot(out_g=38.4, sour=sour, bitter=bitter)
    for pick in _picks([_shot(out_g=38.4)] * 5 + [last], profiles=[1]):
        assert (pick['out_g'] / pick['dose_g'] - 38.4 / 18) * (sour - bitter) >= 0
    assert _suggest([last], profiles=[1])['safe']['out_g'] == out_g


def test_the_model_learns_from_the_newest_shots_only(monkeypatch):
    # Its memory grows with the square of them: 64 MB at 1,230.
    learned, real = [], esp.Model
    monkeypatch.setattr(esp, 'Model', lambda shots, *args: learned.append(shots) or real(shots, *args))
    shots = [_shot(id=i) for i in range(esp.MODEL_SHOTS + 50)]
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
    # Moving one knob would only trade one taste for the other.
    both = _shot(sour=1, bitter=1, taste=4.0)
    assert esp._way(both) == 0
    assert esp.UNEVEN in _suggest([_shot()] * 5 + [both])['why']
    # Said too when it ran fast and the grind comes first.
    fast = _suggest([_shot()] * 5 + [_shot(sour=2, bitter=1, flow_s=12, taste=3.0)])
    assert fast['next'] == fast['safe'] and esp.UNEVEN in fast['why']
    # Not after a shot that went wrong anyway, nor one that was only sour.
    for last in (_shot(sour=1, bitter=1, bad=1), _shot(sour=2, bitter=0)):
        assert esp.UNEVEN not in (_suggest([_shot()] * 5 + [last])['why'] or '')


def test_a_new_bag_of_a_known_bean_starts_from_its_best_shots():
    shots = ([_shot(bag_id=1, grind=12, taste=9.0)] * 6 + [_shot(bag_id=1, grind=14, taste=4.0)] * 6)
    _, safe = _picks(shots, {**BAG, 'id': 2})
    assert safe['grind'] <= 12.5


def test_a_new_bean_starts_from_the_grind_of_late():
    shots = [_shot(bag_id=1, bean='long gone', grind=18, taste=9.0)] * 20 + [_shot(bag_id=2, grind=11)] * 10
    for pick in _picks(shots, {'id': 3, 'bean': 'never pulled'}):
        assert abs(pick['grind'] - 11) <= esp.GRIND_FROM_USUAL


def test_the_first_shot_ever_gets_a_suggestion():
    after, safe = _picks([])
    assert after == safe and after['grind'] == esp.START['grind'] and after['expect'] is None
    assert _suggest([], profiles=[]) is None   # no profiles to pull it on


@pytest.mark.parametrize('grind, flow, usual', [(6.5, 45, 8.5), (12, 10, 10)])
def test_one_wild_shot_moves_the_usual_grind_two_steps_at_most(grind, flow, usual):
    wild = _shot(grind=grind, flow_s=flow)
    assert esp.usual_grind([wild], BAG['bean'], 1) == usual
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
    assert abs(esp.usual_grind(shots, BAG['bean'], 1) - 13) < 1


def test_grind_numbers_from_before_a_re_zero_are_not_used():
    old = [_shot(grind=20, grind_era=1, taste=10.0)] * 10
    for pick in _picks(old + [_shot(grind=12, grind_era=2)] * 2):
        assert abs(pick['grind'] - 12) <= 1
    # Nor when the only shot since went wrong.
    assert esp.usual_grind(old, BAG['bean'], 2) == esp.START['grind']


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
    # The suggestion made right after it already leaves the old grinds behind.
    old = [_shot(grind=20, taste=10.0)] * 10
    for pick in _picks(old):
        assert abs(pick['grind'] - 20) <= 1
    after = _suggest(old, era=2)
    for pick in (after['next'], after['safe']):
        assert abs(pick['grind'] - esp.START['grind']) <= 1
    assert 're-zeroed' in after['why']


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
    james = [_shot(temp_f=198, taste=9.0)] * 8 + [_shot(temp_f=202, taste=3.0)] * 8
    # Someone who likes the opposite, and whose last shot was bitter.
    sam = [_shot(temp_f=202, taste=9.0, taster='Sam')] * 8 + [_shot(temp_f=198, taste=3.0, taster='Sam')] * 8
    bitter = _shot(temp_f=202, taste=8.0, bitter=2, taster='Sam')
    assert _picks(james + sam + [bitter]) == _picks(james)
    assert _picks(sam + james, taster='Sam') == _picks(sam, taster='Sam')
    assert _picks(james)[1]['temp_f'] < 200 < _picks(sam, taster='Sam')[1]['temp_f']
    # A bean's usual grind is the machine's doing, so that's everyone's.
    finer = [_shot(grind=10, taster='Sam')] * 10
    assert _picks([_shot(bag_id=2, bean='another', grind=18)] + finer)[1]['grind'] <= 12
    # And a first shot is suggested without anyone else's taste.
    after, safe = _picks(james, taster='Sam')
    assert after == safe and after['expect'] is None


@pytest.mark.parametrize('flow, grinds', [(12, (8, 11)), (15, (8, 12)), (38, (14, 24)), (45, (15, 24))])
def test_a_shot_that_ran_fast_or_slow_for_someone_else_limits_your_grind(flow, grinds):
    # The grinder and the beans are everyone's, so it would run the same for
    # James, however it tasted to Sam.
    james = [_shot()] * 5
    sams = _shot(flow_s=flow, taste=9.0, taster='Sam')
    out = _suggest(james + [sams])
    for pick in (out['next'], out['safe']):
        assert grinds[0] <= pick['grind'] <= grinds[1]
        assert (pick['dose_g'], pick['temp_f']) == (18, 200)   # the rest is still James's own
    assert out['why'].startswith(f"Sam's last shot from this bag, at grind 13, ran {'fast' if flow < 23 else 'slow'}")
    # Also on a bag James hasn't pulled from yet, and for someone with no
    # shots at all.
    elsewhere = [_shot(bag_id=2)] * 5
    for pick in _picks(elsewhere + [sams]) + _picks([{**sams, 'taster': 'James'}], taster='Sam'):
        assert grinds[0] <= pick['grind'] <= grinds[1]
    # Not once James has pulled from it since, nor from a shot that gushed,
    # nor one from another bag.
    assert 'Sam' not in (_suggest(james + [sams, _shot()])['why'] or '')
    assert _picks(james + [{**sams, 'bad': 1}]) == _picks(james)
    assert 'Sam' not in (_suggest(james + [{**sams, 'bag_id': 2}])['why'] or '')


def test_your_own_fast_shot_still_counts_after_someone_elses():
    out = _suggest([_shot()] * 5 + [_shot(flow_s=12, taste=3.0), _shot(taster='Sam')])
    assert out['next'] == out['safe'] and out['next']['grind'] == 11
    assert out['why'] == 'Your last shot ran fast (12 s), so grind finer first.'
    # And someone else's since can hold it back further.
    out = _suggest([_shot()] * 5 + [_shot(flow_s=15, taste=3.0), _shot(grind=11, flow_s=12, taster='Sam')])
    assert out['next']['grind'] == 9 and out['why'].startswith("Sam's last shot")


def test_a_shot_nobody_tasted_says_how_the_beans_ran_but_not_how_they_taste():
    tasted = [_shot(taste=5.0), _shot(grind=14, taste=6.0), _shot(temp_f=202, taste=7.0)]
    # Its settings teach the model nothing.
    elsewhere = _shot(bag_id=9, bean='other beans', grind=16, temp_f=195, taste=None)
    assert _picks([elsewhere] + tasted) == _picks(tasted)
    # One that ran fast still fixes the grind, as one that tasted bad would;
    # one that tasted good is let off.
    out = _suggest([_shot()] * 5 + [_shot(flow_s=12, taste=None)])
    assert out['next'] == out['safe'] and out['next']['grind'] == 11
    assert out['why'] == 'The last shot ran fast (12 s), so grind finer first.'
    assert 'fast' not in (_suggest([_shot()] * 5 + [_shot(flow_s=12, taste=9.0)])['why'] or '')
    # Someone else's limits your grind, and counts toward the bean's usual grind.
    james = [_shot()] * 5
    for pick in _picks(james + [_shot(flow_s=12, taste=None, taster='Sam')]):
        assert 8 <= pick['grind'] <= 11
    finer = [_shot(grind=10, taster='Sam', taste=None)] * 10
    assert _picks([_shot(bag_id=2, bean='another', grind=18)] + finer)[1]['grind'] <= 12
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
    model = esp.Model(shots, NOW, esp._usuals(shots), esp.curves_of(profiles))
    expected, _doubt, near = model.predict([{**esp._of_shot(shots[0]), 'profile_id': i} for i in (1, 2, 3, 4)], BAG['bean'], 13)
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


def test_the_known_curves_can_be_programmed_and_hold_pressure():
    curves = [esp.curve(c.steps) for c in esp.KNOWN_CURVES]
    for known in esp.KNOWN_CURVES:
        assert len(known.steps) == len(esp.STEPS) and len(known.label) <= 60
        assert all(0 < t <= 99 and 0 < p <= 9 for t, p in known.steps)
        assert sum(t for t, _ in known.steps) > esp.CURVE_S
    assert all(esp._gap(a, b) >= esp.SAME_CURVE for i, a in enumerate(curves) for b in curves[:i])


def test_a_suggestion_counts_as_followed_when_what_was_set_matches():
    pick = {'grind': 13.0, 'dose_g': 18.0, 'out_g': 38, 'temp_f': 200.0, 'profile_id': 1}
    # A little more coffee, and a shot that ran on a few grams past the
    # target: still following it.
    assert esp.followed(_shot(dose_g=18.4, out_g=42.0), pick)
    assert esp.followed(_shot(out_g=31.0), pick)
    # A setting chosen differently, or a shot nowhere near the target, is not.
    for changed in ({'grind': 13.5}, {'temp_f': 202.0}, {'profile_id': 2}, {'dose_g': 18.5},
                    {'out_g': 46.0}, {'out_g': 30.0}):
        assert not esp.followed(_shot(**changed), pick)


##### the pages #####

sqlite3.register_converter('DATE', lambda v: date.fromisoformat(v.decode()))
sqlite3.register_converter('DATETIME', lambda v: datetime.fromisoformat(v.decode()))


def _tables():
    """The statements that make espresso_log.sql's tables, as SQLite takes them."""
    with open(os.path.join(ROOT, 'mysql_tables', 'espresso_log.sql'), encoding='utf-8') as f:
        sql = re.sub(r'--.*', '', f.read())
    found = re.findall(r'CREATE TABLE (\w+) \((.*?)\n\) ENGINE', sql, re.S)
    assert [name for name, _ in found] == ['espresso_bags', 'espresso_profiles', 'espresso_shots', 'espresso_rezeros',
                                           'espresso_prep']
    for name, body in found:
        lines = [line.strip() for line in re.split(r',\s*\n', body)]
        lines = [re.sub(r'^id\s+INT\s+NOT NULL AUTO_INCREMENT', 'id INTEGER', line) for line in lines]
        lines = [re.sub(r'^UNIQUE KEY \w+', 'UNIQUE', line) for line in lines if not line.startswith('KEY ')]
        yield f"CREATE TABLE {name} ({', '.join(lines)})"


class _Tables:
    """Stands in for extensions.db_cursor. A statement containing `fail`
    fails."""

    def __init__(self):
        self.conn = sqlite3.connect(':memory:', detect_types=sqlite3.PARSE_DECLTYPES, isolation_level=None)
        self.fail = None
        for sql in _tables():
            self.conn.execute(sql)

    @contextmanager
    def __call__(self):
        db, cursor = self, self.conn.cursor()

        class Cursor:
            lastrowid = property(lambda self: cursor.lastrowid)
            description = property(lambda self: cursor.description)
            fetchall = staticmethod(cursor.fetchall)

            def execute(self, sql, params=()):
                if db.fail and db.fail in sql:
                    raise RuntimeError('the statement failed')
                sql = {'START TRANSACTION': 'BEGIN'}.get(sql, sql).replace('%s', '?')
                cursor.execute(sql, [str(p) if isinstance(p, date) else p for p in params])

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
         '/espresso/rezero', '/espresso/prep', '/espresso/profile', '/espresso/profile_active']


def test_nothing_opens_without_the_password(client):
    # conftest.py's fixture fails any of them that reaches the database first.
    for path in GETS:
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
    for knob in esp.PLOTS:
        assert admin.get(f'/espresso/history?knob={knob}').status_code == 200, knob
    assert admin.get("/espresso/history?knob=taste'--").status_code == 400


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
    assert 'esp-shot-taste">-<' in _page(admin, '/espresso')
    assert '<td class="num">-</td>' in _page(admin, '/espresso/history')
    for path in ['/espresso/setup'] + [f'/espresso/history?knob={knob}' for knob in esp.PLOTS]:
        _page(admin, path)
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


def test_what_a_setting_was_shows_once_when_both_picks_are_the_same(admin, log):
    # A shot that ran fast: both suggestions fix the grind, and are the same.
    assert admin.post('/espresso/log', data={**FORM, 'flow_s': '12', 'taste': '3'}).status_code == 302
    page = _page(admin, '/espresso?bag=1')
    assert _suggested(page)['next'] == _suggested(page)['safe']
    assert page.count('>was 12.5<') == 1


def test_a_fast_shot_can_drip_on_after_the_machine_stops(admin, log):
    assert admin.post('/espresso/log', data={**FORM, 'total_s': '16', 'flow_s': '22'}).status_code == 302
    assert log.shots()[-1]['flow_s'] == 22


def test_a_form_sent_twice_saves_one_shot(admin, log):
    for _ in range(2):
        assert admin.post('/espresso/log', data=FORM).status_code == 302
    assert len(log.shots()) == 2


def _rezeros(db):
    return db.rows('SELECT * FROM espresso_rezeros')


def test_re_zeroing_the_grinder_starts_its_numbers_over(admin, log):
    for form_id, extra in (('a', {}), ('b', {'rezeroed': '1'}), ('c', {})):
        admin.post('/espresso/log', data={**FORM, 'form_id': form_id, **extra})
    assert [s['grind_era'] for s in log.shots()] == [2, 2, 3, 3]
    # Kept, so Setup can say when it was.
    assert [z['zeroed_at'] for z in _rezeros(log)] == [datetime(2026, 12, 3, 8, 30)]


def test_a_re_zero_said_on_setup_starts_the_next_shot_over_once(admin, log):
    assert admin.post('/espresso/rezero', data={'notes': 'burrs cleaned'}).status_code == 302
    assert admin.post('/espresso/rezero', data={}).status_code == 302   # a second tap
    assert [z['notes'] for z in _rezeros(log)] == ['burrs cleaned']
    for path in GETS:
        assert admin.get(path).status_code == 200, path
    # Ticking the shot's box too doesn't count it twice.
    for form_id, extra in (('a', {'rezeroed': '1'}), ('b', {})):
        assert admin.post('/espresso/log', data={**FORM, 'form_id': form_id, 'pulled_at': '', **extra}).status_code == 302
    assert [s['grind_era'] for s in log.shots()] == [2, 3, 3] and len(_rezeros(log)) == 1
    # A shot has its era now, so it's too late to undo.
    admin.post('/espresso/rezero', data={'undo': '1'})
    assert len(_rezeros(log)) == 1


def test_a_re_zero_said_by_mistake_can_be_undone_before_the_next_shot(admin, log):
    admin.post('/espresso/rezero', data={})
    assert admin.post('/espresso/rezero', data={'undo': '1'}).status_code == 302
    assert _rezeros(log) == []
    admin.post('/espresso/log', data={**FORM, 'pulled_at': ''})
    assert log.shots()[-1]['grind_era'] == 2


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
    assert admin.post('/espresso/rezero', data={}).status_code == 400
    assert _rezeros(log) == []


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


def test_a_shot_is_james_unless_it_says_otherwise(admin, sam):
    for i, extra in enumerate(({}, {'taster': 'Sam'}, {'taster': 'James'})):
        assert admin.post('/espresso/log', data={**FORM, 'form_id': f'form{i}', **extra}).status_code == 302
    assert [s['taster'] for s in sam.shots()] == ['James', 'Sam', 'James', 'Sam', 'James']
    # One put down to the wrong taster can be changed.
    assert 'value="Sam" selected' in _page(admin, '/espresso?edit=4')
    assert admin.post('/espresso/log', data={**FORM, 'id': '4', 'taster': 'James'}).status_code == 302
    assert sam.shots()[3]['taster'] == 'James'


def test_each_taster_has_their_own_pages(admin, sam):
    james, theirs = _page(admin, '/espresso'), _page(admin, '/espresso?who=Sam')
    assert _suggested(james)['next'] != _suggested(theirs)['next']
    # Whose suggestion it is stays with the form, so it's who a shot is saved for.
    assert 'value="James" selected' in james and 'value="Sam" selected' in theirs
    tiles = [re.findall(r'esp-tile-value">([^<]*)<', _page(admin, f'/espresso/history?who={who}'))[1]
             for who in ('James', 'Sam')]
    assert tiles == ['6.0', '9.0']


def _best(page, tab):
    """A Best coffee table on History: each row's (classes, cells)."""
    panel = re.search(rf'id="esp-by-{tab}".*?</table>', page, re.S).group(0)
    return [(classes, re.findall(r'<td[^>]*>(.*?)</td>', cells))
            for classes, cells in re.findall(r'<tr(?: class="([^"]*)")?>(<td.*?)</tr>', panel, re.S)]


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
    page = _page(admin, '/espresso/history')
    # Best average first, over each scored shot; named and dated by the
    # newest bag; under FEW_SHOTS greyed.
    assert _best(page, 'roaster') == [
        ('', ['Other', '8.2', '9', '1', '5', 'Nov 20, 2026']),
        ('', ['onyx', '7.6', '9', '3', '7', 'Dec 1, 2026'])]
    assert _best(page, 'coffee') == [
        ('', ['Other Blend', '8.2', '9', '1', '5', 'Medium', 'Nov 20, 2026']),
        ('', ['onyx Geometry', '8.0', '9', '2', '6', 'Light', 'Dec 1, 2026']),
        ('more few', ['Onyx Southern', '5.0', '5', '1', '1', 'Dark', 'Nov 15, 2026'])]
    assert [cells[0] for _, cells in _best(page, 'bag')] == ['onyx Geometry', 'Other Blend', 'Onyx Geometry', 'Onyx Southern']
    # Past BEST_SHOWN rows wait for Show all; the roasters all fit.
    assert page.count('data-more="Show all') == 2 and 'Show all 4' in page and 'Show all 3' in page
    # Each taster's own.
    assert _best(_page(admin, '/espresso/history?who=Sam'), 'roaster') == [
        ('few', ['Onyx', '10.0', '10', '1', '1', 'Nov 15, 2026'])]


def test_someone_elses_suggestion_doesnt_count_as_followed_or_not(admin, sam):
    shown = _suggested(_page(admin, '/espresso'))
    form = {**FORM, **shown['next'], 'suggestions': json.dumps(shown)}
    for i, taster in enumerate(('James', 'Sam')):
        admin.post('/espresso/log', data={**form, 'form_id': f'form{i}', 'taster': taster})
    assert [s['pick'] for s in sam.shots()[2:]] == ['next', None]


def test_changing_a_shot_keeps_what_the_form_doesnt_ask(admin, log):
    admin.post('/espresso/log', data={**FORM, 'rezeroed': '1'})
    before = log.shots()[-1]
    form = {**FORM, 'id': before['id'], 'taste': '3', 'bad': '1', 'notes': 'gushed', 'pulled_at': '', 'rezeroed': '1',
            'form_id': 'another'}
    assert admin.post('/espresso/log', data=form).status_code == 302
    assert log.shots()[-1] == {**before, 'taste': 3, 'bad': 1, 'notes': 'gushed'}
    assert len(log.shots()) == 2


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
    assert 'id="try"' in page and 'href="#try"' in page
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
