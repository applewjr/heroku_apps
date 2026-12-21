"""Contexto's page, solves, today's word, word reports and /contexto_admin
(routes/contexto.py).

Nothing here reaches a real database: secret_pass points at the production
JawsDB. The table functions are swapped for an in-memory stand-in
(MemoryAnswers). Each simulated player is a different X-Forwarded-For. The
solves use the shipped word data with made-up games: a common word as the
secret, positions worked out from our own ranked list, never a real
puzzle's.
"""

import json
import re
from datetime import date, datetime, timedelta

import numpy as np
import pytest

from functions import contexto as cx
from test_blossom import _admin_headers

DAY = date(2026, 12, 20)
NUMBER = 1554
SECRET, OTHER = 'garden', 'window'
FAR = ('music', 'money', 'animal', 'machine', 'science', 'water')


def _data():
    import routes.contexto as rt
    return rt.get_data()


def _position(guess, secret=SECRET):
    """The guess's position for this secret in our own ranked list, scaled
    to Contexto's length, as the backtest plays it."""
    d = _data()
    cos = cx._cosines(d, cx._unit(d, [d.index(secret)]), 0, d.size)[:, 0]
    above = int((cos > cos[d.index(guess)]).sum())
    return max(2, round(above * 40000 / 50000))


def _rows(guesses=FAR, secret=SECRET, found=False):
    rows = [{'word': g, 'position': str(_position(g, secret))} for g in guesses]
    if found:
        rows.append({'word': secret, 'position': '1'})
    return rows


class MemoryAnswers:
    """Stands in for contexto_boards, rows in routes.contexto._COLUMNS order."""

    def __init__(self):
        self.rows = {}
        self.guesses = {}
        self.clock = datetime(2026, 12, 20, 18, 0)

    def tick(self):
        self.clock += timedelta(minutes=1)
        return self.clock

    def store(self, day, voter, prefix, word, guesses):
        self.rows[(word, voter, day)] = (word, 'guesses', voter, day, self.tick(), prefix)
        self.guesses[(word, voter, day)] = guesses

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


@pytest.fixture(autouse=True)
def on_day(monkeypatch):
    import routes.contexto as rt
    monkeypatch.setattr(rt, '_pacific_today', lambda: DAY)


@pytest.fixture
def answers(monkeypatch):
    """The in-memory table, offers live."""
    import routes.contexto as rt
    memory = MemoryAnswers()
    monkeypatch.setattr(rt, 'store_answer', memory.store)
    monkeypatch.setattr(rt, 'store_approval', memory.approve)
    monkeypatch.setattr(rt, 'remove_approval', memory.unapprove)
    monkeypatch.setattr(rt, 'remove_answer', memory.remove)
    monkeypatch.setattr(rt, 'rows_logged_between', memory.logged_between)
    monkeypatch.setattr(rt, 'CONTEXTO_WORDS_LIVE', True)
    monkeypatch.setattr(rt._words, 'fresh', 0)
    return memory


def _player(n):
    return {'X-Forwarded-For': f'198.51.100.{n}' if isinstance(n, int) else n}


def _solve(client, body, player=99, day=DAY):
    body = dict(body)
    if day is not None:
        body.setdefault('played_on', day.isoformat())
    resp = client.post('/contexto', headers=_player(player), json=body)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return resp.get_json()


def _offers(client, player=99, day=DAY):
    return client.post('/contexto', headers=_player(player),
                       json={'action': 'todays_word', 'played_on': day.isoformat()}).get_json()


# --- the calendar -------------------------------------------------------------------

def test_game_numbers_count_from_contextos_first_day():
    import routes.contexto as rt
    assert rt.number_of(rt.FIRST_DAY) == 0
    assert rt.number_of(DAY) == NUMBER


# --- the page and solves --------------------------------------------------------------

def test_the_page(client):
    html = client.get('/contexto').get_data(as_text=True)
    assert 'id="cx-ok"' in html
    assert 'Not affiliated with or endorsed by Contexto' in html
    assert 'Public Domain Dedication and License' in html and 'FAQPage' in html
    assert 'Contexto Hints &amp; Answer Today' in html or 'Contexto Hints & Answer Today' in html


def test_far_guesses_suggest_the_word(client):
    reply = _solve(client, {'rows': _rows()})
    assert reply['status'] == 'need_more' and reply['number'] == NUMBER
    assert reply['try'][0] == SECRET and len(reply['try']) == cx.TRY_COUNT
    assert not set(reply['try']) & set(FAR)
    assert reply['best'] == min(_position(g) for g in FAR)


def test_reaching_one_solves_it_with_hints(client):
    reply = _solve(client, {'rows': _rows(found=True)})
    assert reply['status'] == 'solved' and reply['answer'] == SECRET and reply['source'] == 'guesses'
    words = [st['word'] for st in reply['hints']['steps']]
    assert words and SECRET not in words and not set(words) & set(FAR)


def test_no_guesses_get_an_opener(client):
    reply = _solve(client, {'rows': []})
    assert reply['status'] == 'empty' and reply['opener'] in cx.OPENERS
    # A guess with no position yet is no row to fit; the opener is a new word.
    reply = _solve(client, {'rows': [{'word': reply['opener'], 'position': ''}]})
    assert reply['status'] == 'empty' and reply['opener'] != _solve(client, {'rows': []})['opener']


def test_a_hidden_word_is_never_suggested(client):
    first = _solve(client, {'rows': _rows()})['try'][0]
    again = _solve(client, {'rows': _rows(), 'exclude': [first]})
    assert first not in again['try']


def test_an_unknown_word_is_skipped(client):
    reply = _solve(client, {'rows': [{'word': 'qzxqzx', 'position': '12'}] + _rows()})
    assert reply['rows'][0]['known'] is False and reply['try'][0] == SECRET


@pytest.mark.parametrize('rows', [
    [{'word': 'music', 'position': 'high'}],
    [{'word': 'music', 'position': '0'}],
    [{'word': 'music', 'position': '100000'}],
    [{'word': 'music', 'position': True}],
    [{'word': 'two words', 'position': '5'}],
    [{'word': '', 'position': '5'}],
    ['music'],
    'music',
])
def test_bad_rows_are_refused(client, rows):
    assert client.post('/contexto', json={'rows': rows}).status_code == 400


def test_a_bad_date_is_refused(client):
    assert client.post('/contexto', json={'rows': [], 'played_on': 'soon'}).status_code == 400


def test_pasted_guesses(client):
    reply = client.post('/contexto', json={'action': 'parse', 'text': 'Game: #1554\nmusic 1,234\nriver 87'}).get_json()
    assert reply == {'rows': [{'word': 'music', 'position': 1234}, {'word': 'river', 'position': 87}]}
    assert client.post('/contexto', json={'action': 'parse', 'text': 5}).status_code == 400


# --- today's word ------------------------------------------------------------------

def _settle(client, word=SECRET, players=(1, 2), day=DAY):
    for p in players:
        assert _solve(client, {'rows': _rows(secret=word, found=True)}, player=p, day=day)['answer'] == word


def test_two_players_at_one_offer_the_word(client, answers):
    assert _offers(client)['offers'] == []
    _settle(client, players=(1,))
    assert _offers(client)['offers'] == []
    _settle(client, players=(2,))
    reply = _offers(client)
    assert reply['offers'] == [{'day': DAY.isoformat(), 'number': NUMBER}]
    # Never the word itself.
    assert SECRET not in str(reply)


def test_the_solved_game_is_kept_with_the_answer(client, answers):
    _settle(client, players=(1,))
    [kept] = answers.guesses.values()
    assert json.loads(kept)[-1] == [SECRET, 1] and len(json.loads(kept)) == len(FAR) + 1


def test_a_tap_on_the_offer_gives_hints_with_no_guesses(client, answers):
    _settle(client)
    reply = _solve(client, {'rows': [], 'use_day': DAY.isoformat()}, player=3)
    assert reply['status'] == 'solved' and reply['answer'] == SECRET and reply['source'] == 'offer'
    assert reply['hints']['steps']
    # A solve from the offer never counts toward it.
    assert len(answers.rows) == 2


def test_guesses_that_dont_match_the_offer_win(client, answers):
    _settle(client)
    # The offered word typed and not #1: the player is on another game.
    reply = _solve(client, {'rows': _rows(secret=OTHER) + [{'word': SECRET, 'position': '300'}],
                            'use_day': DAY.isoformat()}, player=3)
    assert reply['mismatch'] is True and reply['answer'] is None and reply['status'] == 'need_more'
    # Their own #1 wins over the offer.
    reply = _solve(client, {'rows': _rows(secret=OTHER, found=True), 'use_day': DAY.isoformat()}, player=3)
    assert reply['answer'] == OTHER and reply['source'] == 'guesses'


def test_an_offer_gone_falls_back_to_the_guesses(client, answers):
    reply = _solve(client, {'rows': _rows(), 'use_day': DAY.isoformat()})
    assert reply['offer_gone'] is True and reply['status'] == 'need_more'


def test_one_network_counts_once(client, answers):
    _settle(client, players=('2001:db8:1:1::1', '2001:db8:1:2::1'))
    assert _offers(client)['offers'] == []


def test_a_tie_serves_nothing(client, answers):
    import routes.contexto as rt
    _settle(client, players=(1, 2))
    _settle(client, word=OTHER, players=(3, 4))
    assert _offers(client)['offers'] == []
    _word, groups = rt.todays_word(answers.logged_between(DAY, DAY), DAY)
    assert {g['why'] for g in groups} == {'tied with another word'}
    _settle(client, word=OTHER, players=(5,))
    assert rt._words.get(DAY) == OTHER


def test_each_player_is_on_their_own_date(client, answers):
    # Players ahead of Pacific are on tomorrow's game: theirs is logged and
    # offered for that date only.
    ahead = DAY + timedelta(days=1)
    _settle(client, word=OTHER, day=ahead)
    assert _offers(client, day=ahead)['offers'] == [{'day': ahead.isoformat(), 'number': NUMBER + 1}]
    assert _offers(client)['offers'] == []
    reply = _solve(client, {'rows': [], 'use_day': ahead.isoformat(), 'played_on': ahead.isoformat()}, player=3)
    assert reply['answer'] == OTHER and reply['number'] == NUMBER + 1


def test_a_clock_far_off_logs_nothing(client, answers):
    far = DAY + timedelta(days=3)
    reply = _solve(client, {'rows': _rows(found=True)}, day=far)
    assert reply['answer'] == SECRET and answers.rows == {}
    assert client.post('/contexto', json={'rows': [], 'use_day': far.isoformat()}).status_code == 400


def test_yesterdays_word_is_a_past_game_today(client, answers):
    import routes.contexto as rt
    yesterday = DAY - timedelta(days=1)
    _settle(client, word=OTHER, day=yesterday)
    assert rt._words.get(yesterday) == OTHER
    # Two late players finish yesterday's game from the archive, on today's date.
    _settle(client, word=OTHER, players=(3, 4))
    _word, groups = rt.todays_word(answers.logged_between(DAY, DAY), DAY)
    assert _word is None and groups[0]['why'].startswith("a past game's word")


def test_logged_once_per_answer(client, answers):
    _solve(client, {'rows': _rows(found=True), 'logged': SECRET}, player=1)
    assert answers.rows == {}
    _solve(client, {'rows': _rows(found=True)}, player=1)
    assert len(answers.rows) == 1


def test_the_first_paint_carries_the_offer(client, answers):
    _settle(client)
    _offers(client)
    html = client.get('/contexto').get_data(as_text=True)
    reply = json.loads(re.search(r'const FIRST_REPLY = (.*);\n', html).group(1))
    assert reply['offers'] == [{'day': DAY.isoformat(), 'number': NUMBER}]
    assert DAY.isoformat() in reply['looked']
    assert SECRET not in html.lower()


def test_offers_off_turns_a_saved_tap_away(client, answers, monkeypatch):
    import routes.contexto as rt
    _settle(client)
    monkeypatch.setattr(rt, 'CONTEXTO_WORDS_LIVE', False)
    assert _offers(client)['offers'] == []
    reply = _solve(client, {'rows': [], 'use_day': DAY.isoformat()}, player=3)
    assert reply['offer_gone'] is True and reply['answer'] is None


def test_the_database_down_offers_nothing(client):
    # conftest's no_contexto_db: every cursor fails.
    assert _offers(client)['offers'] == []
    reply = _solve(client, {'rows': _rows(found=True)})
    assert reply['answer'] == SECRET


# --- admin ---------------------------------------------------------------------------

def test_admin_approves_a_word(client, answers, monkeypatch):
    import routes.contexto as rt
    auth = _admin_headers(monkeypatch)
    resp = client.post('/contexto_admin/approve_word', headers=auth,
                       data={'word': ' Garden ', 'played_on': DAY.isoformat()})
    assert resp.status_code == 302 and 'success' in resp.headers['Location']
    assert rt._words.get(DAY) == SECRET
    # It wins over the players.
    _settle(client, word=OTHER, players=(1, 2, 3))
    assert rt._words.get(DAY) == SECRET
    resp = client.post('/contexto_admin/unapprove_word', headers=auth,
                       data={'word': SECRET, 'played_on': DAY.isoformat()})
    assert 'success' in resp.headers['Location'] and rt._words.get(DAY) == OTHER


@pytest.mark.parametrize('word', ['two words', 'qzxqzxq', '', 'garden1', 'x' * 40])
def test_admin_refuses_a_bad_word(client, answers, monkeypatch, word):
    auth = _admin_headers(monkeypatch)
    resp = client.post('/contexto_admin/approve_word', headers=auth,
                       data={'word': word, 'played_on': DAY.isoformat()})
    assert 'error' in resp.headers['Location'] and answers.rows == {}


def test_admin_refuses_a_far_day(client, answers, monkeypatch):
    auth = _admin_headers(monkeypatch)
    for day in (DAY + timedelta(days=2), DAY - timedelta(days=5), 'soon'):
        resp = client.post('/contexto_admin/approve_word', headers=auth,
                           data={'word': SECRET, 'played_on': str(day)})
        assert 'error' in resp.headers['Location']
    assert answers.rows == {}


def test_admin_approves_tomorrows_word_early(client, answers, monkeypatch):
    # James can get tomorrow's word a day ahead of Pacific. Only players
    # whose date it is may be offered it.
    import routes.contexto as rt
    tomorrow = DAY + timedelta(days=1)
    resp = client.post('/contexto_admin/approve_word', headers=_admin_headers(monkeypatch),
                       data={'word': SECRET, 'played_on': tomorrow.isoformat()})
    assert 'success' in resp.headers['Location']
    assert rt._words.get(tomorrow) == SECRET and rt._words.get(DAY) is None


def test_the_approve_form_offers_the_days_the_server_takes(client, answers, monkeypatch):
    import routes.contexto as rt
    offered = [date.fromisoformat(d['day']) for d in rt._approve_days(DAY)]
    near = [DAY + timedelta(days=k) for k in range(-10, 11)]
    assert offered == [d for d in near if rt._admin_day(d.isoformat())]
    html = client.get('/contexto_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    picker = re.search(r'<input type="date" name="played_on"[^>]*>', html).group(0)
    assert f'value="{DAY}"' in picker and f'min="{offered[0]}"' in picker and f'max="{offered[-1]}"' in picker


def test_admin_removes_a_days_entries(client, answers, monkeypatch):
    import routes.contexto as rt
    _settle(client)
    auth = _admin_headers(monkeypatch)
    resp = client.post('/contexto_admin/remove_answer', headers=auth,
                       data={'word': SECRET, 'played_on': DAY.isoformat()})
    assert 'success' in resp.headers['Location'] and answers.rows == {} and rt._words.get(DAY) is None


def test_admin_page(client, answers, monkeypatch):
    _settle(client)
    html = client.get('/contexto_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "Today's Word" in html and 'GARDEN' in html and 'Served' in html and f'#{NUMBER}' in html


def test_admin_page_without_the_tables(client, monkeypatch):
    html = client.get('/contexto_admin', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'contexto_boards.sql' in html and 'contexto_crowd.sql' in html


def test_admin_needs_login(client):
    assert client.get('/contexto_admin').status_code == 401
    assert client.post('/contexto_admin/approve_word', data={'word': SECRET}).status_code == 401


# --- word reports --------------------------------------------------------------------

@pytest.fixture
def votes(monkeypatch):
    import routes.contexto as rt
    seen = []
    monkeypatch.setattr(rt.CONTEXTO_CROWD, 'record_vote', lambda *a, **k: seen.append(('vote',) + a))
    monkeypatch.setattr(rt.CONTEXTO_CROWD, 'retract_vote', lambda *a, **k: seen.append(('retract',) + a))
    return seen


def test_a_report_counts_for_a_word_it_could_suggest(client, votes):
    for word in ('music', 'qzxqzx'):
        resp = client.post('/contexto', json={'action': 'reject', 'word': word, 'kind': 'try',
                                              'played_on': DAY.isoformat()})
        assert resp.get_json() == {'status': 'success'}
    assert [v[1] for v in votes] == ['music']
    assert votes[0][2] == 'invalid' and votes[0][3] == str(NUMBER) and votes[0][4] == 'try'


def test_a_removed_word_takes_no_more_reports(client, votes, monkeypatch):
    import routes.contexto as rt
    monkeypatch.setattr(rt, '_corrections', {'value': frozenset({SECRET}), 'expires': float('inf')})
    client.post('/contexto', json={'action': 'reject', 'word': SECRET})
    assert votes == []
    # And it's never suggested.
    assert SECRET not in _solve(client, {'rows': _rows()})['try']


def test_a_report_taken_back(client, votes):
    client.post('/contexto', json={'action': 'restore', 'word': 'music'})
    assert votes and votes[0][0] == 'retract'


def test_reports_must_be_a_word(client, votes):
    assert client.post('/contexto', json={'action': 'reject', 'word': 'two words'}).status_code == 400
    assert client.post('/contexto', json={'action': 'nope'}).status_code == 400
