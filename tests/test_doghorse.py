"""DogHorse (functions/doghorse.py, routes/doghorse.py): the scoring, the
puzzle checker, the page's puzzle and score requests, and /doghorse_admin.

Nothing here reaches a real database: secret_pass points at the production
JawsDB. db_cursor is swapped for an in-memory doghorse_puzzles (FakeTable)
that answers only the statements the route sends. The puzzles are the demo's
and the How to play's own examples, never ones queued for players: the repo
is public.
"""

import json
import math
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from urllib.parse import unquote_plus

import pytest

from functions import doghorse as dh
from test_blossom import _admin_headers

SETS = ['dog puppy horse saddle rocket', 'cow milk butter cheese rocket']
# The test clock: 18:00 UTC on 2026-12-10, so the live days (today somewhere)
# are 12-10 and 12-11, and a player may still finish 12-09's.
NOW = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
TODAY, LATEST = date(2026, 12, 10), date(2026, 12, 11)


@pytest.fixture(scope='module')
def word_data():
    from routes import chainle, semantle
    return chainle.get_data(), semantle.get_data()


@pytest.fixture(scope='module')
def verdicts(word_data):
    cd, sd = word_data
    return {s: dh.check(s.split(), cd, sd) for s in SETS}


##### the math #####

def _turned(points, angle, flip, scale, shift):
    c, s = math.cos(angle), math.sin(angle)
    out = []
    for x, y in points:
        x, y = x - 0.5, (y - 0.5) * flip
        out.append((0.5 + scale * (c * x - s * y) + shift[0], 0.5 + scale * (s * x + c * y) + shift[1]))
    return out


def test_turning_flipping_sizing_or_moving_a_map_keeps_its_score(verdicts):
    p = verdicts[SETS[0]]['puzzle']
    ref = p['refs'][2]
    # Not the answer: PUPPY and ROCKET swapped, so marks show too.
    mine = [tuple(pt) for pt in ref]
    mine[1], mine[4] = mine[4], mine[1]
    base = dh.score(mine, p['nb'], p['w2v'], 5, ref)
    assert base['score'] < 100 and set(base['marks']) != {'ok'}
    for angle, flip, scale, shift in ((0.7, 1, 1.0, (0, 0)), (2.1, -1, 0.6, (0.05, -0.03)),
                                     (-1.2, -1, 0.35, (-0.1, 0.1))):
        assert dh.score(_turned(mine, angle, flip, scale, shift), p['nb'], p['w2v'], 5, ref) == base


TRIANGLE = [0.6, 0.3, 0.0] + [0.0] * 7   # line 0 closest, line 2 farthest


def _triangle(a, b, c):
    """Three points whose lines 0, 1, 2 (PAIRS order) are a, b, c long."""
    x = (a * a + b * b - c * c) / (2 * a)
    return [(0.0, 0.0), (a, 0.0), (x, math.sqrt(b * b - x * x))]


def test_exaggerating_costs_nothing():
    # Lines in the data's order with room to spare score 100, however
    # stretched; a map drawn the data's own size scores 100 too.
    for lengths in ((0.2, 0.5, 0.68), (0.05, 0.15, 0.198), (0.4, 0.62, 0.95)):
        assert dh.score(_triangle(*lengths), TRIANGLE, None, 3, None)['score'] == 100, lengths


def test_the_wrong_order_scores_less_and_marks_both_lines():
    reply = dh.score(_triangle(0.6, 0.4, 0.9), TRIANGLE, None, 3, None)
    assert reply['score'] < 100
    assert reply['marks'][0] == 'shorter' and reply['marks'][1] == 'longer'


def test_a_near_miss_earns_part_of_a_comparison():
    # Line 0 should be shortest. Drawn level with line 1 it earns half of
    # that comparison, not nothing; drawn the wrong way by a lot, nothing.
    level = dh.score(_triangle(0.5, 0.5, 0.95), TRIANGLE, None, 3, None)['score']
    wrong = dh.score(_triangle(0.9, 0.3, 0.95), TRIANGLE, None, 3, None)['score']
    assert 0 < wrong < level < 100


def test_a_near_tie_is_never_scored():
    tie = [0.5, 0.46, 0.0] + [0.0] * 7   # lines 0 and 1 differ by less than GAP
    assert dh.score(_triangle(0.4, 0.3, 0.65), tie, None, 3, None)['score'] == 100
    assert dh.score(_triangle(0.3, 0.4, 0.65), tie, None, 3, None)['score'] == 100


def test_a_comparison_word2vec_reverses_is_never_scored():
    w2v = [0.2, 0.5, 0.0] + [0.0] * 7    # word2vec has line 1 closer than line 0
    assert all({r.shorter, r.longer} != {0, 1} for r in dh.rules(TRIANGLE, w2v, 3))
    assert any({r.shorter, r.longer} == {0, 1} for r in dh.rules(TRIANGLE, None, 3))


def test_the_answer_map_is_shown_at_the_players_size_however_far_off(verdicts):
    # Least squares would shrink the answer to a dot under a map that looks
    # nothing like it; the reveal keeps it as big as the player's own.
    ref = verdicts[SETS[0]]['puzzle']['refs'][2]
    mine = [(0.1, 0.1), (0.9, 0.9), (0.1, 0.9), (0.9, 0.1), (0.5, 0.5)]

    def spread(points):
        cx = sum(p[0] for p in points) / len(points)
        cy = sum(p[1] for p in points) / len(points)
        return math.sqrt(sum((p[0] - cx) ** 2 + (p[1] - cy) ** 2 for p in points))

    assert spread(dh.align(ref, mine)) == pytest.approx(spread(mine), rel=1e-3)


def test_every_reference_map_scores_100_in_its_round(verdicts):
    for s, v in verdicts.items():
        assert v['ok'], (s, v['errors'])
        p = v['puzzle']
        for i, n in enumerate(dh.ROUND_SIZES):
            assert dh.score(p['refs'][i], p['nb'], p['w2v'], n, p['refs'][i])['score'] == 100, (s, n)


def test_random_dragging_scores_low_and_never_100_in_the_last_round(verdicts):
    import random
    rng = random.Random(4)
    p = verdicts[SETS[0]]['puzzle']
    scores = []
    for _ in range(200):
        pts = [(rng.uniform(0.06, 0.94), rng.uniform(0.06, 0.94)) for _ in range(5)]
        if min(dh.line_lengths(pts, 5)) >= dh.MIN_SPACING:
            scores.append(dh.score(pts, p['nb'], p['w2v'], 5, p['refs'][2])['score'])
    assert sum(scores) / len(scores) < 45 and max(scores) < 100


@pytest.mark.parametrize('points', [
    None, [], [[0.1, 0.1]] * 2, [[0.1, 0.1], [0.5, 0.5], [0.9]],
    [[0.1, 0.1], [0.5, 0.5], [1.2, 0.5]], [[0.1, 0.1], [0.5, 0.5], [True, 0.5]],
    [[0.1, 0.1], [0.5, 0.5], ['0.9', 0.5]], [[0.1, 0.1], [0.5, 0.5], [0.51, 0.51]],
    [[0.1, 0.1], [0.5, 0.5], [[0.9], 0.5]],
])
def test_bad_points_are_refused(points):
    with pytest.raises(ValueError):
        dh.board_points(points, 3)


def test_a_pasted_line_reads_its_words_and_optional_day():
    assert dh.parse_line(' Dog, PUPPY | horse  saddle rocket ') == (None, ['dog', 'puppy', 'horse', 'saddle', 'rocket'])
    assert dh.parse_line('2026-12-24: dog puppy horse saddle rocket') == \
        ('2026-12-24', ['dog', 'puppy', 'horse', 'saddle', 'rocket'])


@pytest.mark.parametrize('words,fragment', [
    ('dog puppy horse saddle', 'needs 5 words'),
    ('dog puppy horse saddle lightning', '3 to 8 letters'),
    ('dog puppy horse saddle dog', 'in twice'),
    ('dog puppy horse saddle zzqxv', "isn't in the word data"),
    ('dogs puppy horse saddle rocket', 'is a plural'),
    ('run running horse saddle rocket', 'share a root'),
    # Three close words open the day: a judgment call, not a warm-up.
    ('tea coffee cup trophy winner', 'round 1: the first three need one clearly unrelated pair'),
])
def test_the_checker_turns_down_unfair_sets(word_data, words, fragment):
    v = dh.check(words.split(), *word_data)
    assert not v['ok'] and v['puzzle'] is None
    assert any(fragment in e for e in v['errors']), v['errors']


##### the routes #####

class FakeTable:
    """doghorse_puzzles in memory: play_day -> (words, puzzle JSON)."""

    def __init__(self):
        self.rows = {}
        self.saved = None
        self.statements = []

    def add(self, day, words, puzzle):
        self.rows[day] = (words, json.dumps(puzzle))

    @contextmanager
    def cursor(self):
        yield self, _Cursor(self)

    def commit(self):
        self.saved = None


class _Cursor:
    def __init__(self, table):
        self.t, self.result, self.rowcount = table, [], 0

    def execute(self, sql, params=()):
        s = ' '.join(sql.split())
        self.t.statements.append(s)
        rows = self.t.rows
        if s == 'START TRANSACTION':
            self.t.saved = dict(rows)
        elif s == 'ROLLBACK':
            rows.clear()
            rows.update(self.t.saved)
        elif s == 'SELECT play_day, words, puzzle FROM doghorse_puzzles WHERE play_day = %s':
            self.result = [(params[0], *rows[params[0]])] if params[0] in rows else []
        elif s == 'SELECT play_day FROM doghorse_puzzles WHERE play_day < %s ORDER BY play_day':
            self.result = [(d,) for d in sorted(rows) if d < params[0]]
        elif s == 'SELECT MIN(play_day) FROM doghorse_puzzles':
            self.result = [(min(rows) if rows else None,)]
        elif s == 'SELECT play_day, words FROM doghorse_puzzles WHERE play_day >= %s ORDER BY play_day':
            self.result = [(d, rows[d][0]) for d in sorted(rows) if d >= params[0]]
        elif s.startswith('INSERT INTO doghorse_puzzles (play_day, words, puzzle, created_at) VALUES'):
            day, words, puzzle, _created = params
            if day in rows or any(w == words for w, _p in rows.values()):
                raise RuntimeError('Duplicate entry')
            rows[day] = (words, puzzle)
        elif s == 'DELETE FROM doghorse_puzzles WHERE play_day = %s':
            self.rowcount = 1 if rows.pop(params[0], None) else 0
        elif s == 'UPDATE doghorse_puzzles SET play_day = %s WHERE play_day = %s':
            new, old = params
            self.rowcount = 0
            if old in rows:
                if new in rows:
                    raise RuntimeError('Duplicate entry')
                rows[new] = rows.pop(old)
                self.rowcount = 1
        else:
            raise AssertionError(f'unexpected SQL: {s}')

    def fetchall(self):
        return list(self.result)


@pytest.fixture
def table(monkeypatch):
    import routes.doghorse as rt
    t = FakeTable()
    monkeypatch.setattr(rt, 'db_cursor', t.cursor)
    monkeypatch.setattr(rt, '_utc_now', lambda: NOW)
    return t


def _queue(table, verdicts, day, s=SETS[0]):
    table.add(day, s, verdicts[s]['puzzle'])


def _score(client, day, rnd, points, words):
    return client.post('/doghorse/score', json={'day': day.isoformat(), 'round': rnd, 'words': words,
                                               'points': points})


def test_the_page_loads_and_stays_out_of_search_while_a_playtest(client, monkeypatch):
    import routes.doghorse as rt
    monkeypatch.setattr(rt, 'LISTED', False)
    html = client.get('/doghorse').get_data(as_text=True)
    assert '<meta name="robots" content="noindex">' in html
    monkeypatch.setattr(rt, 'LISTED', True)
    assert 'content="noindex"' not in client.get('/doghorse').get_data(as_text=True)


def test_a_puzzle_sends_its_words_and_never_the_answer(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    reply = client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').get_json()
    assert reply['words'] == SETS[0].split() and reply['replay'] is False
    assert set(reply) == {'day', 'number', 'words', 'replay'}


def test_puzzle_numbers_count_from_the_first_day_ever_queued(client, table, verdicts):
    _queue(table, verdicts, TODAY - timedelta(days=9), SETS[1])
    _queue(table, verdicts, TODAY)
    assert client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').get_json()['number'] == 10


def test_no_one_can_ask_for_a_day_ahead_of_every_time_zone(client, table, verdicts):
    _queue(table, verdicts, LATEST + timedelta(days=1))
    for day in (LATEST + timedelta(days=1), TODAY - timedelta(days=2)):
        assert client.get(f'/doghorse/puzzle?day={day.isoformat()}').status_code == 400, day
    for bad in ('', 'tomorrow', '2026-13-01'):
        assert client.get(f'/doghorse/puzzle?day={bad}').status_code == 400, bad


def test_a_day_with_no_puzzle_replays_an_older_one(client, table, verdicts):
    _queue(table, verdicts, TODAY - timedelta(days=90))
    _queue(table, verdicts, TODAY - timedelta(days=80), SETS[1])
    first = client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').get_json()
    again = client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').get_json()
    assert first['replay'] is True and first['words'] == again['words']


def test_no_puzzle_or_no_database_never_breaks_the_page(client, table, monkeypatch):
    assert client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').status_code == 404
    import routes.doghorse as rt

    def down():
        raise RuntimeError('database down')

    monkeypatch.setattr(rt, 'db_cursor', down)
    monkeypatch.setattr(rt, '_puzzle_cache', {})
    assert client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').status_code == 503
    assert client.get('/doghorse').status_code == 200


def test_rounds_1_and_2_score_without_the_answer_map(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    p = verdicts[SETS[0]]['puzzle']
    for rnd in (1, 2):
        reply = _score(client, TODAY, rnd, p['refs'][rnd - 1], SETS[0].split()).get_json()
        assert reply['score'] == 100 and set(reply['marks']) == {'ok'}
        assert set(reply) == {'score', 'marks'}


def test_the_last_round_shows_the_answer_map_over_the_players(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    p = verdicts[SETS[0]]['puzzle']
    mine = [[round(0.2 + 0.6 * y, 4), round(0.2 + 0.6 * x, 4)] for x, y in p['refs'][2]]   # a flip of the answer
    reply = _score(client, TODAY, 3, mine, SETS[0].split()).get_json()
    assert reply['score'] == 100 and len(reply['marks']) == 10
    assert max(math.dist(a, b) for a, b in zip(reply['reference'], mine)) < 0.01
    assert reply['closest'] == [0, 1]   # DOG-PUPPY


@pytest.mark.parametrize('body', [
    {'round': 4}, {'round': True}, {'round': '1'}, {'round': 1.0}, {'points': [[0.1, 0.1], [0.5, 0.5]]},
    {'points': [[0.1, 0.1], [0.5, 0.5], [0.5, 0.52]]}, {'points': [[0.1, 0.1], [0.5, 0.5], [2, 0.5]]},
    {'day': '2026-12-25'},
])
def test_a_bad_score_request_is_a_400(client, table, verdicts, body):
    _queue(table, verdicts, TODAY)
    sent = {'day': TODAY.isoformat(), 'round': 1, 'words': SETS[0].split(),
            'points': [[0.2, 0.2], [0.5, 0.8], [0.8, 0.2]]}
    sent.update(body)
    assert client.post('/doghorse/score', json=sent).status_code == 400


def test_a_score_body_that_is_not_an_object_is_a_400(client, table):
    for body in ('[1, 2]', 'null', '"x"', '[' * 5000):
        resp = client.post('/doghorse/score', data=body, content_type='application/json')
        assert resp.status_code == 400


def test_a_puzzle_changed_under_the_player_is_a_409(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    resp = _score(client, TODAY, 1, [[0.2, 0.2], [0.5, 0.8], [0.8, 0.2]], SETS[1].split())
    assert resp.status_code == 409


##### admin #####

def test_check_shows_each_lines_verdict_and_queues_nothing(client, table, monkeypatch):
    html = client.post('/doghorse_admin/check', data={'lines': f'{SETS[0]}\ndogs puppy horse saddle rocket'},
                       headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'OK' in html and 'is a plural' in html
    assert table.rows == {}


def test_adding_queues_the_next_free_days_after_every_live_day(client, table, verdicts, monkeypatch):
    _queue(table, verdicts, LATEST + timedelta(days=1), SETS[1])
    resp = client.post('/doghorse_admin/add', data={'line': [SETS[0]]}, headers=_admin_headers(monkeypatch))
    assert resp.status_code == 302
    assert table.rows[LATEST + timedelta(days=2)][0] == SETS[0]
    stored = json.loads(table.rows[LATEST + timedelta(days=2)][1])
    assert set(stored) == {'nb', 'w2v', 'refs'} and len(stored['refs']) == 3


def test_adding_checks_every_line_again(client, table, monkeypatch):
    resp = client.post('/doghorse_admin/add', data={'line': ['dogs puppy horse saddle rocket']},
                       headers=_admin_headers(monkeypatch))
    assert resp.status_code == 302 and table.rows == {}


def test_a_pinned_day_must_be_free_and_not_passed(client, table, verdicts, monkeypatch):
    _queue(table, verdicts, date(2026, 12, 24), SETS[1])
    headers = _admin_headers(monkeypatch)
    for line in (f'2026-12-24 {SETS[0]}', f'2026-12-01 {SETS[0]}'):
        client.post('/doghorse_admin/add', data={'line': [line]}, headers=headers)
    assert sorted(table.rows) == [date(2026, 12, 24)]
    client.post('/doghorse_admin/add', data={'line': [f'2026-12-25 {SETS[0]}']}, headers=headers)
    assert table.rows[date(2026, 12, 25)][0] == SETS[0]


def test_a_live_day_cant_be_removed_or_swapped(client, table, verdicts, monkeypatch):
    _queue(table, verdicts, LATEST)
    _queue(table, verdicts, LATEST + timedelta(days=3), SETS[1])
    headers = _admin_headers(monkeypatch)
    client.post('/doghorse_admin/remove', data={'day': LATEST.isoformat()}, headers=headers)
    client.post('/doghorse_admin/swap', data={'day': LATEST.isoformat(),
                                              'other': (LATEST + timedelta(days=3)).isoformat()}, headers=headers)
    assert table.rows[LATEST][0] == SETS[0] and table.rows[LATEST + timedelta(days=3)][0] == SETS[1]


def test_a_puzzle_can_move_onto_a_live_day_only_while_it_has_none(client, table, verdicts, monkeypatch):
    # James's first-day test: today has no puzzle, so nobody can be partway
    # through one, and a queued puzzle may move onto it.
    later = LATEST + timedelta(days=2)
    _queue(table, verdicts, later)
    headers = _admin_headers(monkeypatch)
    resp = client.post('/doghorse_admin/swap', data={'day': later.isoformat(), 'other': TODAY.isoformat()},
                       headers=headers)
    assert 'Moved' in resp.headers['Location']
    assert table.rows[TODAY][0] == SETS[0] and later not in table.rows
    assert client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').get_json()['words'] == SETS[0].split()
    # Now today has a puzzle: nothing may move onto it, or off it.
    _queue(table, verdicts, later, SETS[1])
    client.post('/doghorse_admin/swap', data={'day': later.isoformat(), 'other': TODAY.isoformat()},
                headers=headers)
    assert table.rows[TODAY][0] == SETS[0] and table.rows[later][0] == SETS[1]
    # A day that has passed everywhere takes nothing either.
    client.post('/doghorse_admin/swap', data={'day': later.isoformat(),
                                              'other': (TODAY - timedelta(days=1)).isoformat()}, headers=headers)
    assert table.rows[later][0] == SETS[1]


def test_days_still_to_come_can_be_swapped_and_removed(client, table, verdicts, monkeypatch):
    a, b, empty = LATEST + timedelta(days=1), LATEST + timedelta(days=2), LATEST + timedelta(days=5)
    _queue(table, verdicts, a)
    _queue(table, verdicts, b, SETS[1])
    headers = _admin_headers(monkeypatch)
    client.post('/doghorse_admin/swap', data={'day': a.isoformat(), 'other': b.isoformat()}, headers=headers)
    assert table.rows[a][0] == SETS[1] and table.rows[b][0] == SETS[0]
    client.post('/doghorse_admin/swap', data={'day': b.isoformat(), 'other': empty.isoformat()}, headers=headers)
    assert b not in table.rows and table.rows[empty][0] == SETS[0]
    client.post('/doghorse_admin/remove', data={'day': a.isoformat()}, headers=headers)
    assert a not in table.rows


def test_the_admin_page_lists_the_queue(client, table, verdicts, monkeypatch):
    _queue(table, verdicts, LATEST + timedelta(days=1))
    html = client.get('/doghorse_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert SETS[0] in html


##### test play #####

def _config_of(html):
    """The game page's CFG, as its script gets it."""
    return json.loads(re.search(r'const CFG = (\{.*?\});\n', html).group(1))


def test_test_play_needs_the_password(client, table):
    assert client.get('/doghorse_admin/try').status_code == 401
    assert client.post('/doghorse_admin/try/score', json={}).status_code == 401


def test_the_real_game_page_is_never_in_test_play(client):
    assert _config_of(client.get('/doghorse').get_data(as_text=True))['test'] is None


def test_test_play_runs_any_queued_day_as_often_as_you_like(client, table, verdicts, monkeypatch):
    ahead = LATEST + timedelta(days=30)
    _queue(table, verdicts, ahead)
    headers = _admin_headers(monkeypatch)
    html = client.get(f'/doghorse_admin/try?day={ahead.isoformat()}', headers=headers).get_data(as_text=True)
    assert _config_of(html)['test']['key'] == {'day': ahead.isoformat()}
    p = verdicts[SETS[0]]['puzzle']
    for _ in range(2):   # the same round again: nothing is locked or saved
        reply = client.post('/doghorse_admin/try/score', headers=headers,
                            json={'day': ahead.isoformat(), 'round': 3, 'points': p['refs'][2]}).get_json()
        assert reply['score'] == 100 and len(reply['reference']) == 5
    assert not [s for s in table.statements if s.split()[0] in ('INSERT', 'UPDATE', 'DELETE')]


def test_test_play_with_no_day_opens_the_current_or_next_puzzle(client, table, verdicts, monkeypatch):
    headers = _admin_headers(monkeypatch)
    resp = client.get('/doghorse_admin/try', headers=headers)
    assert resp.status_code == 200 and _config_of(resp.get_data(as_text=True))['test']['words'] is None
    _queue(table, verdicts, LATEST + timedelta(days=3))
    html = client.get('/doghorse_admin/try', headers=headers).get_data(as_text=True)
    assert _config_of(html)['test']['words'] == SETS[0].split()


def test_test_play_takes_any_five_words_that_pass_the_check(client, table, monkeypatch):
    headers = _admin_headers(monkeypatch)
    html = client.get(f'/doghorse_admin/try?words={SETS[1]}', headers=headers).get_data(as_text=True)
    assert _config_of(html)['test']['key'] == {'words': SETS[1].split()}
    reply = client.post('/doghorse_admin/try/score', headers=headers,
                        json={'words': SETS[1].split(), 'round': 1, 'points': [[0.2, 0.2], [0.3, 0.25], [0.8, 0.7]]})
    assert reply.status_code == 200 and 0 <= reply.get_json()['score'] <= 100
    bad = client.get('/doghorse_admin/try?words=dogs puppy horse saddle rocket', headers=headers)
    assert bad.status_code == 302 and 'plural' in unquote_plus(bad.headers['Location'])
    assert table.rows == {}


def test_a_bad_test_play_score_is_a_400(client, table, monkeypatch):
    headers = _admin_headers(monkeypatch)
    points = [[0.2, 0.2], [0.5, 0.8], [0.8, 0.2]]
    for body in ({'day': '2026-12-30', 'round': 1, 'points': points},
                 {'words': 'dog puppy', 'round': 1, 'points': points},
                 {'round': 1, 'points': points}):
        assert client.post('/doghorse_admin/try/score', json=body, headers=headers).status_code == 400, body


##### master-word puzzles (test play only for now) #####

MASTER = 'dog | puppy rocket | cat kitten leash | horse saddle wolf barn'


@pytest.fixture(scope='module')
def master_verdict(word_data):
    _day, word, groups = dh.parse_master(MASTER)
    return dh.check_master(word, groups, *word_data)


def test_a_master_line_reads_its_word_and_each_rounds_new_words():
    assert dh.parse_master(MASTER) == (None, 'dog', [['puppy', 'rocket'], ['cat', 'kitten', 'leash'],
                                                     ['horse', 'saddle', 'wolf', 'barn']])
    # A five-word line split by | is still a five-word line.
    assert dh.parse_master('dog | puppy | horse | saddle | rocket') is None
    assert dh.parse_master('dog | puppy rocket | cat kitten | horse saddle wolf barn') is None


def test_a_fair_master_puzzle_passes_and_each_round_can_score_100(master_verdict):
    assert master_verdict['ok'], master_verdict['errors']
    rounds = master_verdict['puzzle']['rounds']
    assert [rp['words'][0] for rp in rounds] == ['dog'] * 3
    assert [len(rp['words']) for rp in rounds] == [3, 4, 5]
    for rp in rounds:
        n = len(rp['words'])
        assert dh.score(rp['ref'], rp['nb'], rp['w2v'], n, rp['ref'])['score'] == 100


def test_a_master_puzzle_with_a_word_twice_is_turned_down(word_data):
    v = dh.check_master('dog', [['puppy', 'rocket'], ['cat', 'kitten', 'puppy'],
                                ['horse', 'saddle', 'wolf', 'barn']], *word_data)
    assert not v['ok'] and 'a word is in twice' in v['errors']


def test_the_answer_map_keeps_the_master_word_where_the_player_has_it(master_verdict):
    ref = master_verdict['puzzle']['rounds'][2]['ref']
    mine = [(0.5, 0.5), (0.2, 0.3), (0.8, 0.2), (0.7, 0.8), (0.3, 0.75)]
    assert dh.align(ref, mine, anchor=0)[0] == pytest.approx([0.5, 0.5], abs=1e-3)


def test_test_play_runs_a_master_word_puzzle_round_by_round(client, table, master_verdict, monkeypatch):
    headers = _admin_headers(monkeypatch)
    html = client.get(f'/doghorse_admin/try?words={MASTER}', headers=headers).get_data(as_text=True)
    test = _config_of(html)['test']
    assert test['format'] == 'master' and test['master'] == 'dog'
    assert test['rounds'] == [['dog', 'puppy', 'rocket'], ['dog', 'cat', 'kitten', 'leash'],
                              ['dog', 'horse', 'saddle', 'wolf', 'barn']]
    for rnd, rp in enumerate(master_verdict['puzzle']['rounds'], start=1):
        # Every round is a board of its own, so every round shows its answer.
        reply = client.post('/doghorse_admin/try/score', headers=headers,
                            json={'master': test['key']['master'], 'round': rnd, 'points': rp['ref']}).get_json()
        assert reply['score'] == 100 and len(reply['reference']) == len(rp['words'])
        assert reply['reference'][0] == pytest.approx(rp['ref'][0], abs=1e-3)
    assert table.rows == {}


def test_master_lines_are_checked_but_never_queued(client, table, monkeypatch):
    headers = _admin_headers(monkeypatch)
    html = client.post('/doghorse_admin/check', data={'lines': MASTER}, headers=headers).get_data(as_text=True)
    assert 'test play only' in html and 'name="line"' not in html
    client.post('/doghorse_admin/add', data={'line': [MASTER]}, headers=headers)
    assert table.rows == {}
