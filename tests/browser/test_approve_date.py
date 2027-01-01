"""The approve form on /blossom_admin and /smush_admin, in a tab left open
overnight: an untouched form's date moves on to the next day's board, and a
board already typed keeps the date it was typed for
(templates/_crowd_admin.html approve_date)."""

from datetime import date, timedelta

import pytest

from support import _admin_headers


@pytest.mark.parametrize('game', ['blossom', 'smush'])
def test_the_date_moves_on_overnight_only_while_no_board_is_typed(visit, monkeypatch, game):
    v = visit(phone=False)
    page = v.page
    page.set_extra_http_headers(_admin_headers(monkeypatch))

    def noon(day):
        page.clock.set_fixed_time('%sT20:00:00Z' % day.isoformat())     # in Pacific

    box = page.locator('#approve-form input[name="played_on"]')
    letter = page.locator('#approve-form input[type="text"]').first
    v.open('/%s_admin?tab=board' % game)
    day = date.fromisoformat(box.input_value())     # tomorrow
    noon(day)
    letter.focus()
    assert box.input_value() == (day + timedelta(days=1)).isoformat()

    noon(day - timedelta(days=1))
    page.reload()
    letter.fill('a')
    noon(day)
    box.focus()
    page.locator('#approve-form button[type="submit"]').focus()
    assert box.input_value() == day.isoformat()
    # Cleared for the next board, it moves on again.
    letter.fill('')
    box.focus()
    assert box.input_value() == (day + timedelta(days=1)).isoformat()
