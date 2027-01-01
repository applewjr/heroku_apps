"""/spelltower on a phone: a tower typed on the page's keyboard, a board from
the offer stepped through and played, and James's paste and approval.

The boards are tests/test_spelltower_boards.py's made-up ones, in its
in-memory table.
"""

import threading
from datetime import datetime, timedelta

import pytest

import routes.spelltower as rt
from support import _admin_headers
from test_solve_journeys import _is_solve, step_through
from test_spelltower_boards import BOARD, OTHER, OTHER_ROWS, ROWS, boards  # noqa: F401 (a fixture)


@pytest.fixture
def phone(visit, boards, monkeypatch):      # noqa: F811
    """A phone, with the in-memory boards and the real day: the page works
    the day out for itself. Every confirm is a yes."""
    monkeypatch.setattr(rt, '_game_now', lambda: datetime.now(rt.GAME_TZ))
    v = visit(phone=True)
    v.page.on('dialog', lambda dialog: dialog.accept())
    return v


def _offer(boards):                         # noqa: F811
    """Both games' boards approved today, looked up once, so the page arrives
    with its offer."""
    today = rt._game_today()
    boards.approve(today, BOARD, 'puzzmo')
    boards.approve(today, OTHER, 'yahoo')
    for day in (today, today - timedelta(days=1)):
        rt._boards.get(day)


def _tiles(page):
    return page.evaluate("JSON.parse(localStorage.getItem('spellTowerSolverState_v1')).tiles.join('')")


def test_a_tower_typed_on_the_pages_keyboard(phone):
    phone.open('/spelltower')
    page = phone.page
    for ch in ''.join(ROWS):
        page.locator('#spt-keys [data-key="%s"]' % ch.upper()).click()
        if ch.islower():
            page.locator('#spt-keys [data-key="*"]').click()
    assert _tiles(page) == ''.join(ROWS)
    # It waits for Done, so the stars can be checked first.
    assert '3 stars and 4 blank tiles' in page.locator('#spt-hint').inner_text()
    with page.expect_response(_is_solve('/spelltower')) as reply:
        page.locator('#spt-done').click()
    assert reply.value.request.post_data_json['board'] == ROWS
    for _ in range(3):
        page.locator('#spt-results [data-act="hint"]').click()
    word = page.locator('#spt-results .spt-word').inner_text()
    assert word.lower() == reply.value.json()['plan']['route'][0]['word']
    # The board is still there after a reload.
    page.reload()
    page.locator('#spt-results [data-act]').first.wait_for()
    assert _tiles(page) == ''.join(ROWS)
    phone.settle()
    phone.assert_clean(fits=True)


def test_a_star_goes_on_the_letter_just_typed_or_the_one_tapped(phone):
    phone.open('/spelltower')
    page = phone.page
    for key in ('a', 'b', '*', 'q', '*', ' ', 'c'):
        page.keyboard.press('Space' if key == ' ' else key)
    # B's star; none on Q, a row tile.
    assert _tiles(page) == 'AbQ_C'
    page.locator('.spt-tile[data-i="0"]').click()
    page.locator('#spt-keys [data-key="*"]').click()
    page.locator('.spt-tile[data-i="1"]').click()
    page.keyboard.press('*')
    assert _tiles(page) == 'aBQ_C'
    phone.assert_clean()


def test_an_offered_board_is_stepped_through_and_played(phone, boards):     # noqa: F811
    _offer(boards)
    phone.open('/spelltower')
    page = phone.page
    picks = page.locator('.spt-shared-pick')
    assert ["Puzzmo's board" in t for t in picks.all_inner_texts()] == [True, False]
    with page.expect_response(_is_solve('/spelltower')) as reply:
        picks.nth(1).click()
    assert reply.value.request.post_data_json['board'] == OTHER_ROWS
    plan = reply.value.json()['plan']
    page.locator('#spt-modes [data-mode="solve"]').click()
    step_through(page, '#spt-walk-next')
    last = plan['route'][-1]['word'].upper()
    assert last in page.locator('#spt-walk-text').inner_text()

    # Playing the route's next word asks the server nothing.
    phone.settle()
    asked = []
    page.on('request', lambda request: asked.append(request.method) if request.method == 'POST' else None)
    page.locator('#spt-results [data-act="played"][data-list="route"]').click()
    first = plan['route'][0]
    assert page.locator('#spt-results .spt-played').inner_text() == 'Played: %s %s' % (
        first['word'].upper(), format(first['points'], ','))
    now = page.locator('.spt-tile').evaluate_all("els => els.map(e => e.classList.contains('empty') ? '.' : '#').join('')")
    assert now == ''.join('.' if ch == '.' else '#' for ch in ''.join(first['after']))
    total = format(plan['points'] + plan['bonus'], ',')
    assert total in page.locator('#spt-results .spt-summary').inner_text()
    page.locator('#spt-undo').click()
    assert page.locator('#spt-results .spt-step[data-list="route"]').count() == len(plan['route'])
    assert asked == []
    phone.settle()
    phone.assert_clean(fits=True)


def test_a_pasted_board_approved_for_yahoo(phone, boards, monkeypatch):     # noqa: F811
    page = phone.page
    page.set_extra_http_headers(_admin_headers(monkeypatch))
    phone.open('/spelltower_admin/board')
    today = rt._game_today()
    status = page.locator('#spt-paste-status')

    def paste(*lines):
        page.locator('#spt-paste-text').fill('\n'.join(lines))
        page.locator('#spt-paste-fill').click()

    paste(today.isoformat(), *ROWS[:5], ROWS[5] + 'X', *ROWS[6:])
    assert 'Row 6' in status.inner_text() and 'has 10 tiles' in status.inner_text()
    assert page.locator('.spt-approve-btn').first.is_disabled()
    # Stars marked with * in an all-capitals paste, its rows split by /.
    starred = ['/'.join(''.join('*' + ch.upper() if ch.islower() else ch for ch in row) for row in ROWS)]
    paste(today.isoformat(), *starred)
    assert '3 stars and 4 blank tiles' in status.inner_text()
    page.locator('#spt-results [data-act]').first.wait_for()
    with page.expect_navigation():
        page.locator('.spt-approve-btn', has_text='Yahoo').click()
    assert 'Approved the Yahoo board' in page.locator('body').inner_text()
    row = boards.rows[(BOARD, 'admin:yahoo', today)]
    assert row[rt.SITE] == 'yahoo' and row[rt.ROUTE]
    # Approved, so the next board starts empty.
    assert page.evaluate("localStorage.getItem('spellTowerApproveState_v1')") is None
    phone.assert_clean()


def test_undo_after_a_reload_taps_tiles_on_the_board_without_the_word(phone, boards, monkeypatch):      # noqa: F811
    _offer(boards)
    phone.open('/spelltower')
    page = phone.page
    page.locator('.spt-shared-pick').first.click()
    page.locator('#spt-results [data-act="hint"]').wait_for()
    page.locator('#spt-modes [data-mode="solve"]').click()
    page.locator('#spt-results [data-act="played"][data-list="route"]').click()
    page.reload()
    page.locator('#spt-results .spt-played').wait_for()
    empty = page.locator('.spt-tile.empty')
    gone = int(empty.first.get_attribute('data-i'))
    # The solver's answer for the board without the word is held back.
    answer, solve = threading.Event(), rt.solve_request
    monkeypatch.setattr(rt, 'solve_request', lambda data: answer.wait(20) and solve(data))
    page.locator('#spt-undo').click()
    assert empty.count() == 0
    page.locator('.spt-tile[data-i="%d"]' % gone).click()
    letter = ROWS[gone // 9][gone % 9].upper()
    assert letter != '_' and page.locator('#spt-trace-word').inner_text() == letter
    answer.set()
    phone.settle()
    phone.assert_clean()


def test_how_to_use_and_the_admin_tabs_work_from_the_keyboard(phone, boards, monkeypatch):      # noqa: F811
    page = phone.page
    page.set_extra_http_headers(_admin_headers(monkeypatch))
    phone.open('/spelltower')
    toggle, body = page.locator('#instructions-toggle'), page.locator('.instructions-body')
    for key, is_open in (('Enter', True), ('Space', False), ('Enter', True)):
        toggle.press(key)
        assert (toggle.get_attribute('aria-expanded'), body.is_visible()) == (str(is_open).lower(), is_open)
    page.reload()
    assert toggle.get_attribute('aria-expanded') == 'true' and body.is_visible()
    phone.open('/spelltower_admin')
    for name, tab in (('Player Reports', 'reports'), ('Removed Words', 'invalid'), ('Added Words', 'added'),
                      ("Today's Boards", 'boards')):
        page.get_by_role('button', name=name, exact=True).press('Enter')
        assert page.locator('.tab-content:visible').evaluate_all('els => els.map(e => e.id)') == [tab + '-tab']
    phone.assert_clean()
