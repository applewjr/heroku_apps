"""Chainle's today's rounds (routes/chainle.py): the rounds early players
type, filled in for the players after them; which puzzle's day a round
belongs to; James's approvals; and the Today's Rounds tab.

Nothing here reaches a real database: secret_pass points at the production
JawsDB. Most tests swap the module's table functions for an in-memory
stand-in (MemoryRounds); the SQL itself is checked against test_blossom's
scripted fake. Each simulated player is a different X-Forwarded-For, which
is what helpers.client_ip reads: an IPv4 address each, or IPv6 ones where a
test needs players on one network. Clue words come from the tiny test
vocabulary (test_chainle_solver), never a real round.
"""

import json
import re
from collections import Counter
from datetime import date, datetime, time as clock, timedelta
from html import escape as _escape
from urllib.parse import unquote_plus

import pytest

import routes.chainle as rc
from support import _admin_headers, _ScriptedDB
from test_chainle import tiny  # noqa: F401

DAY = date(2026, 10, 28)
# One made-up day on one site, another site's, and two more for the limit on
# sets. A players' set is offered only with all five rounds.
R1, R2, R3, R4, R5 = ['snow', 'foot'], ['doctor', 'nurse'], ['fire', 'police'], ['basket', 'room', 'game'], ['big']
DAY_ROUNDS = (R1, R2, R3, R4, R5)
OTHER1, OTHER2 = ['cat', 'phone'], ['station', 'board']
OTHER_DAY = (OTHER1, OTHER2, ['man', 'thing'], ['large', 'huge', 'tiny'], ['small'])
THIRD_DAY = (['hospital', 'ball'], ['little', 'room'], ['game', 'nurse'], ['snow', 'cat', 'fire'], ['huge'])
FOURTH_DAY = (['handset', 'doctor'], ['football', 'big'], ['snowball', 'police'], ['feet', 'station', 'phone'], ['tiny'])
IPS = [f'203.0.113.{n}' for n in range(1, 60)]
# Three /64s of one /48: three players on one network.
ONE_NETWORK = ['2001:db8:1:1::1', '2001:db8:1:2::1', '2001:db8:1:3::1']
FAQ_Q = "Can it fill in today's rounds?"


def escape(text):
    """As Jinja writes it."""
    return _escape(text).replace('&#x27;', '&#39;')


def _words(clues):
    """A round as the page gets it: its words upper case, in the order typed."""
    return [c.upper() for c in clues]


def _text(clues):
    """A round as it is stored."""
    return ' '.join(_words(clues))


class MemoryRounds:
    """Stands in for chainle_boards: store_round and the admin actions
    write here, and rows_on reads back, rows in routes.chainle's
    _ROUND_COLUMNS order. One row per (day, voter, site, tab), as the
    table's unique key keeps it."""

    def __init__(self):
        self.rows = {}
        self.offsets = {}
        self.ticks = 0
        # The Pacific time players type at; None: 6 AM on their own date.
        self.typed_at = None
        self.reads = 0

    def _tick(self, day):
        self.ticks += 1
        return (self.typed_at or datetime.combine(day, clock(6))) + timedelta(seconds=self.ticks)

    def store(self, day, voter, prefix, round_no, clues, utc_offset, source):
        self.rows[(day, voter, '', round_no)] = (day, voter, prefix, '', round_no, clues, source, self._tick(day))
        self.offsets[(day, voter, round_no)] = utc_offset

    def _drop(self, keep):
        gone = [k for k, r in self.rows.items() if not keep(r)]
        for k in gone:
            del self.rows[k]
        return len(gone)

    def approve(self, day, site, rounds):
        # A whole set: the site's earlier approval that day goes first.
        self.unapprove(day, site)
        for round_no, clues in sorted(rounds.items()):
            self.rows[(day, rc.APPROVAL, site, round_no)] = (
                day, rc.APPROVAL, None, site, round_no, clues, rc.APPROVAL, self._tick(day))

    def unapprove(self, day, site):
        return self._drop(lambda r: not (r[0] == day and r[3] == site and r[6] == rc.APPROVAL))

    def remove_rounds(self, day, clue_texts):
        keys = {rc.clue_key(text) for text in clue_texts}
        return self._drop(lambda r: not (self._typed(r, day) and rc.clue_key(r[5]) in keys))

    def remove_players(self, day, voters):
        return self._drop(lambda r: not (self._typed(r, day) and r[1] in voters))

    @staticmethod
    def _typed(r, day):
        """A player's row in the puzzle of `day`, as the DELETEs' window has it."""
        start, end = rc._puzzle_hours(day)
        return r[6] != rc.APPROVAL and start <= r[7] < end

    def rows_on(self, first, last):
        self.reads += 1
        return [r for r in self.rows.values() if first <= r[0] <= last]

    def players(self):
        return [r for r in self.rows.values() if r[6] != rc.APPROVAL]

    def approvals(self):
        return {(r[3], r[4]): r[5] for r in self.rows.values() if r[6] == rc.APPROVAL}


@pytest.fixture
def rounds(monkeypatch, tiny):
    """The in-memory table, today's rounds live on /chainle, no memo between
    reads, and Pacific's date set, so these tests exercise the rules; the
    dark launch and the memo have tests of their own."""
    mem = MemoryRounds()
    monkeypatch.setattr(rc, 'store_round', mem.store)
    monkeypatch.setattr(rc, 'store_approval', mem.approve)
    monkeypatch.setattr(rc, 'remove_approval', mem.unapprove)
    monkeypatch.setattr(rc, 'remove_rounds', mem.remove_rounds)
    monkeypatch.setattr(rc, 'remove_players', mem.remove_players)
    monkeypatch.setattr(rc, 'rows_on', mem.rows_on)
    monkeypatch.setattr(rc, 'CHAINLE_ROUNDS_LIVE', True)
    monkeypatch.setattr(rc._sets, 'fresh', 0)
    rc._sets.forget()
    monkeypatch.setattr(rc, '_today', lambda: DAY)
    monkeypatch.setitem(_on, 'day', DAY)
    monkeypatch.setattr(rc, '_puzzle_today', lambda: _on['day'])
    return mem


# The day whose puzzle is on (rc._puzzle_today).
_on = {'day': DAY}


def _log(client, ip, round_no, clues, day=DAY, source='typed', offset=-420, path='/chainle', headers=None):
    resp = client.post(path, json={'action': 'log_round', 'round_no': round_no, 'clues': clues,
                                   'played_on': day.isoformat(), 'utc_offset': offset, 'source': source},
                       headers={'X-Forwarded-For': ip, **(headers or {})})
    assert resp.status_code == 200 and resp.get_json() == {'status': 'success'}


def _play(client, ips, *by_tab):
    """Each player logs these rounds, the first in tab 1 and so on (None
    skips a tab)."""
    for ip in ips:
        for tab, clues in enumerate(by_tab, 1):
            if clues:
                _log(client, ip, tab, clues)


def _board(client, day=DAY):
    """What the page is sent while the puzzle of `day` is on."""
    before, _on['day'] = _on['day'], day
    try:
        resp = client.post('/chainle', json={'action': 'todays_rounds'})
    finally:
        _on['day'] = before
    assert resp.status_code == 200
    return resp.get_json()


def _sets(client, day=DAY):
    """Its sets, without the day and the answers they come with."""
    return [{'site': s['site'], 'rounds': s['rounds']} for s in _board(client, day)['sets']]


def _whens(client, day=DAY):
    return [s['when'] for s in _board(client, day)['sets']]


def _crowd(*by_round):
    """A players' set as the page gets it: {round: clue words}."""
    return {'site': '', 'rounds': {str(n): _words(c) for n, c in by_round}}


def _day(by_tab=DAY_ROUNDS):
    """A players' whole set as the page gets it."""
    return _crowd(*enumerate(by_tab, 1))


# --- the players' rounds ------------------------------------------------------

def test_three_players_make_a_round_count_and_two_wait(client, rounds):
    _play(client, IPS[:2], *DAY_ROUNDS)
    assert _sets(client) == []
    _play(client, IPS[2:3], *DAY_ROUNDS)
    assert _sets(client) == [_day()]


def test_players_on_one_network_count_once(client, rounds):
    _play(client, ONE_NETWORK, *DAY_ROUNDS)
    assert _sets(client) == []
    _play(client, IPS[:2], *DAY_ROUNDS)
    assert _sets(client) == [_day()]


def test_a_later_entry_in_a_tab_replaces_the_first(client, rounds):
    _play(client, IPS[:3], *DAY_ROUNDS)
    _log(client, IPS[0], 1, OTHER1)
    assert _sets(client) == []
    assert len(rounds.players()) == 15


def test_rounds_players_typed_together_make_one_set(client, rounds):
    _play(client, IPS[:3], *DAY_ROUNDS)
    assert _sets(client) == [_day()]


def test_a_set_with_fewer_than_five_rounds_is_never_offered(client, rounds, tiny, monkeypatch):
    # James, 2026-10-29: a set of one round was offered beside a whole one.
    tiny()
    _play(client, IPS[:3], *DAY_ROUNDS[:4])
    assert _sets(client) == []
    html = _tab(client, monkeypatch)
    assert '<b>Set 1</b>' not in html and 'Nothing to offer yet.' in html
    assert 'formaction="/chainle_admin/remove_set"' not in html
    assert 'Typed by <b>' not in html
    assert 'its set has only 4 of 5 rounds' in html
    _play(client, IPS[:3], None, None, None, None, R5)
    assert _sets(client) == [_day()]


def test_one_shared_player_keeps_two_rounds_apart(client, rounds):
    _play(client, IPS[:3], R1, R2)
    _play(client, IPS[2:5], None, None, R3, R4, R5)
    assert _sets(client) == []
    _play(client, IPS[3:4], R1, R2)
    assert _sets(client) == [_day()]


def test_more_than_half_wins_a_round_and_a_tie_leaves_it_blank(client, rounds):
    _play(client, IPS[:3], *DAY_ROUNDS)
    _play(client, IPS[3:6], R1, OTHER2)
    # Round 2 is tied, so the set has four rounds.
    assert _sets(client) == []
    _play(client, IPS[6:7], R1, R2)
    assert _sets(client) == [_day()]


def test_a_round_keeps_the_order_it_was_typed_in(client, rounds, tiny, monkeypatch):
    # James typed DOLLAR then CONSUMPTION and saw them swapped (2026-10-28).
    tiny()
    _approve(client, monkeypatch, 'chainle.io', round1_1='snow', round1_2='foot')
    assert rounds.approvals() == {('chainle.io', 1): 'SNOW FOOT'}
    assert _sets(client) == [{'site': 'chainle.io', 'rounds': {'1': ['SNOW', 'FOOT']}}]
    assert 'SNOW + FOOT' in _tab(client, monkeypatch)


def test_players_who_typed_a_round_the_other_way_round_still_agree(client, rounds):
    _play(client, IPS[:2], ['snow', 'foot'], *DAY_ROUNDS[1:])
    _play(client, IPS[2:3], ['foot', 'snow'], *DAY_ROUNDS[1:])
    # Three players count, shown in the order most of them typed.
    assert _sets(client)[0]['rounds']['1'] == ['SNOW', 'FOOT']


def test_a_round_goes_in_the_latest_tab_two_of_its_players_used(client, rounds):
    _play(client, IPS[:3], *DAY_ROUNDS)
    # Four more came in at round 3 and typed it into tab 1.
    _play(client, IPS[3:7], R3, R4, R5)
    assert _sets(client) == [_day()]


def test_a_triple_is_round_4_and_one_word_is_round_5(client, rounds):
    _play(client, IPS[:3], R1, R2, R3, R5, R4)
    assert _sets(client) == [_day()]


def test_round_placement():
    assert rc._round_of('FIRE POLICE', Counter({1: 4, 3: 2})) == 3
    assert rc._round_of('FIRE POLICE', Counter({1: 4, 3: 1})) == 1
    assert rc._round_of('FIRE POLICE', Counter({2: 1, 3: 1})) == 3
    assert rc._round_of('FIRE POLICE', Counter({5: 2, 1: 1})) == 3
    assert rc._round_of('BASKET GAME ROOM', Counter({1: 3})) == 4
    assert rc._round_of('BIG', Counter({2: 3})) == 5


def test_at_most_three_sets_most_players_first(client, rounds):
    _play(client, IPS[0:6], *DAY_ROUNDS)
    _play(client, IPS[6:11], *OTHER_DAY)
    _play(client, IPS[11:15], *THIRD_DAY)
    _play(client, IPS[15:18], *FOURTH_DAY)
    assert _sets(client) == [_day(), _day(OTHER_DAY), _day(THIRD_DAY)]


def test_an_edited_round_counts(client, rounds):
    _play(client, IPS[:2], *DAY_ROUNDS)
    _play(client, IPS[2:3], None, *DAY_ROUNDS[1:])
    _log(client, IPS[2], 1, R1, source='edited')
    assert _sets(client) == [_day()]


def test_unknown_words_and_wrong_clocks_store_nothing(client, rounds):
    _log(client, IPS[0], 1, ['snow', 'zebra'])
    _log(client, IPS[0], 1, R1, day=DAY - timedelta(days=3))
    assert rounds.rows == {}
    _log(client, IPS[0], 1, R1, day=DAY + timedelta(days=1))
    assert len(rounds.rows) == 1


def test_the_players_clock_is_kept_when_it_is_a_real_one(client, rounds):
    _log(client, IPS[0], 1, R1, offset=-420)
    _log(client, IPS[1], 1, R1, offset=99999)
    assert set(rounds.offsets.values()) == {-420, None}


@pytest.mark.parametrize('change', [
    {'round_no': 0}, {'round_no': 6}, {'round_no': '1'}, {'round_no': True},
    {'clues': 'snow foot'}, {'clues': []}, {'clues': ['snow', 'foot', 'ball', 'board']},
    {'clues': ['snow', 'snow']}, {'clues': ['snow1', 'foot']},
    {'source': 'loaded'}, {'played_on': 'today'},
])
def test_anything_but_a_round_is_a_400(client, rounds, change):
    good = {'action': 'log_round', 'round_no': 1, 'clues': R1, 'played_on': DAY.isoformat(), 'source': 'typed'}
    assert client.post('/chainle', json={**good, **change}).status_code == 400
    assert rounds.rows == {}


def test_the_rounds_are_the_same_whatever_a_player_says_the_date_is(client, rounds):
    # A tab left open from before 2026-12-26 still sends one.
    _play(client, IPS[:3], *DAY_ROUNDS)
    for sent in ({}, {'played_on': '2031-01-01'}, {'played_on': 'nonsense'}):
        resp = client.post('/chainle', json={'action': 'todays_rounds', **sent})
        assert resp.status_code == 200 and [s['rounds'] for s in resp.get_json()['sets']] == [_day()['rounds']]


# --- which puzzle a round belongs to -------------------------------------------
# By the clock, midnight to midnight Eastern, never by the player's own date.

def test_a_puzzles_day_runs_midnight_to_midnight_eastern():
    assert rc.puzzle_day(datetime(2026, 10, 27, 20, 59)) == date(2026, 10, 27)
    assert rc.puzzle_day(datetime(2026, 10, 27, 21, 0)) == DAY == rc.puzzle_day(datetime(2026, 10, 28, 20, 59))
    assert rc._puzzle_hours(DAY) == (datetime(2026, 10, 27, 21), datetime(2026, 10, 28, 21))


def test_players_on_either_date_settle_one_puzzle_together(client, rounds):
    # 11 PM Pacific on the 27th: the 28th's puzzle is on, and it's already
    # the 28th for two of these three.
    rounds.typed_at = datetime(2026, 10, 27, 23, 0)
    _play_on(client, DAY - timedelta(days=1), IPS[:1], *DAY_ROUNDS)
    _play(client, IPS[1:3], *DAY_ROUNDS)
    assert _sets(client) == [_day()] and _whens(client) == ['today']


def test_yesterdays_puzzle_typed_late_is_never_todays(client, rounds, tiny, monkeypatch):
    # Settled on its own day, then typed again by three players after the
    # new puzzle was out.
    tiny()
    _play_on(client, DAY - timedelta(days=1), IPS[:3], *OTHER_DAY)
    _play(client, IPS[3:6], *OTHER_DAY)
    assert _sets(client) == [_day(OTHER_DAY)] and _whens(client) == ['yesterday']
    assert "Yesterday's puzzle, typed late" in _tab(client, monkeypatch)
    _play(client, IPS[6:9], *DAY_ROUNDS)
    assert _sets(client) == [_day(), _day(OTHER_DAY)] and _whens(client) == ['today', 'yesterday']


# --- approvals ----------------------------------------------------------------

def _form(client, monkeypatch, path, **form):
    return client.post(path, data=form, headers=_admin_headers(monkeypatch))


def _approve(client, monkeypatch, site, day=DAY, **boxes):
    """The tab's approve form: one box per clue, round<n>_<m>."""
    return _form(client, monkeypatch, '/chainle_admin/approve_rounds',
                 played_on=day.isoformat(), site=site, tab='rounds', **boxes)


def test_an_approval_comes_first_and_the_players_fill_its_blank_rounds(client, rounds, tiny, monkeypatch):
    tiny()
    _play(client, IPS[:3], *DAY_ROUNDS)
    _play(client, IPS[3:6], *OTHER_DAY)
    resp = _approve(client, monkeypatch, 'chainle.io', round1_1='snow', round1_2='foot',
                    round2_1='doctor', round2_2='nurse')
    assert resp.status_code == 302
    assert 'Approved 2 rounds of chainle.io for 10-28' in unquote_plus(resp.location)
    assert 'tab=rounds' in resp.location
    assert _sets(client) == [{**_day(), 'site': 'chainle.io'}, _day(OTHER_DAY)]


def _play_on(client, day, ips, *by_tab):
    for ip in ips:
        for tab, clues in enumerate(by_tab, 1):
            _log(client, ip, tab, clues, day=day)


def test_yesterdays_sets_stay_on_offer_a_day_longer(client, rounds, tiny, monkeypatch):
    # James, 2026-11-30: players still on yesterday's puzzle get its set too,
    # after today's: the players' set and his approval alike.
    tiny()
    before, after = DAY - timedelta(days=1), DAY + timedelta(days=1)
    _play_on(client, before, IPS[:3], *OTHER_DAY)
    _approve(client, monkeypatch, 'chainle.org', day=before, **{
        f'round{n}_{m}': w for n, clues in enumerate(THIRD_DAY, 1) for m, w in enumerate(clues, 1)})
    _play(client, IPS[3:6], *DAY_ROUNDS)
    assert _sets(client) == [_day(), {**_day(THIRD_DAY), 'site': 'chainle.org'}, _day(OTHER_DAY)]
    # Two days on, it's gone; the day after offers today's.
    assert _sets(client, day=after) == [_day()]
    assert _sets(client, day=DAY + timedelta(days=2)) == []
    # The admin tab says so under the day.
    monkeypatch.setitem(_on, 'day', after)
    html = _tab(client, monkeypatch)
    assert "Also offered, a day longer: 10-27's sets 1 and 2." in html
    assert "Also offered, a day longer: 10-28's set 1." in html


def test_yesterdays_set_never_goes_past_the_limit(client, rounds, tiny, monkeypatch):
    tiny()
    _play_on(client, DAY - timedelta(days=1), IPS[6:9], *FOURTH_DAY)
    _play(client, IPS[:3], *DAY_ROUNDS)
    _play(client, IPS[9:12], *OTHER_DAY)
    _play(client, IPS[12:15], *THIRD_DAY)
    assert len(_sets(client)) == rc.TODAYS_SETS_MAX
    assert _day(FOURTH_DAY) not in _sets(client)
    # Switched off, a day with none of its own offers nothing.
    assert _sets(client, day=DAY + timedelta(days=1)) != []
    monkeypatch.setattr(rc, 'OFFER_YESTERDAY', False)
    rc._sets.forget()
    assert _sets(client, day=DAY + timedelta(days=1)) == []


def test_an_approval_shared_with_yesterday_stays_todays(client, rounds, tiny, monkeypatch):
    # James dated it, so it's never taken for yesterday's, nor offered twice.
    tiny()
    _play_on(client, DAY - timedelta(days=1), IPS[:3], *DAY_ROUNDS)
    rounds.approve(DAY, 'chainle.io', {n: _text(c) for n, c in enumerate(DAY_ROUNDS, 1)})
    assert _sets(client) == [{**_day(), 'site': 'chainle.io'}] and _whens(client) == ['today']


def test_a_players_set_short_of_rounds_still_fills_an_approval(client, rounds, tiny, monkeypatch):
    # Never offered on its own, but its rounds fill the approval's blanks.
    tiny()
    _play(client, IPS[:3], R1, R2, R3)
    _approve(client, monkeypatch, 'chainle.io', round1_1='snow', round1_2='foot',
             round4_1='basket', round4_2='room', round4_3='game')
    assert _sets(client) == [{'site': 'chainle.io', 'rounds': {str(n): _words(c) for n, c in
                                                               enumerate(DAY_ROUNDS[:4], 1)}}]


def test_an_approval_needs_no_players(client, rounds, tiny, monkeypatch):
    tiny()
    _approve(client, monkeypatch, 'chainle.org', round5_1='big')
    assert _sets(client) == [{'site': 'chainle.org', 'rounds': {'5': ['BIG']}}]


def test_an_approval_is_the_sites_whole_set_and_replaces_the_last(client, rounds, tiny, monkeypatch):
    tiny()
    _approve(client, monkeypatch, 'chainle.io', round1_1='Snow', round1_2=' foot ', round5_1='big')
    assert rounds.approvals() == {('chainle.io', 1): 'SNOW FOOT', ('chainle.io', 5): 'BIG'}
    _approve(client, monkeypatch, 'chainle.org', round5_1='big')
    _approve(client, monkeypatch, 'chainle.io', round1_1='cat', round1_2='phone', round2_1='doctor', round2_2='nurse')
    assert rounds.approvals() == {('chainle.io', 1): 'CAT PHONE', ('chainle.io', 2): 'DOCTOR NURSE',
                                  ('chainle.org', 5): 'BIG'}


def test_each_site_has_its_own_approval(client, rounds, tiny, monkeypatch):
    tiny()
    for site in rc.BOARD_SITES:
        _approve(client, monkeypatch, site, round5_1='big')
    assert [s['site'] for s in _sets(client)] == list(rc.BOARD_SITES)


@pytest.mark.parametrize('site, boxes, error', [
    ('example.com', {'round1_1': 'snow', 'round1_2': 'foot'}, 'Choose a date and a site'),
    # Not one since 2026-10-31: it has no consistent daily game.
    ('chaindle.org', {'round1_1': 'snow', 'round1_2': 'foot'}, 'Choose a date and a site'),
    ('chainle.io', {}, "Type at least one round's clue words"),
    ('chainle.io', {'round1_1': 'snow'}, 'Round 1 takes 2 clue words'),
    ('chainle.io', {'round4_1': 'snow', 'round4_2': 'foot'}, 'Round 4 takes 3 clue words'),
    ('chainle.io', {'round1_1': 'snow', 'round1_2': 'zebra'}, "Round 1: a word isn't in the solver's list"),
    ('chainle.io', {'round2_1': 'snow', 'round2_2': 'snow'}, 'Round 2:'),
    ('chainle.io', {'round3_1': 'snow foot', 'round3_2': 'ball'}, 'Round 3:'),
])
def test_the_approve_form_refuses_anything_but_rounds(client, rounds, tiny, monkeypatch, site, boxes, error):
    tiny()
    resp = _approve(client, monkeypatch, site, **boxes)
    assert error in unquote_plus(resp.location)
    assert rounds.rows == {}


def test_approving_a_players_set_copies_its_rounds(client, rounds, tiny, monkeypatch):
    tiny()
    _play(client, IPS[:3], *DAY_ROUNDS)
    html = _tab(client, monkeypatch)
    assert all(f'name="site" value="{site}"' in html for site in rc.BOARD_SITES)
    fields = _set_form(html, 'players')
    resp = _form(client, monkeypatch, '/chainle_admin/approve_rounds', site='chainle.org', **fields)
    assert resp.status_code == 302
    assert rounds.approvals() == {('chainle.org', n): _text(c) for n, c in enumerate(DAY_ROUNDS, 1)}
    assert _sets(client) == [{**_day(), 'site': 'chainle.org'}]


def test_undo_takes_back_one_sites_day(client, rounds, tiny, monkeypatch):
    tiny()
    rounds.approve(DAY, 'chainle.io', {1: _text(R1)})
    rounds.approve(DAY, 'chainle.org', {1: _text(OTHER1)})
    _play(client, IPS[:3], R1)
    resp = _form(client, monkeypatch, '/chainle_admin/unapprove_rounds', played_on=DAY.isoformat(), site='chainle.io')
    assert 'Approval undone' in unquote_plus(resp.location)
    assert set(rounds.approvals()) == {('chainle.org', 1)}
    assert len(rounds.players()) == 3
    resp = _form(client, monkeypatch, '/chainle_admin/unapprove_rounds', played_on=DAY.isoformat(), site='chainle.io')
    assert 'Nothing of chainle.io was approved for 10-28' in unquote_plus(resp.location)


def _set_form(html, kind, day=DAY):
    """The hidden fields of the first set card's form of this kind for `day`
    on the tab: 'players' (a set the players settled) or 'typed'."""
    marker = 'remove_set' if kind == 'players' else 'remove_typed_set'
    form = next(f for f in re.findall(r'<form method="POST" action="/chainle_admin/approve_rounds" '
                                      r'class="set-approve">(.*?)</form>', html, re.S)
                if f'formaction="/chainle_admin/{marker}"' in f
                and f'name="played_on" value="{day.isoformat()}"' in f)
    return dict(re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)"', form))


def _tab(client, monkeypatch):
    return client.get('/chainle_admin?tab=rounds', headers=_admin_headers(monkeypatch)).get_data(as_text=True)


def test_a_set_one_player_typed_can_be_approved(client, rounds, tiny, monkeypatch):
    tiny()
    _play(client, IPS[:1], *DAY_ROUNDS)
    assert _sets(client) == []
    fields = _set_form(_tab(client, monkeypatch), 'typed')
    resp = _form(client, monkeypatch, '/chainle_admin/approve_rounds', site='chainle.org', **fields)
    assert 'Approved 5 rounds of chainle.org' in unquote_plus(resp.location)
    assert _sets(client) == [{'site': 'chainle.org',
                              'rounds': {str(n): _words(c) for n, c in enumerate(DAY_ROUNDS, 1)}}]
    assert 'in set 1' in _tab(client, monkeypatch)


def test_remove_on_a_typed_set_deletes_only_those_players_day(client, rounds, tiny, monkeypatch):
    tiny()
    _play(client, IPS[:2], *DAY_ROUNDS)
    _play(client, IPS[2:3], R1, R2)          # agrees on two rounds, typed no more
    _log(client, IPS[0], 1, R1, day=DAY + timedelta(days=1))
    rounds.approve(DAY, 'chainle.io', {1: _text(R1)})
    fields = _set_form(_tab(client, monkeypatch), 'typed')   # most players first: the two
    resp = _form(client, monkeypatch, '/chainle_admin/remove_typed_set', **fields)
    assert 'Removed 10 entries on 10-28' in unquote_plus(resp.location)
    left = rounds.players()
    assert sorted((r[0], r[5]) for r in left) == sorted([(DAY, _text(R1)), (DAY, _text(R2)),
                                                         (DAY + timedelta(days=1), _text(R1))])
    assert len({r[1] for r in left if r[0] == DAY}) == 1    # the third player's two rounds
    assert rounds.approvals() == {('chainle.io', 1): _text(R1)}
    # Pressed again from the same page: those players have nothing left.
    resp = _form(client, monkeypatch, '/chainle_admin/remove_typed_set', **fields)
    assert 'Nobody has exactly that set any more' in unquote_plus(resp.location)


def test_remove_on_a_players_set_deletes_every_entry_of_its_rounds(client, rounds, tiny, monkeypatch):
    tiny()
    _play(client, IPS[:3], *DAY_ROUNDS)
    _play(client, IPS[3:4], R1)
    _play(client, IPS[4:5], OTHER1)
    rounds.approve(DAY, 'chainle.org', {5: 'SMALL'})
    fields = _set_form(_tab(client, monkeypatch), 'players')
    resp = _form(client, monkeypatch, '/chainle_admin/remove_set', **fields)
    assert 'Removed 16 entries on 10-28' in unquote_plus(resp.location)
    assert [r[5] for r in rounds.players()] == [_text(OTHER1)]
    assert rounds.approvals() == {('chainle.org', 5): 'SMALL'}


def test_remove_refuses_anything_but_a_set(client, rounds, tiny, monkeypatch):
    tiny()
    for path in ('remove_set', 'remove_typed_set'):
        resp = _form(client, monkeypatch, f'/chainle_admin/{path}', played_on=DAY.isoformat(), round1_1='sn0w')
        assert 'Not a set' in unquote_plus(resp.location)
        resp = _form(client, monkeypatch, f'/chainle_admin/{path}', played_on=DAY.isoformat())
        assert 'Not a set' in unquote_plus(resp.location)


# --- the Today's Rounds tab ---------------------------------------------------

def test_the_tab_shows_the_sets_and_every_round_typed(client, rounds, tiny, monkeypatch):
    tiny()
    _play(client, IPS[:3], *DAY_ROUNDS)
    _log(client, IPS[9], 1, OTHER1)
    rounds.approve(DAY, 'chainle.org', {5: 'SMALL'})
    html = client.get('/chainle_admin?tab=rounds', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'id="rounds-tab" class="tab-content active"' in html
    assert 'your chainle.org' in html and '<b>Set 2</b> &middot; 3 players' in html
    assert 'SNOW + FOOT' in html and 'DOCTOR + NURSE' in html
    assert 'CAT + PHONE' in html and 'needs 2 more players' in html
    assert 'Every round players typed: 6 (5 in a set)' in html
    # Only players who typed all five rounds: the player of one round isn't a set.
    assert 'Sets players typed (all 5 rounds): 1' in html and 'Typed by <b>3 players</b>' in html
    # Approve and Remove work on whole sets; a round on its own has neither.
    assert 'remove_round_group' not in html
    # Live in this fixture; dark, it says what would be.
    assert '>Offered<' in html and 'Would be offered' not in html
    # One Approve button per site, and a link to each game.
    for site in rc.BOARD_SITES:
        assert f'name="site" value="{site}"' in html
        assert f'href="https://{site}/"' in html
    # One box per clue word: two for rounds 1-3, three for 4, one for 5.
    for n, count in rc.ROUND_CLUES.items():
        assert f'name="round{n}_{count}"' in html and f'name="round{n}_{count + 1}"' not in html


def test_the_tab_lists_only_players_who_typed_all_five_rounds(client, rounds, tiny, monkeypatch):
    # James, 2026-10-29: he doesn't want to see the others.
    tiny()
    _play(client, IPS[:1], *DAY_ROUNDS)
    _play(client, IPS[1:2], OTHER1, OTHER2)
    html = _tab(client, monkeypatch)
    assert 'Sets players typed (all 5 rounds): 1' in html and html.count('Typed by <b>') == 1
    assert _set_form(html, 'typed')['round5_1'] == 'BIG'
    # Their rounds are still in the list of every round.
    assert 'CAT + PHONE' in html


def test_the_tab_works_when_the_word_lists_fail(client, rounds, monkeypatch):
    # tiny's own database fails every statement, so the word lists can't load.
    _play(client, IPS[:3], *DAY_ROUNDS)
    html = client.get('/chainle_admin?tab=rounds', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "Couldn't read the word lists" in html and 'SNOW + FOOT' in html


def test_the_tab_says_when_the_table_is_missing(client, tiny, monkeypatch):
    tiny(fail='chainle_boards')
    html = client.get('/chainle_admin?tab=rounds', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert 'Has mysql_tables/chainle_boards.sql been run?' in html
    assert 'id="reports-tab"' in html


# --- live, the dark launch it goes back to, the memo, and failures ------------

def test_todays_rounds_are_live_on_chainle(client):
    # James's call, 2026-10-29. The other tests here set the flag; this one
    # reads it as the code ships, so going dark again is a deliberate change.
    html = client.get('/chainle').get_data(as_text=True)
    assert 'id="chn-offer"' in html and FAQ_Q in html


def test_while_dark_rounds_are_logged_and_none_offered(client, rounds, monkeypatch):
    monkeypatch.setattr(rc, 'CHAINLE_ROUNDS_LIVE', False)
    _play(client, IPS[:3], *DAY_ROUNDS)
    assert len(rounds.players()) == 15
    assert _sets(client) == []
    html = client.get('/chainle').get_data(as_text=True)
    assert 'id="chn-offer"' not in html and FAQ_Q not in html
    assert "action: 'log_round'" in html


def test_the_page_carries_the_offer_once_live(client, rounds):
    html = client.get('/chainle').get_data(as_text=True)
    assert 'id="chn-offer"' in html and FAQ_Q in html
    # Credit to the players who typed them, as on /ribbit.
    assert "Other players already entered today's rounds" in html
    assert 'Players entered more than one set of rounds' in html
    assert 'chainleSolverState_v1' in html and '"/chainle"' in html
    assert '<meta name="robots" content="noindex' not in html and '<p class="chn-dev-note">' not in html


def _round_words(html):
    """The clue words each round card shows as text, as the page arrives."""
    cards = re.findall(r'<p class="chn-words"([^>]*)>(.*?)</p>', html, re.S)
    return [re.findall(r'<span class="chn-said">([A-Z]+)</span>', words) if 'hidden' not in attrs else None
            for attrs, words in cards]


def test_todays_rounds_are_in_the_page_itself(client, rounds, tiny):
    # For search engines and the first paint: the clues and hints, before
    # any script, from memory alone.
    _play(client, IPS[:3], *DAY_ROUNDS)
    assert _round_words(client.get('/chainle').get_data(as_text=True)) == [None] * 5    # not looked up yet
    solved = _board(client)['sets'][0]['solved']
    reads = rounds.reads
    html = client.get('/chainle').get_data(as_text=True)
    assert rounds.reads == reads
    assert _round_words(html) == [_words(c) for c in DAY_ROUNDS]
    assert 'Rounds for Wednesday, October 28,' in html
    shown = re.sub(r'<script.*?</script>', '', html, flags=re.S)
    for n in '12345':
        assert escape(solved[n]['hint']) in shown
        assert f'>{solved[n]["suggestions"][0]["word"]}<' not in shown      # hidden until asked for


def test_the_page_picks_no_set_when_there_are_two(client, rounds):
    _play(client, IPS[:3], *DAY_ROUNDS)
    _play(client, IPS[3:6], *OTHER_DAY)
    assert len(_sets(client)) == 2
    assert _round_words(client.get('/chainle').get_data(as_text=True)) == [None] * 5


def test_yesterdays_rounds_are_never_filled_in_by_themselves(client, rounds):
    _play_on(client, DAY - timedelta(days=1), IPS[:3], *DAY_ROUNDS)
    assert _whens(client) == ['yesterday']
    assert _round_words(client.get('/chainle').get_data(as_text=True)) == [None] * 5


def test_each_set_comes_with_the_solvers_own_replies(client, rounds):
    _play(client, IPS[:3], *DAY_ROUNDS)
    [s] = _board(client)['sets']
    for n, clues in enumerate(DAY_ROUNDS, 1):
        kind = 'meaning' if len(clues) == 1 else 'bridge'
        assert s['solved'][str(n)] == client.post('/chainle', json={'clues': clues, 'kind': kind}).get_json()


def test_the_rounds_come_without_answers_while_the_word_data_is_down(client, rounds, monkeypatch):
    _play(client, IPS[:3], *DAY_ROUNDS)
    monkeypatch.setattr(rc, 'get_data', lambda: None)
    [s] = _board(client)['sets']
    assert s['solved'] == {} and s['rounds'] == _day()['rounds']
    assert client.get('/chainle').status_code == 200


def test_the_rounds_are_read_at_most_once_a_minute(client, rounds, monkeypatch):
    monkeypatch.setattr(rc._sets, 'fresh', 60)
    _play(client, IPS[:3], *DAY_ROUNDS)
    assert _sets(client) == _sets(client) == [_day()]
    assert rounds.reads == 1


def test_a_failed_read_keeps_the_rounds_and_never_costs_the_page(client, rounds, monkeypatch):
    # One failed read keeps the last good sets on offer and isn't tried
    # again for ROUNDS_RETRY_SECONDS (memo.py).
    _play(client, IPS[:3], *DAY_ROUNDS)
    assert _sets(client) == [_day()]
    fired, calls = [], []
    monkeypatch.setattr(rc.alerts, 'alert_throttled', lambda check, **fields: fired.append(check))

    def broken(first, last):
        calls.append(first)
        raise RuntimeError('Failed getting connection; pool exhausted')

    monkeypatch.setattr(rc, 'rows_on', broken)
    assert _sets(client) == _sets(client) == [_day()]
    assert len(calls) == 1 and fired == ['chainle_board_read_failed']
    assert client.get('/chainle').status_code == 200
    # With no sets known yet (a fresh dyno), none, and still the page.
    rc._sets.forget()
    assert _sets(client) == [] and client.get('/chainle').status_code == 200


def test_a_missing_table_costs_the_round_never_the_request(client, tiny, monkeypatch):
    fired = []
    monkeypatch.setattr(rc.alerts, 'alert_throttled', lambda check, **fields: fired.append(check))
    monkeypatch.setattr(rc, '_today', lambda: DAY)
    tiny(fail='chainle_boards')
    _log(client, IPS[0], 1, R1)
    assert fired == ['chainle_board_log_failed']


def test_the_sql_writes_and_reads_the_right_columns(monkeypatch):
    db = _ScriptedDB()
    monkeypatch.setattr(rc, 'db_cursor', db)
    rc.store_round(DAY, 'v' * 32, 'p' * 32, 2, 'DOCTOR NURSE', -420, 'edited')
    sql, params = db.statements('INSERT INTO chainle_boards (played_on, voter_hash, prefix_hash')[0]
    assert 'ON DUPLICATE KEY UPDATE' in sql and 'new.clues' in sql
    assert params[:7] == (DAY, 'v' * 32, 'p' * 32, 2, 'DOCTOR NURSE', -420, 'edited')
    rc.rows_on(DAY, DAY)
    assert db.statements('FROM chainle_boards WHERE played_on BETWEEN')[0][1] == (DAY, DAY)
    rc.store_approval(DAY, 'chainle.io', {5: 'BIG', 1: 'FOOT SNOW'})
    approvals = db.statements('INSERT INTO chainle_boards (played_on, voter_hash, site')
    assert [p[3] for _sql, p in approvals] == [1, 5]
    assert all(p[1] == rc.APPROVAL and p[2] == 'chainle.io' and p[5] == rc.APPROVAL for _sql, p in approvals)
    rc.remove_approval(DAY, 'chainle.io')
    # The approval's own DELETE (a whole set replaces the last), then Undo's.
    assert [p for _sql, p in db.statements('AND site = %s AND source = %s')] == [(DAY, 'chainle.io', rc.APPROVAL)] * 2
    rc.remove_rounds(DAY, ['BIG', 'SNOW FOOT'])
    # Whichever order each player typed the words in.
    # Only entries of that puzzle: midnight to midnight Eastern, whatever
    # date each player's was.
    puzzle = (date(2026, 10, 27), date(2026, 10, 29), datetime(2026, 10, 27, 21), datetime(2026, 10, 28, 21))
    assert db.statements('AND clues IN (%s, %s, %s)')[0][1] == (*puzzle, rc.APPROVAL, 'BIG', 'FOOT SNOW', 'SNOW FOOT')
    rc.remove_players(DAY, ['a' * 32])
    assert db.statements('AND voter_hash IN (%s)')[0][1] == (*puzzle, rc.APPROVAL, 'a' * 32)
    assert db.commits == 5


# --- the /chainle page ---------------------------------------------------------

def test_while_dark_chainle_logs_rounds_and_offers_none(client, rounds, monkeypatch):
    monkeypatch.setattr(rc, 'CHAINLE_ROUNDS_LIVE', False)
    _play(client, IPS[:3], *DAY_ROUNDS)
    assert len(rounds.players()) == 15
    assert _sets(client) == []
    monkeypatch.setattr(rc, 'CHAINLE_ROUNDS_LIVE', True)
    assert _sets(client) == [_day()]


def test_reports_carry_the_rounds_kind(client, rounds, monkeypatch):
    votes = []
    monkeypatch.setattr(rc.CHAINLE_CROWD, 'record_vote', lambda *args: votes.append(args))
    body = {'action': 'refuse', 'word': 'ball', 'clues': ['snow', 'foot'], 'kind': 'bridge'}
    assert client.post('/chainle', json=body).get_json()['result'] == 'recorded'
    assert [vote[3] for vote in votes] == ['bridge']


def test_the_faq_entry_shows_only_while_rounds_are_on(client, rounds, monkeypatch):
    for live in (False, True):
        monkeypatch.setattr(rc, 'CHAINLE_ROUNDS_LIVE', live)
        html = client.get('/chainle').get_data(as_text=True)
        blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        faq = next(d for d in map(json.loads, blocks) if d.get('@type') == 'FAQPage')
        assert (FAQ_Q in [q['name'] for q in faq['mainEntity']]) is live
        assert (FAQ_Q in html) is live


def test_players_are_never_told_how_rounds_are_chosen(client, rounds):
    html = client.get('/chainle').get_data(as_text=True).lower()
    for hint in ('for everyone', 'players agreed', 'three players', '3 players', 'serve_crowd',
                 'link_min', 'one per network', 'more than half'):
        assert hint not in html, f'page hints at how rounds are chosen: {hint!r}'
