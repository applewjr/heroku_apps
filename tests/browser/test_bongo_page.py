"""/bongo on a phone: a board entered on the page's keyboard and grid, a board
from the offer with its hints, what Bongo did with a word, and James's paste
and approval.

The boards are tests/test_bongo_boards.py's made-up ones, in its in-memory
table.
"""

from datetime import datetime, timedelta
from itertools import islice, product

import pytest

import routes.bongo as rt
from support import _admin_headers
from test_bongo_boards import BOARD, DATA, LETTERS, _words, boards  # noqa: F401 (a fixture)
from test_solve_journeys import _is_solve


@pytest.fixture
def phone(visit, boards, monkeypatch):      # noqa: F811
    """A phone, with the in-memory boards and the real day: the page works
    the day out for itself. Every confirm is a yes."""
    monkeypatch.setattr(rt, '_game_now', lambda: datetime.now(rt.GAME_TZ))
    v = visit(phone=True)
    v.page.on('dialog', lambda dialog: dialog.accept())
    return v


def _offer(boards):                         # noqa: F811
    """A board approved today, looked up once, so the page arrives with its
    offer."""
    today = rt._game_today()
    boards.approve(today, BOARD)
    for day in (today, today - timedelta(days=1)):
        rt._boards.get(day)


def _mark(page, tool, i):
    page.locator('#bgo-tools [data-tool="%s"]' % tool).click()
    page.locator('.bgo-sq[data-i="%d"]' % i).click()


def _enter(page):
    """DATA, entered as a player would."""
    for ch in LETTERS:
        page.locator('#bgo-keys [data-key="%s"]' % ch).click()
    for ch, (_n, points) in DATA['tiles'].items():
        page.locator('#bgo-tray [data-val="%s"]' % ch).fill(str(points))
    for i, m in enumerate(''.join(DATA['grid'])):
        if m != '1':
            _mark(page, m, i)
    for r, c in enumerate(DATA['line']):
        if c >= 0:
            _mark(page, 'line', r * 5 + c)


def test_a_board_entered_on_the_page(phone):
    phone.open('/bongo')
    page = phone.page
    done = page.locator('#bgo-done')
    assert done.is_disabled()
    _enter(page)
    with page.expect_response(_is_solve('/bongo')) as reply:
        done.click()
    assert reply.value.request.post_data_json['board'] == DATA
    page.locator('#bgo-results .bgo-rows').wait_for()
    # The board is still there after a reload, solved, without the keyboard.
    with page.expect_response(_is_solve('/bongo')) as reply:
        page.reload()
    assert reply.value.request.post_data_json['board'] == DATA
    page.locator('#bgo-results .bgo-rows').wait_for()
    assert page.locator('#bgo-keys').is_hidden()
    phone.settle()
    phone.assert_clean(fits=True)


def test_mistakes_while_entering_are_put_right(phone):
    phone.open('/bongo')
    page = phone.page
    for ch in 'abab':
        page.keyboard.press(ch)
    page.keyboard.press('Backspace')
    page.locator('#bgo-tray [data-less="A"]').click()
    _mark(page, '2', 7)
    _mark(page, '3', 7)
    _mark(page, '3', 8)
    _mark(page, '3', 8)
    # One bonus square a row: another on the row moves it.
    _mark(page, 'line', 0)
    _mark(page, 'line', 3)
    state = page.evaluate("JSON.parse(localStorage.getItem('bongoSolverState_v1'))")
    assert (''.join(state['added']), state['values']) == ('AB', {'A': 5})
    assert [(i, m) for i, m in enumerate(state['mult']) if m > 1] == [(7, 3)] and state['line'] == [3, -1, -1, -1, -1]
    assert page.locator('#bgo-done').is_disabled()
    phone.assert_clean(fits=True)


def test_an_offered_boards_hints_come_one_at_a_time(phone, boards):     # noqa: F811
    _offer(boards)
    phone.open('/bongo')
    page = phone.page
    with page.expect_response(_is_solve('/bongo')) as reply:
        page.locator('.bgo-shared-pick').click()
    assert reply.value.request.post_data_json['board'] == DATA
    plan = reply.value.json()['plan']
    rows = page.locator('#bgo-results .bgo-row')
    rows.first.wait_for()
    assert rows.count() == (6 if plan['bonus'] else 5)
    # Nothing is given away before it's asked for.
    shown = page.locator('#bgo-board .bgo-sq.tile, #bgo-board .bgo-sq.slot')
    words = [w.upper() for w in _words(plan)]
    assert shown.count() == 0 and not any(w in page.locator('#bgo-results').inner_text() for w in words)

    first = plan['rows'][0]
    button = page.locator('#bgo-results [data-row="0"] [data-act="hint"]')
    button.evaluate("b => b.scrollIntoView({block: 'center', behavior: 'instant'})")

    def place(k=0):
        return page.locator('#bgo-results [data-row="%d"]' % k).evaluate(
            "b => { const r = b.getBoundingClientRect(); return [r.top, r.height, scrollY].map(Math.round); }")
    before = place(), place(4)
    button.click()
    assert page.locator('.bgo-sq.slot').count() == len(first['word']) and page.locator('.bgo-sq.tile').count() == 0
    button.click()
    assert page.locator('.bgo-sq.tile').count() == 1
    button.click()
    assert first['word'].upper() in page.locator('#bgo-results [data-row="0"]').inner_text()
    assert page.locator('.bgo-sq.tile').count() == len(first['word'])
    # No hint moves the next one's button.
    assert (place(), place(4)) == before
    # Answers: the whole board.
    page.locator('#bgo-modes [data-mode="solve"]').click()
    assert shown.count() == sum(ch != '.' for row in plan['grid'] for ch in row)
    assert all(w in page.locator('#bgo-results').inner_text() for w in words)
    phone.settle()
    phone.assert_clean(fits=True)
    # A board on offer, left as it is, never votes for itself.
    assert [row[1] for row in boards.rows.values()] == ['admin']


def test_telling_it_what_bongo_did_with_a_word(phone, boards):          # noqa: F811
    _offer(boards)
    phone.open('/bongo')
    page = phone.page
    with page.expect_response(_is_solve('/bongo')) as reply:
        page.locator('.bgo-shared-pick').click()
    page.locator('#bgo-modes [data-mode="solve"]').click()
    plan = reply.value.json()['plan']
    word = next(w['word'] for w in plan['rows'] if w and w['common'])
    cross = page.locator('#bgo-results [data-act="reject"][data-word="%s"]' % word).first

    cross.click()
    with page.expect_response(_is_solve('/bongo')) as reply:
        page.locator('.reject-confirm .confirm-mark').click()
    assert reply.value.request.post_data_json['marks'] == {word: False}
    with page.expect_response(_is_solve('/bongo')) as reply:
        page.locator('#bgo-results [data-act="unmark"]').click()
    assert reply.value.request.post_data_json['marks'] == {}

    page.locator('#bgo-results:not(.stale)').wait_for()
    cross.click()
    with page.expect_response(_is_solve('/bongo')) as reply:
        page.locator('.reject-confirm .confirm-refused').click()
    assert reply.value.request.post_data_json['exclude'] == [word]
    page.locator('#bgo-results:not(.stale) [data-act="restore"]').wait_for()
    assert page.locator('#bgo-results .bgo-word', has_text=word.upper()).count() == 0

    page.locator('#bgo-missing-word').fill('zzz')
    page.locator('#bgo-missing button').click()
    page.locator('.bgo-toast', has_text="can't be spelled").wait_for()
    phone.settle()


def test_hidden_and_marked_words_stop_at_what_the_server_takes(phone, boards):     # noqa: F811
    # One more and every solve would be refused.
    _offer(boards)
    phone.open('/bongo')
    page = phone.page
    page.locator('.bgo-shared-pick').click()
    page.locator('#bgo-modes [data-mode="solve"]').click()
    full = [''.join(w) for w in islice(product('qxz', repeat=5), rt.MAX_EXCLUDE)]
    page.evaluate("""full => {
        const state = JSON.parse(localStorage.getItem('bongoSolverState_v1'));
        state.hidden = full;
        state.marks = Object.fromEntries(full.map(w => [w, true]));
        localStorage.setItem('bongoSolverState_v1', JSON.stringify(state));
    }""", full)
    with page.expect_response(_is_solve('/bongo')) as reply:
        page.reload()
    assert reply.value.status == 200
    cross = page.locator('#bgo-results:not(.stale) [data-act="reject"]').first
    for answer, taken, back in (('.confirm-refused', 'exclude', 'restore'), ('.confirm-mark', 'marks', 'unmark')):
        cross.click()
        page.locator('.reject-confirm ' + answer).click()
        page.locator('.bgo-toast.warn', has_text='the most we can take').wait_for()
        # Taking one back is still a tap, and sends one fewer.
        with page.expect_response(_is_solve('/bongo')) as reply:
            page.locator('#bgo-results [data-act="%s"]' % back).first.click()
        assert reply.value.status == 200 and len(reply.value.request.post_data_json[taken]) == len(full) - 1
    phone.settle()
    phone.assert_clean()


def test_a_word_typed_while_the_last_report_is_on_its_way_stays(phone, boards):    # noqa: F811
    _offer(boards)
    phone.open('/bongo')
    page = phone.page
    with page.expect_response(_is_solve('/bongo')) as reply:
        page.locator('.bgo-shared-pick').click()
    word = _words(reply.value.json()['plan'])[0]
    held = []
    page.route('**/bongo', lambda route: held.append(route) if 'suggest_missing' in (route.request.post_data or '')
               else route.continue_())
    box, send = page.locator('#bgo-missing-word'), page.locator('#bgo-missing button')
    for typed, kept in (('other', 'other'), (word, '')):
        box.fill(word)
        with page.expect_request(lambda r: 'suggest_missing' in (r.post_data or '')):
            send.click()
        box.fill(typed)
        with page.expect_response(lambda r: 'suggest_missing' in (r.request.post_data or '')):
            held.pop().continue_()
        page.locator('.bgo-toast', has_text='in our list already').wait_for()
        assert box.input_value() == kept
        page.locator('.bgo-toast').wait_for(state='detached')
    phone.settle()
    phone.assert_clean()


def test_how_to_use_opens_from_the_keyboard(phone):
    phone.open('/bongo')
    page = phone.page
    toggle, body = page.locator('#instructions-toggle'), page.locator('.instructions-body')
    for key, is_open in (('Enter', True), ('Space', False), ('Enter', True)):
        toggle.press(key)
        assert (toggle.get_attribute('aria-expanded'), body.is_visible()) == (str(is_open).lower(), is_open)
    page.reload()
    assert toggle.get_attribute('aria-expanded') == 'true' and body.is_visible()
    phone.assert_clean(fits=True)


def test_not_my_board_brings_the_offer_back(phone, boards):             # noqa: F811
    _offer(boards)
    phone.open('/bongo')
    page = phone.page
    page.locator('.bgo-shared-pick').click()
    page.locator('#bgo-not-mine').click()
    assert page.locator('.bgo-shared-pick').is_visible() and page.locator('#bgo-keys').is_visible()
    assert page.locator('#bgo-tray .bgo-chip').count() == 0
    phone.settle()
    phone.assert_clean(fits=True)


def test_a_pasted_board_approved(phone, boards, monkeypatch):           # noqa: F811
    page = phone.page
    page.set_extra_http_headers(_admin_headers(monkeypatch))
    phone.open('/bongo_admin')
    page.locator('#approve-entry a').click()
    today = rt._game_today().isoformat()
    status = page.locator('#bgo-paste-status')
    tiles = [ch * n + str(points) for ch, (n, points) in DATA['tiles'].items()]
    grid = [row.replace('1', '.') for row in DATA['grid']]
    line = ''.join(str(c + 1) for c in DATA['line'] if c >= 0)

    def paste(*lines):
        page.locator('#bgo-paste-text').fill('\n'.join(lines))
        page.locator('#bgo-paste-fill').click()
        return status.inner_text()

    for lines, why in (
            ([' '.join(tiles[1:])] + grid + [line], '25'), ([' '.join(tiles + ['A99'])] + grid + [line], 'different points'),
            ([' '.join(tiles)] + grid[:4] + [line], 'Found 5'), ([' '.join(tiles)] + grid[:4] + ['..4..', line], 'Row 5'),
            ([' '.join(tiles)] + grid + ['3066'], 'bonus line'), ([' '.join(tiles)] + grid + ['3033'], 'no row skipped'),
            ([' '.join(tiles)] + ['.....'] * 5 + [line], 'no x2 or x3')):
        assert why in paste(today, *lines), lines
        assert page.locator('#bgo-approve-btn').is_disabled()
    # Split tiles, small letters and rows sharing a line are all fine.
    tiles = ' '.join(tiles).lower()
    assert 'Filled' in paste(today, tiles, ' / '.join(grid), line)
    page.locator('#bgo-results .bgo-rows').wait_for()
    with page.expect_navigation():
        page.locator('#bgo-approve-btn').click()
    assert 'Approved the board' in page.locator('body').inner_text()
    assert list(boards.rows) == [(BOARD, 'admin', rt._game_today())]
    # Its board opens in the editor again, to change and approve.
    page.locator('.board-open').click()
    page.locator('#bgo-results .bgo-rows').wait_for()
    assert page.locator('#bgo-approve-btn').is_enabled()
    page.locator('#bgo-clear').click()
    assert 'Still to enter' in page.locator('#bgo-approve-status').inner_text()
    phone.settle()
