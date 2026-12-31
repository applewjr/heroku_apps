"""One short solve per solver page, and one move per game, through the
page's own controls on a phone-sized screen.

Each solver journey types a made-up input the way a player would, waits for
the page's solve request to answer 200 and for results drawn from it to
show, and fails on any JavaScript error or failed request on the way. That
runs the page script, the POST, the Python engine, the JSON between them and
the rendering in one pass: the Python/JS contract no other test sees.

Inputs are made up, never a real game's board or answers. Selectors are ids
and the data-* hooks the page scripts already use (a class only on /fixer,
whose results have neither), so a restyle doesn't break a journey; a change
to a page's input flow does, and its journey changes with it.
"""

import json
from urllib.parse import urlsplit

import pytest


def _is_solve(path):
    """A POST to `path` that isn't one of the page's side actions (logging a
    board, a vote): those carry an "action" key, a solve doesn't."""
    def match(response):
        request = response.request
        if request.method != 'POST' or urlsplit(response.url).path != path:
            return False
        try:
            body = json.loads(request.post_data or '')
        except ValueError:
            return True          # a form post (Blossom, Fixer)
        return not (isinstance(body, dict) and 'action' in body)
    return match


def solve(v, path, act, results):
    """On a fresh `path`, run act(page); the solve POST must answer 200 and
    `results` must show, drawn from that answer, with nothing going wrong on
    the page."""
    v.open(path)
    page = v.page
    # Results already on the page (Wordle's opening picks) are marked, so only
    # ones drawn after the solve count.
    page.evaluate("sel => document.querySelectorAll(sel).forEach(el => el.dataset.stale = '1')", results)
    with page.expect_response(_is_solve(path), timeout=30_000) as reply:
        act(page)
    answer = reply.value
    assert answer.status == 200, '%s solve answered %d' % (path, answer.status)
    try:
        page.locator(':is(%s):not([data-stale])' % results).first.wait_for(state='visible', timeout=15_000)
    except Exception:
        try:
            said = answer.text()[:400]
        except Exception:
            said = '(page left)'
        raise AssertionError('no %s on %s after the solve.\nThe solve answered: %s\nOn the page: %s' % (
            results, path, said, v.problems)) from None
    v.settle()
    v.assert_clean()


def tap_keys(page, keyboard, word):
    for letter in word:
        page.locator('%s [data-key="%s"]' % (keyboard, letter)).click()


def step_through(page, next_button):
    """Tap Next until it's greyed out. It must be in the same place on the
    screen at every step: players tap it without looking, and what slid in
    under the finger used to be Start over.

    The page must not scroll either (scrollY, the last number). Chrome scrolls
    by itself to hide a change of height above the button, and iPhones don't,
    so there the button would move."""
    def place():
        return page.locator(next_button).evaluate(
            "b => { const r = b.getBoundingClientRect();"
            " return [r.left, r.top, r.width, r.height, scrollY].map(Math.round); }")
    # Well inside the screen first, so that tapping never has to scroll to it.
    page.locator(next_button).evaluate("b => b.scrollIntoView({block: 'center', behavior: 'instant'})")
    places = [place()]
    while page.locator(next_button).is_enabled():
        assert len(places) < 60, 'Next never runs out'
        page.locator(next_button).click()
        places.append(place())
    assert len(places) > 2, 'no steps to go through'
    assert places == places[:1] * len(places), 'Next moved between steps: %s' % places


@pytest.fixture
def phone(visit):
    return visit(phone=True)


# ---- the Wordle family: tap a guess in on the page's own keyboard ----

@pytest.mark.parametrize('path,picks', [('/wordle', '#recommendations'), ('/antiwordle', '#recommendations'),
                                        ('/quordle', '#global-recommendations')])
def test_wordle_family(phone, path, picks):
    solve(phone, path, lambda page: tap_keys(page, '#solver-keyboard', 'CLAMP'), picks + ' button')


def test_fixer(phone):
    def act(page):
        page.locator('input[name="must_be_present"]').fill('LMNRS')
        page.locator('input[type="submit"]').click()
    solve(phone, '/fixer', act, '.results-section')


def test_any_word(phone):
    solve(phone, '/any_word', lambda page: page.locator('#aw-starts').fill('pre'),
          '#aw-results [data-word]')


def test_wordiply(phone):
    solve(phone, '/wordiply', lambda page: page.locator('#search-input').fill('ran'),
          '#results-container [data-reject]')


def test_smush(phone):
    def act(page):
        page.locator('#smush-board input').first.click()
        page.keyboard.type('stareling')
    solve(phone, '/smush', act, '#results-container [data-play]')


def test_blossom(phone):
    def act(page):
        page.locator('#center-input').fill('e')
        for i, letter in enumerate('rstanl'):
            page.locator('#petal-%d' % i).fill(letter)
        page.locator('[onclick="selectPetal(0)"]').click()
    solve(phone, '/blossom', act, '#words table')


def test_ribbit(phone):
    # Ribbit's words follow links between squares: type STAR across the top
    # row, then link it with one drag of the Link tool, as a player does.
    def act(page):
        page.locator('[data-i="0"] input').click()
        page.keyboard.type('star')
        page.locator('[data-tool="link"]').click()
        centers = []
        for i in range(4):
            box = page.locator('[data-i="%d"]' % i).first.bounding_box()
            centers.append((box['x'] + box['width'] / 2, box['y'] + box['height'] / 2))
        page.mouse.move(*centers[0])
        page.mouse.down()
        for x, y in centers[1:]:
            page.mouse.move(x, y, steps=5)
        page.mouse.up()
        page.locator('#phase-solve').click()
    solve(phone, '/ribbit', act, '#results-container [data-play]')


def test_guess_the_phrase(phone):
    def act(page):
        page.locator('#gtp-type-toggle').click()
        page.locator('#gtp-shape').fill('???? ????')
        page.locator('#gtp-set').click()
    solve(phone, '/guess_the_phrase', act, '#gtp-answer-list [data-idx]')


def test_chainle(phone):
    def act(page):
        clues = page.locator('[data-round="0"] [data-n]')
        clues.nth(0).fill('fire')
        clues.nth(1).fill('house')
    solve(phone, '/chainle', act, '#chn-rounds .chn-show:enabled')
    phone.page.locator('[data-round="0"] .chn-show').click()
    assert phone.page.locator('[data-round="0"] .chn-row').count() == 3
    assert phone.page.locator('[data-round="0"] .chn-means:visible').count() == 3
    phone.settle()
    phone.assert_clean()


# A made-up day of rounds, as three players would have typed it.
CHAINLE_ROUNDS = ('FIRE HOUSE', 'DOCTOR NURSE', 'SNOW BASKET', 'KITCHEN GARDEN WINDOW', 'HAPPY')


def test_chainle_with_todays_rounds_filled_in(phone, monkeypatch):
    """The page fills all five rounds in by itself, one tap shows every
    answer with no solve request, and a player with other clues can clear
    them and type."""
    from datetime import datetime

    import routes.chainle as rc
    now = datetime.now(rc.PACIFIC).replace(tzinfo=None)
    monkeypatch.setattr(rc, 'rows_on', lambda first, last: [
        (now.date(), f'voter{v}', f'net{v}', '', n, clues, 'typed', now)
        for v in range(3) for n, clues in enumerate(CHAINLE_ROUNDS, 1)])
    rc._sets.forget()
    solves = []
    phone.page.on('request', lambda r: solves.append(r) if r.method == 'POST' and 'action' not in (r.post_data or '') else None)
    phone.open('/chainle')
    page = phone.page
    page.locator('[data-round="4"] .chn-said').wait_for(state='visible')
    said = [' '.join(page.locator(f'[data-round="{i}"] .chn-said').all_inner_texts()) for i in range(5)]
    assert said == list(CHAINLE_ROUNDS)
    assert page.locator('.chn-row').count() == 0             # nothing given away yet
    with page.expect_response(lambda r: '"show"' in (r.request.post_data or '')):
        page.locator('#chn-all').click()
    assert [page.locator(f'[data-round="{i}"] .chn-row').count() for i in range(5)] == [3] * 5
    assert not solves
    # The answers stay open on a reload.
    page.reload()
    assert page.locator('.chn-row').count() == 15
    page.locator('#chn-own').click()
    assert page.locator('.chn-row').count() == 0 and page.locator('.chn-said:visible').count() == 0
    # Cleared means cleared: still empty after a reload, with the rounds one tap away.
    page.reload()
    page.locator('#chn-offer-picks button').wait_for(state='visible')
    assert page.locator('.chn-said:visible').count() == 0
    page.locator('#chn-offer-picks button').click()
    assert page.locator('.chn-said:visible').count() == 10
    phone.settle()
    phone.assert_clean()


def test_semantle(phone):
    # Scores for two guesses against a word picked here, worked out with the
    # app's own data, so the solve has exactly one word to find.
    from functions import semantle as sm
    from routes import semantle as rt
    data = rt.get_data()
    secret = data.index('garden')
    guesses = [(word, '%.2f' % sm.score(data, data.index(word), secret)) for word in ('water', 'house')]
    assert all(float(score) > 0 for _word, score in guesses)

    def act(page):
        page.locator('#sem-rows input').first.click()
        for word, score in guesses:
            page.keyboard.type(word)
            page.keyboard.press('Enter')
            page.keyboard.type(score)
            page.keyboard.press('Enter')
    solve(phone, '/semantle', act, '#sem-results button')


def test_contexto(phone):
    # Positions for two far guesses against a word picked here, from the
    # app's own data: the page draws words to try.
    from functions import contexto as cx
    from routes import contexto as rt
    data = rt.get_data()
    cos = cx._cosines(data, cx._unit(data, [data.index('garden')]), 0, data.size)[:, 0]
    guesses = [(word, str(max(2, int((cos > cos[data.index(word)]).sum())))) for word in ('music', 'machine')]

    def act(page):
        page.locator('#cx-rows input').first.click()
        for word, position in guesses:
            page.keyboard.type(word)
            page.keyboard.press('Enter')
            page.keyboard.type(position)
            page.keyboard.press('Enter')
    solve(phone, '/contexto', act, '#cx-guide [data-use]')


def test_cube_clear(phone):
    # 36 tiles on the page's keyboard; the last one finishes the board.
    solve(phone, '/cube_clear', lambda page: tap_keys(page, '#cbc-keys', 'TRAINSTONELAMPRIDEXCOVERBLINDSHOPEAU'),
          '#cbc-results [data-act], #cbc-results [data-word]')


def test_circuits(phone):
    # A tile, then a box beside it: the page draws the arrow between them.
    def act(page):
        page.locator('#cc-edit').fill('SUN')
        page.locator('#cc-edit').press('Enter')
        page.locator('#cc-make-box').click()
    solve(phone, '/circuits', act, '#cc-results [data-cell]')


def _circuits_with_two_arrows_in_doubt(phone):
    # TROMBONE is next to two boxes and makes a word with neither, so both its
    # arrows are in doubt.
    def act(page):
        for word in ('SUN', '?', 'TROMBONE', '', 'FISH', '?'):
            if not word:
                page.locator('#cc-make-blank').click()
                continue
            page.locator('#cc-edit').fill(word)
            if word != '?':              # a ? moves on by itself
                page.locator('#cc-edit').press('Enter')
    solve(phone, '/circuits', act, '#cc-ask-rows [data-ask]')
    phone.page.wait_for_function("document.querySelectorAll('#cc-ask-rows .cc-ask-row').length === 2")
    return phone.page


def test_circuits_keeps_the_keyboard_on_an_answer_when_it_asks_again(phone):
    page = _circuits_with_two_arrows_in_doubt(phone)
    for there in ('[data-there]', ':not([data-there])'):
        page.locator('[data-ask="2-5"]' + there).focus()
        # Another arrow changes, so the questions are drawn again.
        page.evaluate("document.querySelector('.cc-gap[data-a=\"1\"][data-b=\"4\"]').click()")
        assert page.evaluate("document.activeElement.matches('[data-ask=\"2-5\"]%s')" % there)
    # The answer given is gone with its row: on to the next one.
    page.locator('[data-ask="2-5"][data-there]').press('Enter')
    assert page.evaluate("document.activeElement.matches('[data-ask=\"1-2\"]')")
    phone.settle()
    phone.assert_clean()


def test_circuits_asks_about_arrows_the_game_may_not_have(phone):
    page = _circuits_with_two_arrows_in_doubt(phone)
    asked = page.locator(':is([data-ask="1-2"], [data-ask="2-5"])[data-there]')
    drawn = page.locator('#cc-board .cc-gap.on')
    before = drawn.count()
    page.locator('[data-ask="2-5"][data-there]').click()
    assert asked.count() == 1 and drawn.count() == before
    page.locator('[data-ask="1-2"]:not([data-there])').click()
    assert asked.count() == 0 and drawn.count() == before - 1
    # What was said is kept with the board, and never asked again; an arrow
    # taken off goes back with a tap.
    page.reload()
    page.locator('#cc-results [data-cell]').first.wait_for()
    phone.settle()
    assert asked.count() == 0 and drawn.count() == before - 1
    page.locator('.cc-gap[data-a="1"][data-b="2"]').click()
    assert drawn.count() == before
    phone.settle()
    phone.assert_clean(fits=True)


def test_typeshift(phone):
    def act(page):
        for i, column in enumerate(['CBH', 'AO', 'TG']):
            page.locator('[data-i="%d"]' % i).first.fill(column)
    solve(phone, '/typeshift', act, '#ts-results [data-word]')


def test_four_by_three(phone):
    def act(page):
        for i, word in enumerate(['RED', 'BLUE', 'GREEN', 'CAT', 'DOG', 'COW', 'APPLE', 'PEAR', 'PLUM']):
            page.locator('[data-i="%d"]' % i).first.fill(word)
    solve(phone, '/4x3', act, '#fbt-results [data-act]')


def test_connections(phone):
    words = ['RED', 'BLUE', 'GREEN', 'PINK', 'IRON', 'GOLD', 'TIN', 'ZINC',
             'MARS', 'VENUS', 'EARTH', 'SATURN', 'ARM', 'LEG', 'KNEE', 'ELBOW']

    def act(page):
        for i, word in enumerate(words):
            page.locator('.con-input[data-i="%d"]' % i).fill(word)
    solve(phone, '/connections', act, '#con-results [data-act]')


def test_strands(phone):
    # 48 tiles on the page's keyboard, a made-up board of trees; the last one
    # finishes the board and starts the solve, which opens on Hints.
    solve(phone, '/strands', lambda page: tap_keys(page, '#str-keys', 'WMAPLEOBIRCHOCEDARDASPENLLARCHAALDERNROWANDHAZEL'),
          '#str-results [data-act]')


def test_waffle(phone):
    # test_waffle.py's made-up starting board: its 21 letters on the page's
    # keyboard, then each tile tapped to its color (once yellow, twice
    # green), then Solve, which opens on Hints.
    letters, colors = 'SLDMEREWNAATEMILFGFID', 'gyxygxyxxygxyxyxgxxyg'

    def act(page):
        tap_keys(page, '#waf-keys', letters)
        for i, color in enumerate(colors):
            for _ in range({'x': 0, 'y': 1, 'g': 2}[color]):
                page.locator('#waf-board .waf-tile[data-i="%d"]' % i).click()
        page.locator('#waf-solve').click()
    solve(phone, '/waffle', act, '#waf-results [data-act]')
    phone.page.locator('#waf-modes [data-mode="solve"]').click()
    step_through(phone.page, '#waf-results .waf-actions [data-act="step"].primary')
    phone.assert_clean()


def test_weaver(phone):
    # A made-up board, typed in; the solve opens on Hints. One rung shown
    # letter then word, then on Answers a word Weaver "refused": the ladder
    # comes again without it, and the word waits in the hidden pile.
    def act(page):
        page.locator('#wv-start').fill('COLD')
        page.locator('#wv-end').fill('WARM')
    solve(phone, '/weaver', act, '#wv-results [data-act]')
    page = phone.page
    page.locator('#wv-modes [data-mode="help"]').click()
    page.locator('#wv-results [data-act="letter"][data-k="1"]').click()
    page.locator('#wv-results [data-act="word"][data-k="1"]').click()
    page.locator('#wv-modes [data-mode="solve"]').click()
    page.locator('#wv-results [data-act="reject"]').first.click()
    with page.expect_response(_is_solve('/weaver')) as reply:
        page.locator('#wv-results .confirm-refused').click()
    assert reply.value.status == 200
    page.locator('#wv-results .wv-hidden-pile [data-act="restore"]').wait_for()
    phone.settle()
    phone.assert_clean()


def _solvable_four_by_six():
    """A made-up 4x6 board the engine can finish: most shuffles can't be, so
    seeded shuffles are tried until one can, the same one every run."""
    import random

    from functions import four_by_six as fbs
    rng = random.Random(6)
    tiles = list(fbs.COLORS * fbs.WIDTH)
    for _ in range(200):
        rng.shuffle(tiles)
        try:
            if fbs.solve(fbs.parse_board(''.join(tiles))):
                return ''.join(tiles)
        except fbs.SearchLimit:
            pass
    raise AssertionError('no solvable 4x6 board in 200 shuffles')


def test_four_by_six(phone):
    board = _solvable_four_by_six()

    def act(page):
        for color in board:
            page.locator('[data-c="%s"]' % color).first.click()
    solve(phone, '/4x6', act, '#fbs-results > *')
    phone.page.locator('#fbs-modes [data-mode="solve"]').click()
    step_through(phone.page, '#fbs-next')
    phone.assert_clean()


def test_firsts(phone):
    # Every tile, then (the page switches to marking by itself) one green
    # starting tile, and one clue's length.
    def act(page):
        tap_keys(page, '#fst-keys', 'STARELINGOPADUMCHKE')
        page.locator('#fst-board [data-i="0"]').click()
        page.locator('[data-len="0"]').fill('4')
    solve(phone, '/firsts', act, '#fst-results [data-show], #fst-results [data-step]')


def _tap_until_played(page, canvas, tries=20):
    """Tap the middle of a game's board until the game takes it as a move:
    games ignore taps while an opening animation runs."""
    played = []
    page.on('request', lambda r: urlsplit(r.url).path == '/game-play' and played.append(r))
    box = page.locator(canvas).bounding_box()
    for _ in range(tries):
        page.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        page.wait_for_timeout(300)
        if played:
            return


def _umbra(page):
    _tap_until_played(page, '#gameCanvas')


def _kintsugi(page):
    page.locator('#hexModalConfirm').click()
    _tap_until_played(page, '#gameCanvas')


def _tilt_connect4(page):
    page.locator('[data-value="pvc_coral"]').click()
    page.locator('[data-value="1"]').click()      # Beginner
    _tap_until_played(page, '#game')


def _thread(page):
    page.locator('#runBtn').click()


# ---- the games that run in the page: one move each ----
# A game's first move is logged (templates/_game_play.html), so that request
# answering proves the move went through the game's own code.

@pytest.mark.parametrize('path,move', [('/umbra', _umbra), ('/kintsugi', _kintsugi),
                                       ('/tiltconnect4', _tilt_connect4), ('/thread', _thread)])
def test_game_first_move(phone, path, move):
    phone.open(path)
    with phone.page.expect_response(lambda r: urlsplit(r.url).path == '/game-play') as reply:
        move(phone.page)
    assert reply.value.status == 204
    phone.settle()
    phone.assert_clean()


def test_doghorse_round(phone):
    # Round 1 of a made-up puzzle (tests/browser/conftest.py): move a word
    # with the keyboard, as the board allows, lock in, and get a score back.
    phone.open('/doghorse')
    page = phone.page
    page.locator('#dgh-demo-go').click()
    page.locator('#dgh-board button').nth(1).focus()
    for _ in range(4):
        page.keyboard.press('Shift+ArrowRight')
    with page.expect_response(lambda r: urlsplit(r.url).path == '/doghorse/score') as reply:
        page.locator('#dgh-lock').click()
    assert reply.value.status == 200
    page.locator('#dgh-score').wait_for(state='visible')
    phone.settle()
    phone.assert_clean()
