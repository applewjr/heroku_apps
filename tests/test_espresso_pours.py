"""The pours off the espresso scale: who may send one (/espresso/pour in
routes/espresso.py), and which shot each is given (functions/espresso_pours.py).

On test_espresso.py's tables, in SQLite. Nothing reaches a real database.
"""

import json
from datetime import datetime, timedelta

import pytest
import pytz

import config
import routes.espresso as route
from functions import espresso_pours
from helpers import PACIFIC
from test_espresso import FORM, admin, db, log      # noqa: F401 (fixtures)

KEY = 'the-key-of-the-scale'
TYPED = {'total_s': '', 'flow_s': ''}        # a shot typed in later


def _utc(at):
    return PACIFIC.localize(at).astimezone(pytz.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _pour(ended, grams=40.5, seconds=25, **changes):
    """A pour as the PC sends it. `ended` is Pacific: '08:30:23.5' on
    2026-12-31, or a datetime."""
    if isinstance(ended, str):
        ended = datetime.fromisoformat(f'2026-12-31T{ended}')
    return {'first_drip': _utc(ended - timedelta(seconds=seconds)), 'end': _utc(ended), 'grams': grams, 'gap_over_1s': False,
            'readings': [[-4.9, 0.0], [0.0, 0.3], [seconds, grams]], **changes}


@pytest.fixture
def send(client, log, monkeypatch):     # noqa: F811
    """send(a pour) -> the status."""
    monkeypatch.setattr(config, 'SCALE_KEY', KEY)
    return lambda pour, key=KEY: client.post('/espresso/pour', json=pour, headers={'X-Scale-Key': key}).status_code


@pytest.fixture
def save(admin, log):       # noqa: F811
    """save('08:30:22') -> the id of a new shot timed on the page then.
    save('08:30', total_s='') -> of one typed in later. With an id, changes it."""
    def go(at, **form):
        pulled_at = at if 'T' in at else f'2026-12-31T{at}'
        sent = {**FORM, 'form_id': f"f{len(log.shots())}", 'pulled_at': pulled_at, **form}
        assert admin.post('/espresso/log', data=sent).status_code == 302
        return int(form.get('id') or log.shots()[-1]['id'])
    return go


def _given(log):        # noqa: F811
    """[(a pour's grams, its shot)], oldest first."""
    return [(p['out_g'], p['shot_id']) for p in log.rows('SELECT * FROM espresso_pours ORDER BY dripped_at')]


##### the address #####

def test_a_pour_needs_the_key(client, log, send, monkeypatch):       # noqa: F811
    pour = _pour('08:30:23')
    assert client.post('/espresso/pour', json=pour).status_code == 401
    for wrong in ('', 'wrong', KEY + 'x', 'clé'.encode().decode('latin-1')):
        assert send(pour, key=wrong) == 401
    # With none set nothing gets in, not even nothing.
    for unset in (None, ''):
        monkeypatch.setattr(config, 'SCALE_KEY', unset)
        assert send(pour) == send(pour, key='') == 401
    assert _given(log) == []


def test_the_admin_password_is_no_key_and_the_key_opens_no_page(client, admin, send):       # noqa: F811
    assert client.post('/espresso/pour', json=_pour('08:30:23')).status_code == 401
    del client.environ_base['HTTP_AUTHORIZATION']
    assert client.get('/espresso', headers={'X-Scale-Key': KEY}).status_code == 401


def test_a_pour_is_kept_in_pacific_time_to_the_tenth(log, send):        # noqa: F811
    sent = {'first_drip': '2026-12-31T13:23:59.991Z', 'end': '2026-12-31T13:24:21.561Z', 'grams': 31.6, 'gap_over_1s': True,
            'readings': [[-4.89, 0.0], [0.0, 0.3], [26.523, 31.7]]}
    assert send(sent) == 200
    row, = log.rows('SELECT * FROM espresso_pours')
    assert row == {'id': 1, 'shot_id': None, 'dripped_at': datetime(2026, 12, 31, 5, 24), 'gap': 1, 'out_g': 31.6,
                   'ended_at': datetime(2026, 12, 31, 5, 24, 21, 600000), 'readings': '[[-4.89,0.0],[0.0,0.3],[26.52,31.7]]'}


def test_the_longest_pour_fits_and_a_bigger_body_is_refused(log, send):     # noqa: F811
    longest = [[299.99, -2999.99]] * route.POUR_READINGS
    assert send(_pour('08:30:23', readings=longest)) == 200
    assert len(log.rows('SELECT readings FROM espresso_pours')[0]['readings']) < 65535      # what TEXT holds
    assert send(_pour('09:30:23', more='x' * 64 * 1024)) == 413
    assert len(_given(log)) == 1


@pytest.mark.parametrize('changes', [
    {'grams': 19.9}, {'grams': 151}, {'grams': '40'}, {'grams': None}, {'grams': True}, {'grams': float('nan')}, {'grams': 10 ** 400},
    {'first_drip': None}, {'first_drip': 5}, {'first_drip': 'today'}, {'first_drip': '2026-12-31T08:30:00'},
    {'first_drip': '0001-01-01T00:00:00+14:00'}, {'end': '9999-12-31T23:59:59.999-12:00'}, {'end': '2026-12-31T10:00:00Z'},
    {'end': '2026-12-31T17:30:23Z'}, {'gap_over_1s': None}, {'gap_over_1s': 1}, {'readings': None}, {'readings': []}, {'readings': 'x'},
    {'readings': [[0, 0]] * 2001}, {'readings': [[0]]}, {'readings': [[0, 1, 2]]}, {'readings': [[0, '1']]}, {'readings': [0, 1]},
    {'readings': [[0, float('inf')]]}, {'readings': [[301, 1]]}, {'readings': [[0, 3001]]},
])
def test_a_pour_that_cant_be_right_is_refused(log, send, changes):      # noqa: F811
    assert send(_pour('08:30:23', **changes)) == 400
    assert _given(log) == []


def test_a_pour_from_the_future_or_from_before_the_scale_is_refused(client, log, send):       # noqa: F811
    now = route._now()
    assert send(_pour(now + timedelta(minutes=5))) == send(_pour(datetime(2026, 12, 29, 8))) == 400
    assert send([_pour('08:30:23')]) == 400
    assert client.post('/espresso/pour', data='{', headers={'X-Scale-Key': KEY}).status_code == 400
    assert _given(log) == []
    assert send(_pour(now)) == 200


def test_pours_are_limited(client, log, send, monkeypatch):     # noqa: F811
    from extensions import limiter
    monkeypatch.setattr(limiter, 'enabled', True)
    limiter.reset()
    try:
        assert [send({}, key='guess') for _ in range(61)] == [401] * 60 + [429]
    finally:
        limiter.reset()


##### the same pour again #####

def test_the_same_pour_sent_twice_is_one_row_and_still_ok(log, send):       # noqa: F811
    assert send(_pour('08:30:23')) == send(_pour('08:30:23')) == 200
    assert _given(log) == [(40.5, None)]


def test_a_pour_found_again_is_corrected_and_keeps_its_shot(log, send, save):       # noqa: F811
    send(_pour('08:30:23', grams=44, seconds=20))
    shot = save('08:30:22')
    # The finder now sees an earlier first drip, and leaves out the hand on the cup.
    assert send(_pour('08:30:21', grams=40.5, seconds=24)) == 200
    row, = log.rows('SELECT * FROM espresso_pours')
    assert (row['shot_id'], row['out_g'], row['dripped_at']) == (shot, 40.5, datetime(2026, 12, 31, 8, 29, 57))
    assert json.loads(row['readings'])[-1] == [24, 40.5]


def test_a_pour_that_only_comes_close_to_another_is_another(log, send):     # noqa: F811
    send(_pour('08:30:23', grams=30))
    assert send(_pour('08:30:49', grams=31)) == 200
    assert _given(log) == [(30, None), (31, None)]


def test_a_pour_that_was_cut_in_two_becomes_one_again(log, send, save):     # noqa: F811
    for end, grams in (('08:30:00', 20), ('08:30:23', 21)):
        send(_pour(end, grams=grams, seconds=10))
    shot = save('08:30:22')
    assert _given(log) == [(20, None), (21, shot)]
    # It starts where the first half did, and no two can have one first drip.
    assert send(_pour('08:30:23', grams=40.5, seconds=33)) == 200
    assert _given(log) == [(40.5, shot)]


def test_pours_are_saved_one_at_a_time(log, send):      # noqa: F811
    # Two at once wouldn't see each other, and the same pour would be there twice.
    log.locked = True
    assert send(_pour('08:30:23')) == 500 and _given(log) == []
    log.locked = False
    assert send(_pour('08:30:23')) == 200


##### a shot timed on the page #####

@pytest.mark.parametrize('pour_first', [True, False])
def test_a_timed_shot_gets_its_pour_whichever_is_first(admin, log, send, pour_first):       # noqa: F811
    ended = route._now() - timedelta(seconds=300)
    steps = [lambda: send(_pour(ended + timedelta(seconds=2))),
             lambda: admin.post('/espresso/log', data={**FORM, 'pulled_at': '', 'stopped_ago': '300'})]
    for step in steps if pour_first else steps[::-1]:
        step()
    assert _given(log) == [(40.5, 2)]


@pytest.mark.parametrize('ended, its', [('08:30:16.9', False), ('08:30:17', True), ('08:30:42', True), ('08:30:42.1', False)])
def test_a_timed_shots_pour_ends_from_5_seconds_before_to_20_after(log, send, save, ended, its):        # noqa: F811
    save('08:30:22')
    send(_pour(ended))
    assert _given(log) == [(40.5, 2 if its else None)]


def test_a_shot_with_no_pour_is_saved_as_ever(log, send, save):     # noqa: F811
    # Nor does it take the one from before it, which was some other shot.
    send(_pour('08:20:05'))
    save('08:30:22')
    assert len(log.shots()) == 2 and _given(log) == [(40.5, None)]


def test_it_never_guesses_between_two(log, send, save):     # noqa: F811
    # Two pours that could be this shot's, and a pour that could be either shot's.
    for end in ('08:30:20', '08:30:32'):
        send(_pour(end, seconds=8))
    save('08:30:22')
    save('09:30:20')
    save('09:30:24')
    send(_pour('09:30:23'))
    assert [shot for _, shot in _given(log)] == [None] * 3


@pytest.mark.parametrize('others', [[], [('09:40', TYPED)]])
def test_a_pour_two_timed_shots_could_have_goes_to_nobody(log, send, save, others):        # noqa: F811
    # Nor to the one stopped on the minute, or to one typed in, as if neither were timed.
    for at, form in [('09:30:00', {}), ('09:30:04', {}), *others]:
        save(at, **form)
    send(_pour('09:30:02'))
    assert _given(log) == [(40.5, None)]


def test_two_pours_close_together_each_go_to_their_own_shot(log, send, save):       # noqa: F811
    send(_pour('08:30:23', grams=30))
    send(_pour('08:31:10', grams=31))
    second, first = save('08:31:09'), save('08:30:22')
    assert _given(log) == [(30, first), (31, second)]
    # A shot logged twice doesn't take a pour that has one.
    save('08:30:22')
    assert _given(log) == [(30, first), (31, second)]


##### a shot typed in later #####

@pytest.mark.parametrize('at, form, its', [
    ('08:40', TYPED, True), ('08:30', TYPED, True),             # the minute it was pulled in
    ('09:00', TYPED, True), ('09:01', TYPED, False), ('08:29', TYPED, False),
    ('08:40', {**TYPED, 'out_g': '41.5'}, True), ('08:40', {**TYPED, 'out_g': '41.6'}, False),
    ('08:40', {}, True),                                        # its seconds typed too, off the machine
    ('08:40:07', TYPED, True),                                  # no time typed: when it was saved
])
def test_a_shot_typed_in_later_gets_the_only_pour_before_it(log, send, save, at, form, its):        # noqa: F811
    send(_pour('08:30:25'))
    shot = save(at, **form)
    assert _given(log) == [(40.5, shot if its else None)]


def _two_pours(send):
    send(_pour('08:20:00', grams=40))
    send(_pour('08:26:00', grams=36))


def test_two_typed_in_one_after_the_other_go_in_order(log, send, save):     # noqa: F811
    _two_pours(send)
    first = save('08:40', out_g='40.2', **TYPED)
    assert _given(log) == [(40, None), (36, None)]      # which one isn't clear yet
    second = save('08:41', out_g='36', **TYPED)
    assert _given(log) == [(40, first), (36, second)]


def test_typed_shots_are_matched_when_the_pours_come_last(log, send, save):     # noqa: F811
    # Both in the same minute, so the one logged first was first.
    first, second = save('08:40', out_g='40', **TYPED), save('08:40', out_g='36', **TYPED)
    _two_pours(send)
    assert _given(log) == [(40, first), (36, second)]


@pytest.mark.parametrize('grams', [('36', '40'), ('40', '38')])
def test_typed_shots_whose_grams_dont_fit_get_nothing(log, send, save, grams):      # noqa: F811
    _two_pours(send)
    for at, out_g in zip(('08:40', '08:41'), grams):
        save(at, out_g=out_g, **TYPED)
    assert _given(log) == [(40, None), (36, None)]


def test_two_typed_shots_and_three_pours_get_nothing(log, send, save):      # noqa: F811
    _two_pours(send)
    send(_pour('08:33:00', grams=36))
    for at, out_g in (('08:40', '40'), ('08:41', '36')):
        save(at, out_g=out_g, **TYPED)
    assert [shot for _, shot in _given(log)] == [None] * 3


def test_a_timed_shot_takes_its_pour_before_the_typed_ones_are_counted(log, send, save):        # noqa: F811
    _two_pours(send)
    typed = save('08:40', out_g='40', **TYPED)
    assert _given(log) == [(40, None), (36, None)]
    timed = save('08:25:58', out_g='36')
    assert _given(log) == [(40, typed), (36, timed)]


def test_yesterdays_typed_shots_are_counted_on_their_own():
    # Two mornings: the first can't be told, and the second still can.
    def at(day, minute):
        return datetime(2027, 1, day, 8, minute)
    pours = [{'id': n, 'ended_at': at(day, minute), 'out_g': 36.0} for n, day, minute in ((1, 1, 20), (2, 1, 26), (3, 2, 20))]
    shots = [{'id': n, 'pulled_at': at(day, 40), 'total_s': None, 'out_g': 36.0} for n, day in ((7, 1), (8, 2))]
    assert espresso_pours.match(pours, shots) == [(3, 8)]


##### a shot changed or deleted #####

def test_a_deleted_shot_frees_its_pour_for_another(admin, log, send, save):     # noqa: F811
    send(_pour('08:30:23'))
    first, again = save('08:30:22'), save('08:30:22')
    admin.post('/espresso/delete', data={'id': first})
    assert _given(log) == [(40.5, again)]
    admin.post('/espresso/delete', data={'id': again})
    assert _given(log) == [(40.5, None)]


def test_a_shot_moved_to_another_time_is_matched_again(log, send, save):        # noqa: F811
    send(_pour('08:30:23', grams=40))
    send(_pour('08:38:23', grams=41))
    shot = save('08:30:22')
    save('08:38:22', id=str(shot))
    assert _given(log) == [(40, None), (41, shot)]
    save('10:00:22', id=str(shot))
    assert _given(log) == [(40, None), (41, None)]
    # Changing anything else leaves its pour alone.
    save('08:30:22', id=str(shot))
    save('08:30:22', id=str(shot), out_g='30', total_s='', flow_s='')
    assert _given(log) == [(40, shot), (41, None)]


def test_grams_put_right_later_find_the_pour(log, send, save):      # noqa: F811
    send(_pour('08:30:23', grams=36))
    shot = save('08:40', out_g='63', **TYPED)
    assert _given(log) == [(36, None)]
    save('08:40', id=str(shot), out_g='36', **TYPED)
    assert _given(log) == [(36, shot)]


##### when it goes wrong #####

def test_shots_are_saved_changed_and_deleted_without_the_table(admin, log, save, monkeypatch):      # noqa: F811
    said = []
    monkeypatch.setattr(route.alerts, 'alert_throttled', lambda check, **fields: said.append(check))
    log.conn.execute('DROP TABLE espresso_pours')
    shot = save('08:30:22')
    save('08:31:22', id=str(shot), notes='moved')
    assert log.shots()[-1]['notes'] == 'moved'
    assert admin.post('/espresso/delete', data={'id': shot}).status_code == 302
    assert [s['id'] for s in log.shots()] == [1] and said == ['espresso_pours_failed'] * 3


def test_a_moved_shot_lets_go_of_its_pour_even_when_finding_another_fails(log, send, save, monkeypatch):       # noqa: F811
    monkeypatch.setattr(route.alerts, 'alert_throttled', lambda *args, **fields: None)
    send(_pour('08:30:23', grams=40))
    send(_pour('08:38:23', grams=41))
    shot = save('08:30:22')
    log.fail = 'NOT IN (SELECT id FROM espresso_shots)'
    save('08:38:22', id=str(shot))
    assert _given(log) == [(40, None), (41, None)]
    log.fail = None
    send(_pour('10:00:00'))
    assert _given(log)[:2] == [(40, None), (41, shot)]


def test_a_shot_isnt_moved_when_its_pour_cant_be_freed(admin, log, send, save):     # noqa: F811
    send(_pour('08:30:23'))
    shot = save('08:30:22')
    log.fail = 'SET shot_id = NULL WHERE shot_id = %s'
    form = {**FORM, 'id': str(shot), 'pulled_at': '2026-12-31T10:00:22'}
    assert admin.post('/espresso/log', data=form).status_code == 500
    assert log.shots()[-1]['pulled_at'] == datetime(2026, 12, 31, 8, 30, 22) and _given(log) == [(40.5, shot)]


def test_a_pour_is_kept_when_finding_its_shot_fails(log, send, save, monkeypatch):      # noqa: F811
    monkeypatch.setattr(route.alerts, 'alert_throttled', lambda *args, **fields: None)
    save('08:30:22')
    log.fail = 'SET shot_id = %s'
    assert send(_pour('08:30:23')) == 200 and _given(log) == [(40.5, None)]
    # The next pour or shot puts it right.
    log.fail = None
    send(_pour('10:00:00'))
    assert _given(log) == [(40.5, 2), (40.5, None)]
