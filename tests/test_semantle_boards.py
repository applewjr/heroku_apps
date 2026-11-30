"""Semantle's page, solves, today's word, word reports and /semantle_admin
(routes/semantle.py).

Nothing here reaches a real database: secret_pass points at the production
JawsDB. The table functions are swapped for an in-memory stand-in
(MemoryAnswers). Each simulated player is a different X-Forwarded-For. The
solves use the shipped word data with made-up games: a common word as the
secret, its scores worked out from the data, never a real puzzle's.
"""

import json
import re
from datetime import date, datetime, timedelta

import pytest

from functions import semantle as sm
from test_blossom import _admin_headers

DAY = date(2026, 11, 28)
SECRET, OTHER = 'garden', 'window'
GUESSES = ('music', 'bridge')


def _data():
    import routes.semantle as rt
    return rt.get_data()


def _score(guess, secret=SECRET):
    d = _data()
    return f'{sm.score(d, d.index(guess), d.index(secret)):.2f}'


def _rows(guesses=GUESSES, secret=SECRET):
    return [{'word': g, 'score': _score(g, secret)} for g in guesses]


class MemoryAnswers:
    """Stands in for semantle_boards, rows in routes.semantle._COLUMNS order."""

    def __init__(self):
        self.rows = {}
        self.clock = datetime(2026, 11, 28, 18, 0)

    def tick(self):
        self.clock += timedelta(minutes=1)
        return self.clock

    def store(self, day, voter, prefix, word):
        self.rows[(word, voter, day)] = (word, 'scores', voter, day, self.tick(), prefix)

    def approve(self, day, word):
        replaced = [k for k in self.rows if k[1] == 'admin' and k[2] == day and k[0] != word]
        for k in replaced:
            del self.rows[k]
        self.rows[(word, 'admin', day)] = (word, 'admin', 'admin', day, self.tick(), None)
        return len(replaced)

    def _drop(self, gone):
        keys = [k for k in self.rows if gone(k)]
        for k in keys:
            del self.rows[k]
        return len(keys)

    def unapprove(self, word, day):
        return self._drop(lambda k: k[0] == word and k[1] == 'admin' and k[2] == day)

    def remove(self, word, day):
        return self._drop(lambda k: k[0] == word and k[2] == day)

    def logged_between(self, first, last):
        words = {k[0] for k in self.rows if first <= k[2] <= last}
        return [row for k, row in self.rows.items() if k[0] in words]


def _at(monkeypatch, hour, day=DAY, minute=0):
    import routes.semantle as rt
    when = rt.GAME_TZ.localize(datetime(day.year, day.month, day.day, hour, minute))
    monkeypatch.setattr(rt, '_game_now', lambda: when)


@pytest.fixture
def answers(monkeypatch):
    """The in-memory table, offers live, New York at 9 PM on DAY (DAY's
    puzzle, an hour old)."""
    import routes.semantle as rt
    memory = MemoryAnswers()
    monkeypatch.setattr(rt, 'store_answer', memory.store)
    monkeypatch.setattr(rt, 'store_approval', memory.approve)
    monkeypatch.setattr(rt, 'remove_approval', memory.unapprove)
    monkeypatch.setattr(rt, 'remove_answer', memory.remove)
    monkeypatch.setattr(rt, 'rows_logged_between', memory.logged_between)
    monkeypatch.setattr(rt, 'SEMANTLE_WORDS_LIVE', True)
    monkeypatch.setattr(rt, 'BOARDS_CACHE_SECONDS', 0)
    _at(monkeypatch, 21)
    return memory


def _player(n):
    return {'X-Forwarded-For': f'198.51.100.{n}' if isinstance(n, int) else n}


def _solve(client, body, player=99):
    resp = client.post('/semantle', headers=_player(player), json=body)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()


def _offers(client, player=99):
    return client.post('/semantle', headers=_player(player), json={'action': 'todays_word'}).get_json()


# --- the calendar -------------------------------------------------------------------

def test_the_puzzle_day_starts_at_8pm_new_york():
    import routes.semantle as rt
    ny = rt.GAME_TZ
    assert rt.day_of(ny.localize(datetime(2026, 11, 28, 19, 59))) == date(2026, 11, 27)
    assert rt.day_of(ny.localize(datetime(2026, 11, 28, 20, 0))) == date(2026, 11, 28)
    assert rt.day_of(ny.localize(datetime(2026, 11, 29, 3, 0))) == date(2026, 11, 28)
    # Semantle's own numbering: game 1 was 2022-01-29.
    assert rt.number_of(date(2022, 1, 29)) == 1
    assert rt.number_of(date(2026, 11, 28)) == 1765


def test_the_next_puzzle_in_pacific(monkeypatch):
    import routes.semantle as rt
    _at(monkeypatch, 19, minute=30)
    assert rt._next_puzzle_pacific().strftime('%Y-%m-%d %H:%M') == '2026-11-28 17:00'
    _at(monkeypatch, 21)
    assert rt._next_puzzle_pacific().strftime('%Y-%m-%d %H:%M') == '2026-11-29 17:00'


# --- the page and solves --------------------------------------------------------------

def test_the_page(client):
    html = client.get('/semantle').get_data(as_text=True)
    assert 'id="sem-ok"' in html
    assert 'Not affiliated with or endorsed by Semantle or The Word Finder' in html
    assert 'Apache License 2.0' in html and 'FAQPage' in html


def test_the_page_names_semantle_junior_for_search(client):
    # James, 2026-11-29: the solver works for Junior too, so searches for it
    # should find the page.
    html = client.get('/semantle').get_data(as_text=True)
    assert '<title>Semantle Hints &amp; Answer Today - Semantle &amp; Semantle Junior Solver' in html \
        or 'Semantle Hints & Answer Today - Semantle & Semantle Junior Solver' in html
    assert 'Does it work for Semantle Junior?' in html
    assert 'Stuck on Semantle or Semantle Junior?' in html


def test_two_scores_name_the_word(client):
    reply = _solve(client, {'rows': _rows() + [{'word': 'flower', 'score': ''}]})
    assert reply['status'] == 'solved' and reply['answer'] == SECRET and reply['source'] == 'scores'
    # The unscored guess gets the score Semantle will give it.
    assert reply['rows'][2]['expected'] == pytest.approx(float(_score('flower')), abs=0.01)
    steps = reply['hints']['steps']
    assert steps and all(st['word'] not in GUESSES + ('flower', SECRET) for st in steps)
    best = max(float(_score(g)) for g in GUESSES)
    assert all(st['score'] > best for st in steps)


def test_one_score_asks_for_a_next_guess(client):
    reply = _solve(client, {'rows': _rows(GUESSES[:1])})
    assert reply['status'] == 'need_more' and reply['left'] >= 2
    nxt = reply['next']
    # Never the secret: the page opens on Hints.
    assert nxt and nxt not in (GUESSES[0], SECRET)
    reply = _solve(client, {'rows': _rows((GUESSES[0], nxt))})
    assert reply['status'] == 'solved' and reply['answer'] == SECRET


def test_no_guesses_get_an_opener(client):
    reply = _solve(client, {'rows': []})
    assert reply['status'] == 'empty' and reply['opener'] in sm.OPENERS
    reply = _solve(client, {'rows': [{'word': 'music', 'score': ''}]})
    assert reply['status'] == 'empty'


def test_a_hidden_word_is_never_suggested(client):
    first = _solve(client, {'rows': _rows(GUESSES[:1])})['next']
    again = _solve(client, {'rows': _rows(GUESSES[:1]), 'exclude': [first]})
    assert again['next'] and again['next'] != first


def test_a_mistyped_score_is_pointed_at(client):
    rows = _rows(GUESSES + ('flower',))
    rows[1]['score'] = f"{float(rows[1]['score']) + 4:.2f}"
    reply = _solve(client, {'rows': rows})
    assert reply['status'] == 'no_fit' and reply['odd_row'] == 1


def test_the_odd_row_counts_unscored_rows_too(client):
    # The page numbers every row it sends, scored or not.
    rows = [{'word': 'flower', 'score': ''}] + _rows(GUESSES + ('river',))
    rows[2]['score'] = f"{float(rows[2]['score']) + 4:.2f}"
    reply = _solve(client, {'rows': rows})
    assert reply['status'] == 'no_fit' and reply['odd_row'] == 2


def test_an_unknown_word_is_skipped(client):
    reply = _solve(client, {'rows': [{'word': 'qzxqzx', 'score': '12.00'}] + _rows()})
    assert reply['rows'][0]['known'] is False and reply['answer'] == SECRET


@pytest.mark.parametrize('rows', [
    [{'word': 'music', 'score': 'high'}],
    [{'word': 'music', 'score': '150'}],
    [{'word': 'two words', 'score': '1.00'}],
    [{'word': '', 'score': '1.00'}],
    ['music'],
    'music',
])
def test_bad_rows_are_refused(client, rows):
    assert client.post('/semantle', json={'rows': rows}).status_code == 400


def test_pasted_guesses(client):
    reply = client.post('/semantle', json={'action': 'parse', 'text': '1 music 12.34 (cold)\n2 bridge 20.10'}).get_json()
    assert reply == {'rows': [{'word': 'music', 'score': '12.34'}, {'word': 'bridge', 'score': '20.10'}]}
    assert client.post('/semantle', json={'action': 'parse', 'text': 5}).status_code == 400


# --- today's word ------------------------------------------------------------------

def _settle(client, word=SECRET, players=(1, 2), guesses=GUESSES):
    for p in players:
        assert _solve(client, {'rows': _rows(guesses, word)}, player=p)['answer'] == word


def test_two_players_scores_offer_the_word(client, answers):
    assert _offers(client)['offers'] == []
    _settle(client, players=(1,))
    assert _offers(client)['offers'] == []
    _settle(client, players=(2,))
    reply = _offers(client)
    assert reply['offers'] == [{'day': DAY.isoformat(), 'number': 1765, 'yesterday': False}]
    # Never the word itself.
    assert SECRET not in str(reply)


def test_a_tap_on_the_offer_gives_hints_with_no_scores(client, answers):
    _settle(client)
    reply = _solve(client, {'rows': [], 'use_day': DAY.isoformat()}, player=3)
    assert reply['status'] == 'solved' and reply['answer'] == SECRET and reply['source'] == 'offer'
    # A solve from the offer never counts toward it.
    assert ('garden', crowd_hash(client, 3), DAY) not in answers.rows
    assert len(answers.rows) == 2


def crowd_hash(client, player):
    import crowd
    with client.application.test_request_context('/', headers=_player(player)):
        return crowd.player_hash('semantle')


def test_scores_that_dont_match_the_offer_win(client, answers):
    _settle(client)
    reply = _solve(client, {'rows': _rows(secret=OTHER), 'use_day': DAY.isoformat()}, player=3)
    assert reply['mismatch'] is True and reply['answer'] == OTHER and reply['source'] == 'scores'


def test_an_offer_gone_falls_back_to_the_scores(client, answers):
    reply = _solve(client, {'rows': _rows(), 'use_day': DAY.isoformat()})
    assert reply['offer_gone'] is True and reply['answer'] == SECRET


def test_one_network_counts_once(client, answers):
    _settle(client, players=('2001:db8:1:1::1', '2001:db8:1:2::1'))
    assert _offers(client)['offers'] == []


def test_a_tie_serves_nothing(client, answers):
    import routes.semantle as rt
    _settle(client, players=(1, 2))
    _settle(client, word=OTHER, players=(3, 4))
    assert _offers(client)['offers'] == []
    _word, groups = rt.todays_word(answers.logged_between(DAY, DAY), DAY)
    assert {g['why'] for g in groups} == {'tied with another word'}
    _settle(client, word=OTHER, players=(5,))
    assert rt._word_for(DAY) == OTHER


def test_yesterdays_word_is_a_past_puzzle_today(client, answers, monkeypatch):
    import routes.semantle as rt
    yesterday = DAY - timedelta(days=1)
    _at(monkeypatch, 21, day=yesterday)
    _settle(client, word=OTHER)
    assert rt._word_for(yesterday) == OTHER
    # The next evening, two late players finish yesterday's and log it today.
    _at(monkeypatch, 21)
    _settle(client, word=OTHER, players=(3, 4))
    _word, groups = rt.todays_word(answers.logged_between(DAY, DAY), DAY)
    assert _word is None and groups[0]['why'].startswith('a past puzzle')


def test_a_late_finish_logs_for_the_day_it_started(client, answers, monkeypatch):
    import routes.semantle as rt
    yesterday = DAY - timedelta(days=1)
    _at(monkeypatch, 20, minute=30)
    for p in (1, 2):
        _solve(client, {'rows': _rows(), 'day': yesterday.isoformat()}, player=p)
    assert rt._word_for(yesterday) == SECRET and rt._word_for(DAY) is None
    # In the first hours, yesterday's word is offered too.
    reply = _offers(client)
    assert reply['offers'] == [{'day': yesterday.isoformat(), 'number': 1764, 'yesterday': True}]
    _at(monkeypatch, 23, minute=30)
    assert _offers(client)['offers'] == []


def test_logged_once_per_answer(client, answers):
    _solve(client, {'rows': _rows(), 'logged': SECRET}, player=1)
    assert answers.rows == {}
    _solve(client, {'rows': _rows()}, player=1)
    assert len(answers.rows) == 1


def test_the_first_paint_carries_the_offer(client, answers):
    _settle(client)
    _offers(client)
    html = client.get('/semantle').get_data(as_text=True)
    # The offer itself, not just the top-level day number every reply has.
    reply = json.loads(re.search(r'const FIRST_REPLY = (.*);\n', html).group(1))
    assert reply['offers'] == [{'day': DAY.isoformat(), 'number': 1765, 'yesterday': False}]
    assert SECRET not in html.lower()


def test_offers_off_turns_a_saved_tap_away(client, answers, monkeypatch):
    # A page saved while offers were live still sends use_day: the scores
    # decide, and the word isn't given out.
    import routes.semantle as rt
    _settle(client)
    monkeypatch.setattr(rt, 'SEMANTLE_WORDS_LIVE', False)
    reply = _solve(client, {'rows': [], 'use_day': DAY.isoformat()}, player=3)
    assert reply['offer_gone'] is True and reply['answer'] is None
    reply = _solve(client, {'rows': _rows(), 'use_day': DAY.isoformat()}, player=3)
    assert reply['answer'] == SECRET and reply['source'] == 'scores'


# --- admin ---------------------------------------------------------------------------

def test_admin_approves_a_word(client, answers, monkeypatch):
    import routes.semantle as rt
    auth = _admin_headers(monkeypatch)
    resp = client.post('/semantle_admin/approve_word', headers=auth,
                       data={'word': ' Garden ', 'played_on': DAY.isoformat()})
    assert resp.status_code == 302 and 'success' in resp.headers['Location']
    assert rt._word_for(DAY) == SECRET
    # It wins over the players.
    _settle(client, word=OTHER, players=(1, 2, 3))
    assert rt._word_for(DAY) == SECRET
    resp = client.post('/semantle_admin/unapprove_word', headers=auth,
                       data={'word': SECRET, 'played_on': DAY.isoformat()})
    assert 'success' in resp.headers['Location'] and rt._word_for(DAY) == OTHER


def test_admin_undoes_an_approval_the_list_no_longer_has(client, answers, monkeypatch):
    # Approved before a rebuild of the word data dropped it.
    auth = _admin_headers(monkeypatch)
    answers.approve(DAY, 'qzxqzx')
    resp = client.post('/semantle_admin/unapprove_word', headers=auth,
                       data={'word': 'qzxqzx', 'played_on': DAY.isoformat()})
    assert 'success' in resp.headers['Location'] and answers.rows == {}
    resp = client.post('/semantle_admin/unapprove_word', headers=auth,
                       data={'word': 'two words', 'played_on': DAY.isoformat()})
    assert 'error' in resp.headers['Location']


@pytest.mark.parametrize('word', ['two words', 'qzxqzxq', '', 'garden1', 'x' * 40])
def test_admin_refuses_a_bad_word(client, answers, monkeypatch, word):
    auth = _admin_headers(monkeypatch)
    resp = client.post('/semantle_admin/approve_word', headers=auth,
                       data={'word': word, 'played_on': DAY.isoformat()})
    assert 'error' in resp.headers['Location'] and answers.rows == {}


def test_admin_refuses_a_far_day(client, answers, monkeypatch):
    auth = _admin_headers(monkeypatch)
    for day in (DAY + timedelta(days=1), DAY - timedelta(days=5), 'soon'):
        resp = client.post('/semantle_admin/approve_word', headers=auth,
                           data={'word': SECRET, 'played_on': str(day)})
        assert 'error' in resp.headers['Location']
    assert answers.rows == {}


def test_admin_removes_a_days_entries(client, answers, monkeypatch):
    import routes.semantle as rt
    _settle(client)
    auth = _admin_headers(monkeypatch)
    resp = client.post('/semantle_admin/remove_answer', headers=auth,
                       data={'word': SECRET, 'played_on': DAY.isoformat()})
    assert 'success' in resp.headers['Location'] and answers.rows == {} and rt._word_for(DAY) is None


def test_admin_page(client, answers, monkeypatch):
    _settle(client)
    html = client.get('/semantle_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "Today's Word" in html and 'GARDEN' in html and 'Served' in html and '#1765' in html


def test_admin_page_without_the_tables(client, monkeypatch):
    html = client.get('/semantle_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'semantle_boards.sql' in html and 'semantle_crowd.sql' in html


def test_admin_needs_login(client):
    assert client.get('/semantle_admin').status_code == 401
    assert client.post('/semantle_admin/approve_word', data={'word': SECRET}).status_code == 401


# --- word reports --------------------------------------------------------------------

@pytest.fixture
def votes(monkeypatch):
    import routes.semantle as rt
    seen = []
    monkeypatch.setattr(rt.SEMANTLE_CROWD, 'record_vote', lambda *a, **k: seen.append(('vote',) + a))
    monkeypatch.setattr(rt.SEMANTLE_CROWD, 'retract_vote', lambda *a, **k: seen.append(('retract',) + a))
    return seen


def test_a_report_counts_for_a_word_it_could_suggest(client, votes):
    for word in ('music', 'qzxqzx'):
        resp = client.post('/semantle', json={'action': 'reject', 'word': word, 'kind': 'guess'})
        assert resp.get_json() == {'status': 'success'}
    assert [v[1] for v in votes] == ['music']
    assert votes[0][2] == 'invalid' and votes[0][4] == 'guess'


def test_a_removed_word_takes_no_more_reports(client, votes, monkeypatch):
    import routes.semantle as rt
    monkeypatch.setattr(rt, '_corrections', {'value': frozenset({'music'}), 'expires': float('inf')})
    client.post('/semantle', json={'action': 'reject', 'word': 'music'})
    assert votes == []
    # And it's never suggested or named.
    reply = _solve(client, {'rows': _rows(GUESSES[1:])})
    assert reply['next'] != 'music'


def test_a_report_taken_back(client, votes):
    client.post('/semantle', json={'action': 'restore', 'word': 'music'})
    assert votes and votes[0][0] == 'retract'


def test_reports_must_be_a_word(client, votes):
    assert client.post('/semantle', json={'action': 'reject', 'word': 'two words'}).status_code == 400
    assert client.post('/semantle', json={'action': 'nope'}).status_code == 400
