"""DogHorse (functions/doghorse.py, routes/doghorse.py): the scoring, the
puzzle checker, the page's puzzle and score requests, and /doghorse_admin.

Nothing here reaches a real database: secret_pass points at the production
JawsDB. db_cursor is swapped for an in-memory doghorse_puzzles (FakeTable)
that answers only the statements the route sends. The puzzles are the How to
play's own examples, never ones queued for players: the repo is public.
"""

import copy
import json
import math
import re
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from urllib.parse import unquote_plus

import pytest

from functions import doghorse as dh
from test_blossom import _admin_headers

PUZZLES = ['dog | puppy rocket | cat kitten leash | horse saddle wolf barn',
           'cow | milk rocket | butter cheese cream | farm barn field grass']
# The test clock: 18:00 UTC on 2026-12-10, so the live days (today somewhere)
# are 12-10 and 12-11, and a player may still finish 12-09's.
NOW = datetime(2026, 12, 10, 18, 0, tzinfo=timezone.utc)
TODAY, LATEST = date(2026, 12, 10), date(2026, 12, 11)


def _check(line, word_data):
    _day, key, groups = dh.parse_line(line)
    return dh.check(key, groups, *word_data)


@pytest.fixture(scope='module')
def word_data():
    from routes import chainle, semantle
    return chainle.get_data(), semantle.get_data()


@pytest.fixture(scope='module')
def verdicts(word_data):
    return {line: _check(line, word_data) for line in PUZZLES}


def _last_round(verdicts, line=PUZZLES[0]):
    """The puzzle's round 3: the key word and four new words."""
    return verdicts[line]['puzzle']['rounds'][2]


##### the math #####

def _turned(points, angle, flip, scale, shift):
    c, s = math.cos(angle), math.sin(angle)
    out = []
    for x, y in points:
        x, y = x - 0.5, (y - 0.5) * flip
        out.append((0.5 + scale * (c * x - s * y) + shift[0], 0.5 + scale * (s * x + c * y) + shift[1]))
    return out


def test_turning_flipping_sizing_or_moving_a_map_keeps_its_score(verdicts):
    rp = _last_round(verdicts)
    # Not the answer: DOG and BARN swapped, so marks show too.
    mine = [tuple(pt) for pt in rp['ref']]
    mine[0], mine[4] = mine[4], mine[0]
    base = dh.score(mine, rp['nb'], rp['w2v'], 5, rp['ref'])
    assert base['score'] < 100 and set(base['marks']) != {'ok'}
    for angle, flip, scale, shift in ((0.7, 1, 1.0, (0, 0)), (2.1, -1, 0.6, (0.05, -0.03)),
                                     (-1.2, -1, 0.35, (-0.1, 0.1))):
        turned = _turned(mine, angle, flip, scale, shift)
        assert dh.score(turned, rp['nb'], rp['w2v'], 5, rp['ref']) == base


TRIANGLE = [0.6, 0.3, 0.0]   # line 0 closest, line 2 farthest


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


def test_a_line_pulled_both_ways_gets_no_arrow():
    # Line 1 should sit between lines 0 and 2; drawn the other way round, it's
    # both too short and too long, so no arrow would help.
    marks = dh.score(_triangle(0.9, 0.6, 0.35), TRIANGLE, None, 3, None)['marks']
    assert marks == ['shorter', 'ok', 'longer']


def test_a_near_tie_is_never_scored():
    tie = [0.5, 0.46, 0.0]   # lines 0 and 1 differ by less than GAP
    assert dh.score(_triangle(0.4, 0.3, 0.65), tie, None, 3, None)['score'] == 100
    assert dh.score(_triangle(0.3, 0.4, 0.65), tie, None, 3, None)['score'] == 100
    # Exactly GAP apart at the cosines' stored precision is a tie too; just past it isn't.
    assert all({r.shorter, r.longer} != {0, 1} for r in dh.rules([0.38, 0.30, 0.0], None, 3))
    assert any({r.shorter, r.longer} == {0, 1} for r in dh.rules([0.3801, 0.30, 0.0], None, 3))


def test_a_comparison_word2vec_reverses_is_never_scored():
    w2v = [0.2, 0.5, 0.0]    # word2vec has line 1 closer than line 0
    assert all({r.shorter, r.longer} != {0, 1} for r in dh.rules(TRIANGLE, w2v, 3))
    assert any({r.shorter, r.longer} == {0, 1} for r in dh.rules(TRIANGLE, None, 3))


def test_the_answer_map_is_shown_at_the_players_size_however_far_off(verdicts):
    # Least squares would shrink the answer to a dot under a map that looks
    # nothing like it; the reveal keeps it as big as the player's own.
    ref = _last_round(verdicts)['ref']
    mine = [(0.1, 0.1), (0.9, 0.9), (0.1, 0.9), (0.9, 0.1), (0.5, 0.5)]

    def spread(points):
        cx = sum(p[0] for p in points) / len(points)
        cy = sum(p[1] for p in points) / len(points)
        return math.sqrt(sum((p[0] - cx) ** 2 + (p[1] - cy) ** 2 for p in points))

    assert spread(dh.align(ref, mine)) == pytest.approx(spread(mine), rel=1e-3)


def test_the_answer_map_keeps_the_key_word_where_the_player_has_it(verdicts):
    ref = _last_round(verdicts)['ref']
    mine = [(0.5, 0.5), (0.2, 0.3), (0.8, 0.2), (0.7, 0.8), (0.3, 0.75)]
    assert dh.align(ref, mine, anchor=0)[0] == pytest.approx([0.5, 0.5], abs=1e-3)


def test_every_reference_map_scores_100_in_its_round(verdicts):
    for line, v in verdicts.items():
        assert v['ok'], (line, v['errors'])
        for rp in v['puzzle']['rounds']:
            n = len(rp['words'])
            assert dh.score(rp['ref'], rp['nb'], rp['w2v'], n, rp['ref'])['score'] == 100, (line, n)


def test_random_dragging_scores_low_and_never_100_in_the_last_round(verdicts):
    import random
    rng = random.Random(4)
    rp = _last_round(verdicts)
    scores = []
    for _ in range(200):
        pts = [(rng.uniform(0.06, 0.94), rng.uniform(0.06, 0.94)) for _ in range(5)]
        if min(dh.line_lengths(pts, 5)) >= dh.MIN_SPACING:
            scores.append(dh.score(pts, rp['nb'], rp['w2v'], 5, rp['ref'])['score'])
    assert sum(scores) / len(scores) < 45 and max(scores) < 100


@pytest.mark.parametrize('points', [
    None, [], [[0.1, 0.1]] * 2, [[0.1, 0.1], [0.5, 0.5], [0.9]],
    [[0.1, 0.1], [0.5, 0.5], [1.2, 0.5]], [[0.1, 0.1], [0.5, 0.5], [True, 0.5]],
    [[0.1, 0.1], [0.5, 0.5], ['0.9', 0.5]], [[0.1, 0.1], [0.5, 0.5], [0.51, 0.51]],
    [[0.1, 0.1], [0.5, 0.5], [[0.9], 0.5]],
    [[0.1, 0.1], [0.5, 0.5], [10 ** 400, 0.5]],   # too big for a float: still a ValueError
])
def test_bad_points_are_refused(points):
    with pytest.raises(ValueError):
        dh.board_points(points, 3)


##### the checker #####

def test_a_puzzle_line_reads_its_key_word_each_rounds_new_words_and_a_day():
    groups = [['puppy', 'rocket'], ['cat', 'kitten', 'leash'], ['horse', 'saddle', 'wolf', 'barn']]
    assert dh.parse_line(PUZZLES[0]) == (None, 'dog', groups)
    assert dh.parse_line(' 2026-12-24: DOG | puppy, rocket | cat kitten leash | horse saddle wolf barn ') == \
        ('2026-12-24', 'dog', groups)
    assert dh.line_of('dog', groups) == PUZZLES[0]
    # Five words, or the wrong number of new words in a round, aren't a puzzle.
    for line in ('dog puppy horse saddle rocket', 'dog | puppy | horse | saddle | rocket',
                 'dog | puppy rocket | cat kitten | horse saddle wolf barn'):
        assert dh.parse_line(line) is None, line


def test_a_fair_puzzle_passes_and_keeps_its_key_word_on_every_board(verdicts):
    v = verdicts[PUZZLES[0]]
    assert v['ok'], v['errors']
    assert v['line'] == PUZZLES[0] and v['key'] == 'dog'
    assert [rp['words'] for rp in v['puzzle']['rounds']] == [
        ['dog', 'puppy', 'rocket'], ['dog', 'cat', 'kitten', 'leash'], ['dog', 'horse', 'saddle', 'wolf', 'barn']]


@pytest.mark.parametrize('line,fragment', [
    ('dog | puppy rocket | cat kitten leash | horse saddle wolf lightning', '3 to 8 letters'),
    ('dog | puppy rocket | cat kitten puppy | horse saddle wolf barn', 'in twice'),
    ('dog | puppy rocket | cat kitten zzqxv | horse saddle wolf barn', "isn't in the word data"),
    ('dogs | puppy rocket | cat kitten leash | horse saddle wolf barn', 'is a plural'),
    ('run | running rocket | cat kitten leash | horse saddle wolf barn', 'share a root'),
    # Three close words open the day: a judgment call, not a warm-up.
    ('tea | coffee cup | milk sugar kettle | horse saddle wolf barn',
     'round 1: the key word and its first two need one clearly unrelated pair'),
])
def test_the_checker_turns_down_unfair_puzzles(word_data, line, fragment):
    v = _check(line, word_data)
    assert not v['ok'] and v['puzzle'] is None
    assert any(fragment in e for e in v['errors']), v['errors']


def test_round_ones_spread_counts_at_the_cosines_stored_precision():
    # 0.30 - 0.05 is exactly the 0.25 spread round 1 needs; 0.2499 isn't.
    errors = []
    dh._triangle_check([0.30, 0.05, 0.10], errors)
    assert errors == []
    dh._triangle_check([0.30, 0.0501, 0.10], errors)
    assert len(errors) == 1


def test_each_round_needs_its_own_number_of_new_words(word_data):
    v = dh.check('dog', [['puppy'], ['cat', 'kitten', 'leash'], ['horse', 'saddle', 'wolf', 'barn']], *word_data)
    assert not v['ok'] and v['errors'] == ['needs the key word, then 2, 3 and 4 new words']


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


def _queue(table, verdicts, day, line=PUZZLES[0]):
    table.add(day, line, verdicts[line]['puzzle'])


def _score(client, day, rnd, points, line):
    return client.post('/doghorse/score', json={'day': day.isoformat(), 'round': rnd, 'line': line,
                                               'points': points})


ROUND_1 = [[0.2, 0.2], [0.5, 0.8], [0.8, 0.2]]


def test_the_page_loads_and_stays_out_of_search_until_launch(client, monkeypatch):
    # Not indexed yet: noindex, and never in the sitemap, where a noindex
    # page is a Search Console error.
    import routes.doghorse as rt
    if not rt.INDEXED:
        assert '/doghorse<' not in client.get('/sitemap.xml').get_data(as_text=True)
    monkeypatch.setattr(rt, 'INDEXED', False)
    html = client.get('/doghorse').get_data(as_text=True)
    assert '<meta name="robots" content="noindex">' in html
    monkeypatch.setattr(rt, 'INDEXED', True)
    assert 'content="noindex"' not in client.get('/doghorse').get_data(as_text=True)


def test_a_puzzle_sends_its_words_and_never_the_answer(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    reply = client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').get_json()
    assert reply['line'] == PUZZLES[0] and reply['replay'] is False
    assert reply['rounds'] == [['dog', 'puppy', 'rocket'], ['dog', 'cat', 'kitten', 'leash'],
                               ['dog', 'horse', 'saddle', 'wolf', 'barn']]
    assert set(reply) == {'day', 'number', 'line', 'rounds', 'replay'}


def test_puzzle_numbers_count_from_the_first_day_ever_queued(client, table, verdicts):
    _queue(table, verdicts, TODAY - timedelta(days=9), PUZZLES[1])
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
    _queue(table, verdicts, TODAY - timedelta(days=80), PUZZLES[1])
    first = client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').get_json()
    again = client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').get_json()
    assert first['replay'] is True and first['line'] == again['line']


def test_a_replay_stays_put_while_its_day_is_open(client, table, verdicts):
    # Tomorrow somewhere (LATEST) replays an older puzzle. James then moves one
    # onto today, a live day that had none: LATEST's players keep their replay.
    import routes.doghorse as rt
    _queue(table, verdicts, TODAY - timedelta(days=20))
    _queue(table, verdicts, TODAY - timedelta(days=10), PUZZLES[1])
    first = client.get(f'/doghorse/puzzle?day={LATEST.isoformat()}').get_json()
    table.add(TODAY, 'dog | puppy rocket | cat kitten leash | horse saddle wolf house',
              verdicts[PUZZLES[0]]['puzzle'])
    rt._clear_cache()
    again = client.get(f'/doghorse/puzzle?day={LATEST.isoformat()}').get_json()
    assert again['replay'] is True and again['line'] == first['line']


def test_no_puzzle_or_no_database_never_breaks_the_page(client, table, monkeypatch):
    assert client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').status_code == 404
    import routes.doghorse as rt

    def down():
        raise RuntimeError('database down')

    monkeypatch.setattr(rt, 'db_cursor', down)
    monkeypatch.setattr(rt, '_puzzle_cache', {})
    assert client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').status_code == 503
    assert client.get('/doghorse').status_code == 200


def test_a_five_word_set_queued_before_the_key_word_format_is_never_served(client, table):
    # Such a day has no puzzle: the page says so, it never errors.
    table.add(TODAY, 'dog puppy horse saddle rocket', {'nb': [0.5] * 10, 'w2v': None, 'refs': []})
    assert client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').status_code == 404
    assert _score(client, TODAY, 1, ROUND_1, 'dog puppy horse saddle rocket').status_code == 404


def test_every_round_scores_and_shows_its_answer_map(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    for rnd, rp in enumerate(verdicts[PUZZLES[0]]['puzzle']['rounds'], start=1):
        reply = _score(client, TODAY, rnd, rp['ref'], PUZZLES[0]).get_json()
        assert reply['score'] == 100 and set(reply['marks']) == {'ok'}
        assert set(reply) == {'score', 'marks', 'v', 'reference', 'closest', 'farthest'}
        assert len(reply['reference']) == len(rp['words'])


def test_the_answer_map_lies_over_the_players_with_the_key_word_on_theirs(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    rp = _last_round(verdicts)
    mine = [[round(0.2 + 0.6 * y, 4), round(0.2 + 0.6 * x, 4)] for x, y in rp['ref']]   # a flip of the answer
    reply = _score(client, TODAY, 3, mine, PUZZLES[0]).get_json()
    assert reply['score'] == 100 and len(reply['marks']) == 10
    assert max(math.dist(a, b) for a, b in zip(reply['reference'], mine)) < 0.01
    assert reply['reference'][0] == pytest.approx(mine[0], abs=1e-3)
    assert (reply['closest'], reply['farthest']) == dh.extremes(rp['nb'])


@pytest.mark.parametrize('body', [
    {'round': 4}, {'round': True}, {'round': '1'}, {'round': 1.0}, {'points': [[0.1, 0.1], [0.5, 0.5]]},
    {'points': [[0.1, 0.1], [0.5, 0.5], [0.5, 0.52]]}, {'points': [[0.1, 0.1], [0.5, 0.5], [2, 0.5]]},
    {'points': [[0.1, 0.1], [0.5, 0.5], [10 ** 400, 0.5]]}, {'day': '2026-12-25'},
])
def test_a_bad_score_request_is_a_400(client, table, verdicts, body):
    _queue(table, verdicts, TODAY)
    sent = {'day': TODAY.isoformat(), 'round': 1, 'line': PUZZLES[0], 'points': ROUND_1}
    sent.update(body)
    assert client.post('/doghorse/score', json=sent).status_code == 400


def test_a_score_body_that_is_not_an_object_is_a_400(client, table):
    for body in ('[1, 2]', 'null', '"x"', '[' * 5000):
        resp = client.post('/doghorse/score', data=body, content_type='application/json')
        assert resp.status_code == 400


def test_a_puzzle_changed_under_the_player_is_a_409(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    assert _score(client, TODAY, 1, ROUND_1, PUZZLES[1]).status_code == 409


##### admin #####

def test_check_shows_each_lines_verdict_and_queues_nothing(client, table, monkeypatch):
    lines = f'{PUZZLES[0]}\ndogs | puppy rocket | cat kitten leash | horse saddle wolf barn\ndog puppy horse saddle rocket'
    html = client.post('/doghorse_admin/check', data={'lines': lines},
                       headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'OK' in html and 'is a plural' in html and 'not a puzzle line' in html
    assert table.rows == {}


def test_adding_queues_the_next_free_days_after_every_live_day(client, table, verdicts, monkeypatch):
    _queue(table, verdicts, LATEST + timedelta(days=1), PUZZLES[1])
    resp = client.post('/doghorse_admin/add', data={'line': [PUZZLES[0]]}, headers=_admin_headers(monkeypatch))
    assert resp.status_code == 302
    assert table.rows[LATEST + timedelta(days=2)][0] == PUZZLES[0]
    stored = json.loads(table.rows[LATEST + timedelta(days=2)][1])
    assert set(stored) == {'v', 'key', 'rounds'} and len(stored['rounds']) == 3
    assert stored['v'] == dh.SCORING_VERSION


def test_adding_checks_every_line_again(client, table, monkeypatch):
    resp = client.post('/doghorse_admin/add', data={'line': ['dogs | puppy rocket | cat kitten leash | horse saddle wolf barn']},
                       headers=_admin_headers(monkeypatch))
    assert resp.status_code == 302 and table.rows == {}


def test_a_pinned_day_must_be_free_and_not_passed(client, table, verdicts, monkeypatch):
    _queue(table, verdicts, date(2026, 12, 24), PUZZLES[1])
    headers = _admin_headers(monkeypatch)
    for line in (f'2026-12-24 {PUZZLES[0]}', f'2026-12-01 {PUZZLES[0]}'):
        client.post('/doghorse_admin/add', data={'line': [line]}, headers=headers)
    assert sorted(table.rows) == [date(2026, 12, 24)]
    # The Check page's Add box sends a pinned day back with its puzzle.
    html = client.post('/doghorse_admin/check', data={'lines': f'2026-12-25 {PUZZLES[0]}'},
                       headers=headers).get_data(as_text=True)
    assert f'value="2026-12-25 {PUZZLES[0]}"' in html
    client.post('/doghorse_admin/add', data={'line': [f'2026-12-25 {PUZZLES[0]}']}, headers=headers)
    assert table.rows[date(2026, 12, 25)][0] == PUZZLES[0]


def test_a_live_day_cant_be_removed_or_swapped(client, table, verdicts, monkeypatch):
    _queue(table, verdicts, LATEST)
    _queue(table, verdicts, LATEST + timedelta(days=3), PUZZLES[1])
    headers = _admin_headers(monkeypatch)
    client.post('/doghorse_admin/remove', data={'day': LATEST.isoformat()}, headers=headers)
    client.post('/doghorse_admin/swap', data={'day': LATEST.isoformat(),
                                              'other': (LATEST + timedelta(days=3)).isoformat()}, headers=headers)
    assert table.rows[LATEST][0] == PUZZLES[0] and table.rows[LATEST + timedelta(days=3)][0] == PUZZLES[1]


def test_a_puzzle_can_move_onto_a_live_day_only_while_it_has_none(client, table, verdicts, monkeypatch):
    # James's first-day test: today has no puzzle, so nobody can be partway
    # through one, and a queued puzzle may move onto it.
    later = LATEST + timedelta(days=2)
    _queue(table, verdicts, later)
    headers = _admin_headers(monkeypatch)
    resp = client.post('/doghorse_admin/swap', data={'day': later.isoformat(), 'other': TODAY.isoformat()},
                       headers=headers)
    assert 'Moved' in resp.headers['Location']
    assert table.rows[TODAY][0] == PUZZLES[0] and later not in table.rows
    assert client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').get_json()['line'] == PUZZLES[0]
    # Now today has a puzzle: nothing may move onto it, or off it.
    _queue(table, verdicts, later, PUZZLES[1])
    client.post('/doghorse_admin/swap', data={'day': later.isoformat(), 'other': TODAY.isoformat()},
                headers=headers)
    assert table.rows[TODAY][0] == PUZZLES[0] and table.rows[later][0] == PUZZLES[1]
    # A day that has passed everywhere takes nothing either.
    client.post('/doghorse_admin/swap', data={'day': later.isoformat(),
                                              'other': (TODAY - timedelta(days=1)).isoformat()}, headers=headers)
    assert table.rows[later][0] == PUZZLES[1]


def test_a_live_day_that_gets_a_puzzle_before_the_swap_writes_keeps_it(client, table, verdicts, monkeypatch):
    # The live day is checked empty, then written: a puzzle that reached it in
    # between (another tab's swap) is never moved off it.
    import routes.doghorse as rt
    later = LATEST + timedelta(days=2)
    _queue(table, verdicts, later)
    _queue(table, verdicts, TODAY, PUZZLES[1])
    monkeypatch.setattr(rt, '_open_day', lambda value: (TODAY, None))   # checked while it was empty
    resp = client.post('/doghorse_admin/swap', data={'day': later.isoformat(), 'other': TODAY.isoformat()},
                       headers=_admin_headers(monkeypatch))
    assert 'Nothing moved' in unquote_plus(resp.headers['Location'])
    assert table.rows[TODAY][0] == PUZZLES[1] and table.rows[later][0] == PUZZLES[0]


def test_days_still_to_come_can_be_swapped_and_removed(client, table, verdicts, monkeypatch):
    a, b, empty = LATEST + timedelta(days=1), LATEST + timedelta(days=2), LATEST + timedelta(days=5)
    _queue(table, verdicts, a)
    _queue(table, verdicts, b, PUZZLES[1])
    headers = _admin_headers(monkeypatch)
    client.post('/doghorse_admin/swap', data={'day': a.isoformat(), 'other': b.isoformat()}, headers=headers)
    assert table.rows[a][0] == PUZZLES[1] and table.rows[b][0] == PUZZLES[0]
    client.post('/doghorse_admin/swap', data={'day': b.isoformat(), 'other': empty.isoformat()}, headers=headers)
    assert b not in table.rows and table.rows[empty][0] == PUZZLES[0]
    client.post('/doghorse_admin/remove', data={'day': a.isoformat()}, headers=headers)
    assert a not in table.rows


def test_two_lines_pinned_to_one_day_are_both_flagged(client, table, monkeypatch):
    lines = f'2026-12-25 {PUZZLES[0]}\n2026-12-25 {PUZZLES[1]}'
    html = client.post('/doghorse_admin/check', data={'lines': lines},
                       headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert html.count('is pinned on more than one line') == 2 and ' checked aria-label' not in html


def test_test_play_never_scores_a_day_whose_puzzle_changed(client, table, verdicts, monkeypatch):
    ahead = LATEST + timedelta(days=30)
    _queue(table, verdicts, ahead)
    headers = _admin_headers(monkeypatch)
    sent = {'day': ahead.isoformat(), 'round': 1, 'points': ROUND_1}
    assert client.post('/doghorse_admin/try/score', headers=headers,
                       json=dict(sent, line=PUZZLES[1])).status_code == 409
    # Without the line the board shows, a swap couldn't be told apart.
    assert client.post('/doghorse_admin/try/score', headers=headers, json=sent).status_code == 400
    assert client.post('/doghorse_admin/try/score', headers=headers,
                       json=dict(sent, line=PUZZLES[0])).status_code == 200


def test_the_admin_page_lists_the_queue(client, table, verdicts, monkeypatch):
    _queue(table, verdicts, LATEST + timedelta(days=1))
    html = client.get('/doghorse_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert PUZZLES[0] in html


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
    test = _config_of(html)['test']
    assert test['send'] == {'day': ahead.isoformat(), 'line': PUZZLES[0]} and test['line'] == PUZZLES[0]
    rp = _last_round(verdicts)
    for _ in range(2):   # the same round again: nothing is locked or saved
        reply = client.post('/doghorse_admin/try/score', headers=headers,
                            json=dict(test['send'], round=3, points=rp['ref'])).get_json()
        assert reply['score'] == 100 and len(reply['reference']) == 5
    assert not [s for s in table.statements if s.split()[0] in ('INSERT', 'UPDATE', 'DELETE')]


def test_test_play_with_no_day_opens_the_current_or_next_puzzle(client, table, verdicts, monkeypatch):
    headers = _admin_headers(monkeypatch)
    resp = client.get('/doghorse_admin/try', headers=headers)
    assert resp.status_code == 200 and _config_of(resp.get_data(as_text=True))['test']['rounds'] is None
    _queue(table, verdicts, LATEST + timedelta(days=3))
    html = client.get('/doghorse_admin/try', headers=headers).get_data(as_text=True)
    assert _config_of(html)['test']['line'] == PUZZLES[0]


def test_test_play_takes_any_puzzle_line_that_passes_the_check(client, table, verdicts, monkeypatch):
    headers = _admin_headers(monkeypatch)
    html = client.get(f'/doghorse_admin/try?line={PUZZLES[1]}', headers=headers).get_data(as_text=True)
    test = _config_of(html)['test']
    assert test['send'] == {'line': PUZZLES[1]}
    assert test['rounds'] == [rp['words'] for rp in verdicts[PUZZLES[1]]['puzzle']['rounds']]
    for rnd, rp in enumerate(verdicts[PUZZLES[1]]['puzzle']['rounds'], start=1):
        reply = client.post('/doghorse_admin/try/score', headers=headers,
                            json={'line': PUZZLES[1], 'round': rnd, 'points': rp['ref']}).get_json()
        assert reply['score'] == 100 and reply['reference'][0] == pytest.approx(rp['ref'][0], abs=1e-3)
    for bad, says in (('dogs | puppy rocket | cat kitten leash | horse saddle wolf barn', 'plural'),
                      ('dog puppy horse saddle rocket', 'A puzzle line is')):
        resp = client.get(f'/doghorse_admin/try?line={bad}', headers=headers)
        assert resp.status_code == 302 and says in unquote_plus(resp.headers['Location']), bad
    assert table.rows == {}


def test_a_bad_test_play_score_is_a_400(client, table, monkeypatch):
    headers = _admin_headers(monkeypatch)
    for body in ({'day': '2026-12-30', 'round': 1, 'points': ROUND_1},
                 {'line': 'dog puppy', 'round': 1, 'points': ROUND_1},
                 {'line': ['dog'], 'round': 1, 'points': ROUND_1},
                 {'round': 1, 'points': ROUND_1}):
        assert client.post('/doghorse_admin/try/score', json=body, headers=headers).status_code == 400, body


##### phrases #####

def test_a_phrase_is_scored_like_any_other_pair(word_data):
    # Every line is scored by how close the data puts its words, like
    # Chainle's closeness (James: "all lines have to be scored"). DOG-HOUSE
    # is a common phrase the data puts far apart (0.15): HOUSE drawn right
    # beside DOG marks that line as one to make longer.
    v = _check('dog | puppy rocket | cat kitten leash | horse saddle wolf house', word_data)
    assert v['ok'], v['errors']
    rp = v['puzzle']['rounds'][2]
    house = dh.PAIRS.index((0, 4))
    mine = [(0.5, 0.5), (0.2, 0.45), (0.75, 0.3), (0.25, 0.65), (0.55, 0.53)]
    assert dh.score(mine, rp['nb'], rp['w2v'], 5, rp['ref'])['marks'][house] == 'longer'


##### scoring versions #####

def test_checked_puzzles_record_their_scoring_version(verdicts):
    assert dh.SCORING_VERSION == 2
    for v in verdicts.values():
        assert v['puzzle']['v'] == dh.SCORING_VERSION


def test_a_version_1_free_line_is_never_compared_or_marked():
    # Version 1 left a phrase line free. Line 2 would have to be the longest;
    # free, it costs nothing however short.
    free = [2]
    assert all(2 not in (r.shorter, r.longer) for r in dh.rules(TRIANGLE, None, 3, free=free))
    reply = dh.score(_triangle(0.4, 0.62, 0.3), TRIANGLE, None, 3, None, free)
    assert reply['marks'][2] == 'free' and reply['score'] == 100


def test_a_version_1_puzzle_is_still_served_and_scored_by_its_own_rules(client, table, verdicts):
    # Until every stored puzzle is checked again, a version 1 one keeps its
    # free lines: deploying version 2 must not take today's puzzle down.
    puzzle = copy.deepcopy(verdicts[PUZZLES[0]]['puzzle'])
    puzzle['v'] = 1
    puzzle['rounds'][2]['free'] = [9]
    table.add(TODAY, PUZZLES[0], puzzle)
    assert client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').status_code == 200
    reply = _score(client, TODAY, 3, puzzle['rounds'][2]['ref'], PUZZLES[0]).get_json()
    assert reply['v'] == 1 and reply['marks'][9] == 'free' and reply['score'] == 100


def test_the_same_words_always_make_the_same_puzzle(word_data):
    # No judgment and no chance: checking a puzzle again gives the very same
    # cosines and reference maps, so the same points score the same.
    first = _check(PUZZLES[0], word_data)['puzzle']
    again = _check(PUZZLES[0], word_data)['puzzle']
    assert first == again
    mine = [(0.2, 0.3), (0.3, 0.35), (0.8, 0.2), (0.7, 0.7), (0.25, 0.8)]
    a, b = first['rounds'][2], again['rounds'][2]
    assert dh.score(mine, a['nb'], a['w2v'], 5, a['ref']) == \
        dh.score(mine, b['nb'], b['w2v'], 5, b['ref'])


def test_a_score_says_which_version_gave_it(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    rp = verdicts[PUZZLES[0]]['puzzle']['rounds'][0]
    assert _score(client, TODAY, 1, rp['ref'], PUZZLES[0]).get_json()['v'] == dh.SCORING_VERSION


@pytest.mark.parametrize('version', [None, 99])
def test_a_puzzle_of_another_or_no_version_is_never_scored(client, table, verdicts, version):
    puzzle = {k: v for k, v in verdicts[PUZZLES[0]]['puzzle'].items() if k != 'v'}
    if version is not None:
        puzzle['v'] = version
    table.add(TODAY, PUZZLES[0], puzzle)
    resp = _score(client, TODAY, 1, puzzle['rounds'][0]['ref'], PUZZLES[0])
    assert resp.status_code == 503
    # Nor served: the page says it couldn't load, before anyone plays it.
    assert client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}').status_code == 503


def test_test_play_never_opens_a_puzzle_of_another_version(client, table, verdicts, monkeypatch):
    ahead = LATEST + timedelta(days=30)
    table.add(ahead, PUZZLES[0], dict(verdicts[PUZZLES[0]]['puzzle'], v=99))
    resp = client.get(f'/doghorse_admin/try?day={ahead.isoformat()}', headers=_admin_headers(monkeypatch))
    assert resp.status_code == 302 and 'scoring version 99' in unquote_plus(resp.headers['Location'])


##### the log #####

LIVE = 'https://www.jamesapplewhite.com'
PAGE = {'play': '0123456789ab', 'played_before': 2}


def _logged():
    """The doghorse_log rows queued so far, by column (conftest keeps the
    write-behind queue empty and undrained for every test)."""
    import extensions
    import routes.doghorse as rt
    columns = re.search(r'\((.*?)\) VALUES', rt.LOG_SQL).group(1).split(', ')
    return [dict(zip(columns, params)) for sql, params in list(extensions._log_queue.queue) if sql == rt.LOG_SQL]


def test_a_puzzle_load_is_logged_with_the_pages_game_id(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}&play=0123456789ab&played_before=1&admin=0', base_url=LIVE)
    [row] = _logged()
    assert (row['kind'], row['mode'], row['admin'], row['play_day'], row['puzzle'], row['play'],
            row['played_before']) == ('load', 'daily', 0, TODAY, PUZZLES[0], '0123456789ab', 1)
    assert re.fullmatch(r'[0-9a-f]{16}', row['visitor'])


def test_every_round_is_logged_with_its_map_score_and_marks(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    for rnd, rp in enumerate(verdicts[PUZZLES[0]]['puzzle']['rounds'], start=1):
        resp = client.post('/doghorse/score', base_url=LIVE,
                           json=dict(PAGE, day=TODAY.isoformat(), round=rnd, line=PUZZLES[0], points=rp['ref'],
                                     seconds=30 + rnd, moves=rnd))
        assert resp.status_code == 200
    rows = _logged()
    assert [r['round_no'] for r in rows] == [1, 2, 3] and {r['kind'] for r in rows} == {'round'}
    last = rows[-1]
    assert (last['score'], last['scoring_version'], last['marks']) == (100, dh.SCORING_VERSION, 'o' * 10)
    ref = _last_round(verdicts)['ref']
    assert [c for p in json.loads(last['points']) for c in p] == pytest.approx([c for p in ref for c in p])
    assert (last['seconds'], last['moves'], last['admin'], last['play']) == (33, 3, 0, '0123456789ab')


def test_odd_page_fields_log_as_nothing_and_never_cost_the_score(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    for odd in ({'play': 'NOT-AN-ID', 'played_before': 7, 'seconds': -4, 'moves': True},
                {'seconds': 99999, 'moves': 10 ** 6}):
        resp = client.post('/doghorse/score', json=dict(odd, day=TODAY.isoformat(), round=1, line=PUZZLES[0],
                                                        points=ROUND_1))
        assert resp.status_code == 200
    first, second = _logged()
    assert (first['play'], first['played_before'], first['seconds'], first['moves']) == (None, None, None, None)
    assert (second['seconds'], second['moves']) == (3600, 9999)   # capped


def test_james_and_runs_off_the_live_site_are_marked_admin(client, table, verdicts, monkeypatch):
    _queue(table, verdicts, TODAY)
    url = f'/doghorse/puzzle?day={TODAY.isoformat()}'
    client.get(url, base_url=LIVE)                  # a player
    client.get(url + '&admin=1', base_url=LIVE)     # a browser that has opened test play
    client.get(url)                                 # a local or staging run
    assert [r['admin'] for r in _logged()] == [0, 1, 1]
    # His test play is kept too, as mode 'test'.
    client.post('/doghorse_admin/try/score', headers=_admin_headers(monkeypatch),
                json={'line': PUZZLES[1], 'round': 1, 'points': ROUND_1})
    row = _logged()[-1]
    assert (row['kind'], row['mode'], row['admin'], row['puzzle'], row['play_day']) == \
        ('round', 'test', 1, PUZZLES[1], None)


def test_bots_and_the_health_probe_are_never_logged(client, table, verdicts):
    _queue(table, verdicts, TODAY)
    for agent in ('Mozilla/5.0 (compatible; Googlebot/2.1)', 'jj-healthcheck', 'python-requests/2.32'):
        resp = client.get(f'/doghorse/puzzle?day={TODAY.isoformat()}', headers={'User-Agent': agent}, base_url=LIVE)
        assert resp.status_code == 200
    assert _logged() == []


def test_the_first_move_and_share_are_logged(client, table):
    for kind in ('move', 'share'):
        resp = client.post('/doghorse/log', base_url=LIVE,
                           json=dict(PAGE, kind=kind, day=TODAY.isoformat(), line=PUZZLES[0], replay=False))
        assert resp.status_code == 204
    assert [(r['kind'], r['play'], r['puzzle']) for r in _logged()] == \
        [('move', '0123456789ab', PUZZLES[0]), ('share', '0123456789ab', PUZZLES[0])]


def test_a_logged_line_is_kept_in_the_tables_own_form(client, table):
    client.post('/doghorse/log', base_url=LIVE, json=dict(PAGE, kind='share', day=TODAY.isoformat(),
                                                         line='DOG | puppy, rocket | cat  kitten leash | '
                                                              'horse saddle wolf barn'))
    assert [r['puzzle'] for r in _logged()] == [PUZZLES[0]]


@pytest.mark.parametrize('body', [
    {'kind': 'drop'}, {'line': 'dog puppy horse saddle rocket'}, {'line': PUZZLES[0] + ' ' * 60},
    {'line': None}, {'day': '2026-12-25'},
    {'line': 'dög | puppy rocket | cat kitten leash | horse saddle wolf barn'},   # the column is ascii
    {'line': '2026-12-10 ' + PUZZLES[0]},
])
def test_a_bad_log_body_is_a_400_and_logs_nothing(client, table, body):
    sent = dict(PAGE, kind='share', day=TODAY.isoformat(), line=PUZZLES[0])
    sent.update(body)
    assert client.post('/doghorse/log', json=sent).status_code == 400
    assert _logged() == []
