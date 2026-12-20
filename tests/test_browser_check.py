"""monitoring/browser_check.py: what a page may send the deployed staging app,
which shares prod's database. The browser side is in tests/browser."""

import json

import pytest

from monitoring.browser_check import live_request


@pytest.mark.parametrize('page, method, path, body, allowed, detail', [
    # Reads: a GET, today's boards, a plain solve.
    ('/doghorse', 'GET', '/doghorse/puzzle', None, True, None),
    ('/circuits', 'POST', '/circuits', '{"action": "todays_boards"}', True, None),
    ('/any_word', 'POST', '/any_word', '{"starts_with": ""}', True, None),
    # Everything else is blocked, and the run says what it was.
    ('/circuits', 'POST', '/circuits', '{"action": "log_board", "board": []}', False,
     'POST /circuits action=log_board'),
    ('/umbra', 'POST', '/game-play', '{"game": "umbra"}', False, 'POST /game-play'),
    ('/blossom', 'POST', '/blossom', 'must_have=t&may_have=raine', False, 'POST /blossom, not a JSON solve'),
    ('/circuits', 'POST', '/circuits', '["todays_boards"]', False, 'POST /circuits, not a JSON solve'),
    ('/circuits', 'POST', '/circuits', None, False, 'POST /circuits, not a JSON solve'),
    ('/circuits', 'PUT', '/circuits', '{}', False, 'PUT /circuits'),
    (None, 'POST', '/circuits', '{}', False, 'POST /circuits'),
    # Scores can settle Semantle's answer, which logs it; a fresh page has none.
    ('/semantle', 'POST', '/semantle', '{"rows": [{"word": "house", "score": "100.00"}]}', False,
     'POST /semantle with scores (can log an answer)'),
    ('/semantle', 'POST', '/semantle', '{"rows": [{"word": "house", "score": ""}]}', True, None),
    # So can a Contexto row at position 1.
    ('/contexto', 'POST', '/contexto', '{"rows": [{"word": "house", "position": "1"}]}', False,
     'POST /contexto with positions (can log an answer)'),
    ('/contexto', 'POST', '/contexto', '{"rows": [{"word": "house", "position": ""}]}', True, None),
])
def test_a_live_page_may_send_only_reads(page, method, path, body, allowed, detail):
    assert live_request(page, method, path, body) == (allowed, detail)


def test_a_solve_on_a_live_page_logs_no_use():
    # Semantle solves on load with first_solve set: it goes through without
    # the flag, so a staging check never counts as a player's use.
    allowed, body = live_request('/semantle', 'POST', '/semantle',
                                 json.dumps({'rows': [], 'day': '2026-12-13', 'first_solve': True}))
    assert allowed and json.loads(body) == {'rows': [], 'day': '2026-12-13'}
