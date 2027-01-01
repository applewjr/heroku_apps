"""Today's boards on /ribbit, on a phone: picked from the first screen, their
words in view, and the player's own game first next time.

The boards are made up, in place of routes/ribbit.py's read of the day's.
"""

from datetime import timedelta

import pytest

import routes.ribbit as ribbit

GRIDS = {'puzzmo': 'starelingtonised', 'yahoo': 'planetroadsinger'}
EVERY_LINK = [[a, b] for a in range(16) for b in range(a + 1, 16) if ribbit._adjacent(a, b)]
OFFER = {
    'boards': [{'letters': list(grid), 'edges': EVERY_LINK, 'site': site} for site, grid in GRIDS.items()],
    'hints': {'heading': "Today's Ribbit hints - Someday", 'boards': [
        {'site': site, 'name': ribbit.SITE_NAMES[site], 'steps': ['one', 'two', 'three']} for site in GRIDS]},
}


@pytest.fixture
def phone(visit, monkeypatch):
    """open(offer): /ribbit on a phone, with `offer` as every day's boards."""
    def open_page(offer):
        monkeypatch.setattr(ribbit._offers, 'load', lambda day: offer)
        # The browser's date can be a day from Pacific's (CI runs on UTC).
        for n in (-1, 0, 1):
            ribbit._offers.get(ribbit._pacific_today() + timedelta(days=n))
        v = visit(phone=True)
        v.open('/ribbit')
        return v
    yield open_page
    ribbit._offers.forget()


def games(page):
    return page.locator('.rb-shared-game').all_inner_texts()


def pick(page, game):
    page.locator('.rb-shared-pick', has_text=game).click()
    page.locator('#results-container [data-play]').first.wait_for(state='visible')


def in_view(page, selector):
    """Wholly on the screen once any smooth scroll has ended."""
    return page.evaluate("""async sel => {
        let last = -1;
        while (last !== scrollY) { last = scrollY; await new Promise(r => setTimeout(r, 200)); }
        const r = document.querySelector(sel).getBoundingClientRect();
        return r.top >= 0 && r.bottom <= innerHeight;
    }""", selector)


def test_a_picked_board_shows_its_words_and_is_remembered(phone):
    v = phone(OFFER)
    page = v.page
    page.on('dialog', lambda dialog: dialog.accept())
    assert games(page) == ['Puzzmo', 'Yahoo'] and page.evaluate('scrollY') == 0
    assert page.locator('#rb-hints').is_visible() and not page.locator('#rb-soon').is_visible()

    pick(page, 'Yahoo')
    for selector in ('#phase-clear', '#rb-board-wrap', '#results-container .word-result'):
        assert in_view(page, selector), selector + ' is off the screen'
    events = page.evaluate("dataLayer.filter(a => a[0] === 'event').map(a => a[1])")
    assert events == ['ribbit_yahoo_loaded']

    # Not theirs after all: the boards come back as they were.
    page.locator('#phase-clear').click()
    assert games(page) == ['Puzzmo', 'Yahoo'] and in_view(page, '#rb-shared')
    v.settle()
    pick(page, 'Yahoo')
    page.locator('#clear-btn').click()
    v.settle()
    assert in_view(page, '#rb-shared')
    assert games(page) == ['Puzzmo', 'Yahoo']           # the order never changes under a finger
    v.open('/ribbit')
    assert games(page) == ['Yahoo', 'Puzzmo']
    assert page.locator('.rb-hints-board h3').all_text_contents() == ['Yahoo', 'Puzzmo']
    v.assert_clean()


def test_with_no_board_in_the_page_says_so_and_typing_moves_nothing(phone):
    v = phone({'boards': [], 'hints': None})
    page = v.page
    assert page.locator('#rb-soon').is_visible() and not page.locator('#rb-shared').is_visible()
    top = page.locator('#rb-board-wrap').bounding_box()['y']
    page.locator('[data-i="0"] input').click()
    page.keyboard.type('star')
    assert page.locator('#rb-board-wrap').bounding_box()['y'] == top
    v.settle()
    v.assert_clean()
