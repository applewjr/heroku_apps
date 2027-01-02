"""Every page loads in Chrome with no JavaScript error, no failed request and,
on a phone, nothing wider than the screen.

The phone loads use live mode, the way the staging deploy loads pages
(monitoring/browser_check.py): staging shares prod's database, so a page there
may send only what reads, and one that starts sending a write on load fails
here first. On the desktop everything goes through, so a write that fails on
load is seen there.

The list is support.GET_OK, which the route inventory test keeps complete,
so a new page is checked here as soon as it has a smoke decision there.
"""

from datetime import timedelta

import pytest

import routes.waffle as waffle
from support import GET_OK
from test_waffle import BOARD, COLORS

PAGES = [path for path in GET_OK if not path.endswith(('.txt', '.xml'))]


def test_the_checks_catch_a_broken_page(visit):
    # So a green run means the pages are clean, not that the checks are deaf.
    v = visit(phone=True)
    v.open('/about')
    v.page.evaluate("""() => {
        setTimeout(() => { throw new Error('planted'); });
        console.error('planted console error');
        fetch('/no-such-page');
        const wide = document.createElement('div');
        wide.style.width = '900px';
        wide.style.height = '1px';
        document.body.appendChild(wide);
    }""")
    v.settle()
    with pytest.raises(AssertionError) as caught:
        v.assert_clean(fits=True)
    report = str(caught.value)
    for expected in ('JS error: planted', 'console error: planted console error',
                     '404 from GET /no-such-page', 'wider than the screen'):
        assert expected in report


def test_a_keydown_with_no_key_breaks_nothing_on_blossom(visit):
    # Autofill and some Android keyboards send keydown events with no key;
    # Blossom's letter boxes once read its length and threw (seen live from
    # a Samsung phone).
    v = visit(phone=True)
    v.open('/blossom')
    v.page.evaluate("""() => document.querySelectorAll('input[onkeydown]').forEach(el =>
        el.dispatchEvent(new Event('keydown', {bubbles: true})))""")
    v.settle()
    v.assert_clean()


NO_REPLACE_CHILDREN = 'delete Element.prototype.replaceChildren;'


def test_an_older_phone_still_gets_todays_board(visit, monkeypatch):
    # Browsers from before late 2020 have no replaceChildren, so the script
    # drawing today's board stopped (seen live from Samsung Internet 11).
    monkeypatch.setattr(waffle._boards, 'load', lambda today: {
        today + timedelta(days=n): waffle._offer(waffle.wf.board_key(BOARD, COLORS), today + timedelta(days=n), False)
        for n in (-1, 0, 1)})
    waffle._boards.forget()
    waffle._boards.get(waffle._game_today())
    try:
        v = visit(phone=True)
        v.context.add_init_script(NO_REPLACE_CHILDREN)
        v.open('/waffle')
        v.page.locator('.waf-shared-pick').first.click()
        v.page.locator('#waf-shared').wait_for(state='hidden')
        v.settle()
        v.assert_clean(fits=True)
    finally:
        waffle._boards.forget()


def test_an_older_browser_gets_the_same_replace_children(visit):
    does = """() => {
        const box = document.createElement('div');
        box.innerHTML = 'old<b>1</b><i>2</i>';
        const [one, two] = box.children, seen = [];
        box.replaceChildren(two, 'and <', one);     // its own children, in a new order, and plain text
        seen.push(box.innerHTML, box.firstChild === two);
        box.replaceChildren();
        return seen.concat(box.childNodes.length);
    }"""
    says = []
    for script in (None, NO_REPLACE_CHILDREN):
        v = visit()
        if script:
            v.context.add_init_script(script)
        v.open('/about')
        says.append(v.page.evaluate(does))
        native = v.page.evaluate("Element.prototype.replaceChildren.toString().includes('[native code]')")
        assert native == (script is None)
    assert says[0] == says[1] == ['<i>2</i>and &lt;<b>1</b>', True, 0]


@pytest.mark.parametrize('path', PAGES)
def test_page_loads_clean_on_a_phone_and_sends_only_reads(visit, path):
    v = visit(phone=True, live=True)
    v.open(path)
    v.assert_clean(fits=True)


@pytest.mark.parametrize('path', PAGES)
def test_page_loads_clean_on_a_desktop(visit, path):
    v = visit(phone=False)
    v.open(path)
    v.assert_clean(fits=True)
