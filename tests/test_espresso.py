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
            'balance': None, 'bad': 0, 'pick': None, 'bean': 'roaster beans', **changes}
    return shot


def _picks(shots, bag=BAG, profiles=(1, 2, 3)):
    out = esp.suggest(shots, bag, list(profiles), NOW)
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
                       taste=float(rng.integers(1, 11)), balance=[None, -2, -1, 0, 1, 2][int(rng.integers(0, 6))],
                       bad=int(rng.random() < 0.2), bean=f'bean {rng.integers(1, 4)}')
                 for i in range(int(rng.integers(1, 30)))]
        for pick in _picks(shots):
            assert 8 <= pick['grind'] <= 24
            assert 195 <= pick['temp_f'] <= 205
            assert 17.5 <= pick['dose_g'] <= 19
            assert 1.6 * pick['dose_g'] - 1e-6 <= pick['out_g'] <= 2.8 * pick['dose_g'] + 1e-6
            assert pick['profile_id'] in (1, 2, 3)   # 4 is off


def test_a_suggestion_is_never_far_from_the_last_shot():
    # Even with the best shots on record far away from it.
    shots = ([_shot(grind=12, out_g=50, temp_f=205, taste=9.0)] * 8
             + [_shot(grind=13.5, out_g=30, temp_f=195, taste=6.0, balance=0)])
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


@pytest.mark.parametrize('grind, flow, forced', [(9, 12, 8), (8, 12, None), (23, 45, 24), (24, 45, None)])
def test_a_grind_already_at_its_limit_isnt_the_whole_suggestion(grind, flow, forced):
    out = esp.suggest([_shot(grind=grind)] * 5 + [_shot(grind=grind, flow_s=flow)], BAG, [1, 2, 3], NOW)
    if forced:
        assert out['next'] == out['safe'] and out['next']['grind'] == forced
    else:
        # There's no finer (or coarser) to go, so it looks for something else.
        assert 'limit' in out['why'] and out['next'] != out['safe']


@pytest.mark.parametrize('temp_f, reset', [(188, True), (193, False), (200, False)])
def test_a_shot_far_outside_the_limits_says_to_reset(temp_f, reset):
    out = esp.suggest([_shot()] * 5 + [_shot(temp_f=temp_f)], BAG, [1], NOW)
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
    model, usual = esp.Model(shots, NOW), esp.usual_grind(shots, BAG['bean'], 1)
    for pick in _picks(shots):
        shown = {**pick, 'ratio': pick['out_g'] / pick['dose_g']}
        assert pick['expect'] == pytest.approx(model.predict([shown], BAG['bean'], usual)[0][0])


@pytest.mark.parametrize('balance, out_g', [(-1, 39), (1, 38)])
def test_rounding_the_grams_out_never_makes_a_shot_worse(balance, out_g):
    # 38.4 g rounds to 38: shorter, so sourer.
    for pick in _picks([_shot(out_g=38.4)] * 5 + [_shot(out_g=38.4, balance=balance)], profiles=[1]):
        assert (pick['out_g'] / pick['dose_g'] - 38.4 / 18) * -balance >= 0
    assert esp.suggest([_shot(out_g=38.4, balance=balance)], BAG, [1], NOW)['safe']['out_g'] == out_g


def test_the_model_learns_from_the_newest_shots_only(monkeypatch):
    # Its memory grows with the square of them: 64 MB at 1,230.
    sizes, real = [], esp.Model
    monkeypatch.setattr(esp, 'Model', lambda shots, now: sizes.append(len(shots)) or real(shots, now))
    _picks([_shot()] * (esp.MODEL_SHOTS + 50))
    assert sizes == [esp.MODEL_SHOTS]


@pytest.mark.parametrize('balance', [-2, -1, 1, 2])
def test_a_sour_or_bitter_shot_is_never_made_worse(balance):
    # Coarser, cooler and shorter pull toward sour, so the history says those
    # taste best after a sour shot, and the opposite after a bitter one.
    way = 1 if balance < 0 else -1
    lure = [_shot(grind=13 + way, temp_f=200 - 4 * way, out_g=38 - 6 * way, taste=10.0)] * 10
    for pick in _picks(lure + [_shot(balance=balance, taste=4.0)]):
        assert way * (13 - pick['grind']) >= 0
        assert way * (pick['temp_f'] - 200) >= 0
        assert way * (pick['out_g'] - 38) >= 0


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
    assert esp.suggest([], BAG, [], NOW) is None   # no profiles to pull it on


def test_following_the_suggestions_doesnt_walk_the_grind_away():
    # It did once: the bean's usual grind was a plain average, so it followed
    # each suggestion, and every shot came out a little finer than the last.
    shots = [_shot(pulled_at=NOW - timedelta(days=100))]
    for i in range(40):
        pick = esp.suggest(shots, BAG, [1], NOW)['next']
        shots.append(_shot(pulled_at=NOW - timedelta(days=99 - i), taste=6.0,
                           flow_s=round(23 + 2.3 * (13 - pick['grind'])), **{k: pick[k] for k in esp.SETTINGS}))
    assert abs(esp.usual_grind(shots, BAG['bean'], 1) - 13) < 1


def test_grind_numbers_from_before_a_re_zero_are_not_used():
    old = [_shot(grind=20, grind_era=1, taste=10.0)] * 10
    for pick in _picks(old + [_shot(grind=12, grind_era=2)] * 2):
        assert abs(pick['grind'] - 12) <= 1
    # Nor when the only shot since went wrong.
    assert esp.usual_grind(old, BAG['bean'], 2) == esp.START['grind']


def test_a_bad_shot_teaches_it_nothing():
    good = [_shot(taste=5.0), _shot(grind=14, taste=6.0), _shot(temp_f=202, taste=7.0)]
    elsewhere = _shot(bag_id=9, grind=16, temp_f=195, taste=10.0, bad=1)
    assert _picks([elsewhere] + good) == _picks(good)


def test_a_suggestion_counts_as_followed_within_what_a_scale_is_off_by():
    pick = {'grind': 13.0, 'dose_g': 18.0, 'out_g': 38, 'temp_f': 200.0, 'profile_id': 1}
    assert esp.followed(_shot(dose_g=18.2, out_g=40.0), pick)
    for changed in ({'grind': 13.5}, {'out_g': 45.0}, {'temp_f': 202.0}, {'profile_id': 2}):
        assert not esp.followed(_shot(**changed), pick)


##### the pages #####

sqlite3.register_converter('DATE', lambda v: date.fromisoformat(v.decode()))
sqlite3.register_converter('DATETIME', lambda v: datetime.fromisoformat(v.decode()))


def _tables():
    """The statements that make espresso_log.sql's tables, as SQLite takes them."""
    with open(os.path.join(ROOT, 'mysql_tables', 'espresso_log.sql'), encoding='utf-8') as f:
        sql = re.sub(r'--.*', '', f.read())
    found = re.findall(r'CREATE TABLE (\w+) \((.*?)\n\) ENGINE', sql, re.S)
    assert [name for name, _ in found] == ['espresso_bags', 'espresso_profiles', 'espresso_shots']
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
    from test_blossom import _admin_headers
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
        'out_g': '40.5', 'temp_f': '200', 'total_s': '34', 'flow_s': '25', 'taste': '7', 'balance': '-1',
        'notes': 'ok', 'pulled_at': '2026-12-03T08:30', 'suggestions': '{}'}

GETS = ['/espresso', '/espresso/history', '/espresso/setup']
POSTS = ['/espresso/log', '/espresso/delete', '/espresso/bag', '/espresso/bag_finish', '/espresso/profile',
         '/espresso/profile_active']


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
                        '/espresso/setup?edit=1']:
        assert admin.get(path).status_code == 200, path
    for knob in esp.PLOTS:
        assert admin.get(f'/espresso/history?knob={knob}').status_code == 200, knob
    assert admin.get("/espresso/history?knob=taste'--").status_code == 400


def test_a_shot_is_saved(admin, log):
    resp = admin.post('/espresso/log', data={**FORM, 'taste_half': '1'})
    assert resp.status_code == 302 and resp.headers['Location'].startswith('/espresso?bag=1')
    shot = log.shots()[-1]
    assert {k: shot[k] for k in ('bag_id', 'profile_id', 'grind', 'dose_g', 'out_g', 'temp_f', 'total_s', 'flow_s',
                                 'taste', 'balance', 'bad', 'notes', 'grind_era', 'pick')} == {
        'bag_id': 1, 'profile_id': 2, 'grind': 12.5, 'dose_g': 18, 'out_g': 40.5, 'temp_f': 200, 'total_s': 34,
        'flow_s': 25, 'taste': 7.5, 'balance': -1, 'bad': 0, 'notes': 'ok', 'grind_era': 2, 'pick': ''}
    assert shot['pulled_at'] == datetime(2026, 12, 3, 8, 30)


def test_only_the_settings_and_the_taste_are_needed(admin, log):
    skipped = dict.fromkeys(('total_s', 'flow_s', 'balance', 'notes', 'pulled_at', 'suggestions', 'form_id'), '')
    assert admin.post('/espresso/log', data={**FORM, **skipped}).status_code == 302
    shot = log.shots()[-1]
    assert shot['total_s'] is None and shot['flow_s'] is None and shot['balance'] is None
    assert abs(shot['pulled_at'] - route._now()) < timedelta(minutes=1)


@pytest.mark.parametrize('changes', [
    {'grind': ''}, {'grind': 'fine'}, {'grind': '60'}, {'grind': 'nan'}, {'dose_g': '180'}, {'out_g': '-1'},
    {'temp_f': '90'}, {'temp_f': 'inf'}, {'flow_s': '40'}, {'total_s': '999'},
    {'taste': ''}, {'taste': '11'}, {'taste': '10', 'taste_half': '1'}, {'taste': '0'}, {'balance': '3'},
    {'bag_id': '99'}, {'bag_id': ''}, {'profile_id': '99'}, {'profile_id': "1' OR 1=1"}, {'id': '99'}, {'id': 'x'},
    {'pulled_at': 'yesterday'}, {'pulled_at': '2999-01-01T08:00'}, {'pulled_at': '2026-12-03T08:30+02:00'},
])
def test_a_typo_is_refused_and_nothing_is_saved(admin, log, changes):
    before = log.shots()
    assert admin.post('/espresso/log', data={**FORM, **changes}).status_code == 400
    assert log.shots() == before


def test_a_form_sent_twice_saves_one_shot(admin, log):
    for _ in range(2):
        assert admin.post('/espresso/log', data=FORM).status_code == 302
    assert len(log.shots()) == 2


def test_re_zeroing_the_grinder_starts_its_numbers_over(admin, log):
    for form_id, extra in (('a', {}), ('b', {'rezeroed': '1'}), ('c', {})):
        admin.post('/espresso/log', data={**FORM, 'form_id': form_id, **extra})
    assert [s['grind_era'] for s in log.shots()] == [2, 2, 3, 3]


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


@pytest.mark.parametrize('changes', [{'roaster': ' '}, {'name': ''}, {'roast': 'Burnt'}, {'opened': ''},
                                     {'opened': '12/9/2026'}, {'roast_date': '2026-02-30'}, {'size_g': 'big'},
                                     {'finish': 'x'}, {'id': '99'}])
def test_a_bag_with_a_typo_is_refused(admin, log, changes):
    before = _bags(log)
    assert admin.post('/espresso/bag', data={**NEW_BAG, **changes}).status_code == 400
    assert _bags(log) == before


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
    typed = {field: f'"><script>alert("{field}")</script>' for field in ('roaster', 'name', 'bag notes', 'label',
                                                                         'shot notes', 'saved')}
    for path, data in (
            ('/espresso/bag', {**NEW_BAG, 'id': '1', 'roaster': typed['roaster'], 'name': typed['name'],
                               'notes': typed['bag notes']}),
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
                        ('/espresso/setup', ('roaster', 'name', 'label', 'bag notes')),
                        ('/espresso/setup?edit=1', ('roaster', 'name', 'bag notes'))):
        resp = admin.get(path)
        page = resp.get_data(as_text=True)
        assert resp.status_code == 200, path
        assert '<script>alert' not in page, path
        for field in shown:
            assert str(escape(typed[field])) in page, (path, field)
