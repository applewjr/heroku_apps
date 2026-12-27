"""The espresso pages (routes/espresso.py) in a real Chrome: a shot logged the
way it is at the machine, by tapping. The server's own side is
tests/test_espresso.py, whose tables and made-up log these use.
"""

import pytest

import test_espresso as pages
from support import _admin_headers


@pytest.fixture
def log(monkeypatch):
    tables = pages.db.__wrapped__(monkeypatch)
    return pages.log.__wrapped__(tables)


@pytest.fixture
def espresso(visit, log, monkeypatch):
    """espresso(phone=True) -> a Visit, logged in."""
    headers = {'Authorization': _admin_headers(monkeypatch)['Authorization']}

    def go(phone=True):
        v = visit(phone=phone)
        v.context.set_extra_http_headers(headers)
        return v
    return go


def _pick(page, name, value):
    page.locator(f'[name={name}][value="{value}"]').click(force=True)


@pytest.mark.parametrize('phone', [True, False])
@pytest.mark.parametrize('path', pages.GETS + ['/espresso?edit=1', '/espresso/setup?edit=1'])
def test_an_espresso_page_loads_clean(espresso, path, phone):
    v = espresso(phone)
    v.open(path)
    v.assert_clean(fits=True)
    # Two boxes with one id, and the second's label goes to the first.
    ids = v.page.evaluate("[...document.querySelectorAll('.esp [id]')].map(e => e.getAttribute('id'))")
    assert sorted(ids) == sorted(set(ids))


def test_a_shot_changed_by_hand_is_drawn_as_the_log_will_have_it(espresso, log):
    # Its flow was read off the scale, which ran on after the machine.
    v = espresso()
    v.open('/espresso?edit=1')
    page = v.page
    assert page.inner_text('#esp-fell') == 'First drip at 13 s'
    page.click('#esp-fix')
    page.fill('#esp-total_s', '35')
    assert page.text_content('#esp-fell') == 'First drip at 15 s'
    page.fill('#esp-when', '2026-12-11T08:00:00')
    assert page.text_content('#esp-fell') == 'First drip at 12 s'


def test_a_profile_over_nine_bar_is_drawn_whole(espresso, log):
    log.conn.execute('UPDATE espresso_profiles SET p1 = 12 WHERE id = 2')
    v = espresso(phone=False)
    v.open('/espresso/setup#profiles')
    page = v.page
    page.click('#esp-programmed > summary')
    page.fill('[name=t1]', '30')
    page.fill('[name=p1]', '15')
    tops = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll('.esp-curve')].map(svg =>
        [svg.id || svg.dataset.p, Math.min(...[...svg.querySelector('polyline').points].map(p => p.y))]))""")
    # None past the top, and the saved ones by one scale: 9 bar under 12.
    assert min(tops.values()) >= 0 and tops['2'] < tops['1'] < tops['3']
    v.assert_clean(fits=True)


def _six_kinds_of_prep(log):
    log.conn.executemany('INSERT INTO espresso_prep (name, state, linked) VALUES (?, ?, ?)', [
        ('Stir', 'usual', None), ('Screen on the puck', 'usual', None), ('A tamper that levels itself', 'usual', None),
        ('Shake', 'sometimes', None), ('One portafilter', 'usual', 5), ('Another portafilter', 'sometimes', 5)])


def test_every_prep_button_shows_before_the_shot_is_started(espresso, log):
    # James wants them as a reminder every time (2026-12-27), so on his phone
    # none may be under the main button.
    _six_kinds_of_prep(log)
    v = espresso()
    v.page.set_viewport_size({'width': 402, 'height': 714})     # an iPhone 16 Pro in Safari
    v.open('/espresso')
    page = v.page
    ends = [box.bounding_box() for box in page.locator('.esp-tiles label').all()]
    assert len(ends) == 6
    assert max(b['y'] + b['height'] for b in ends) <= page.locator('.esp-dock:visible').bounding_box()['y']


def test_prep_starts_at_the_usual_until_a_shot_is_started(espresso, log):
    # Ticks tapped with no shot pulled used to come back for three hours,
    # whatever Setup said (James, 2026-12-27).
    _six_kinds_of_prep(log)
    v = espresso()
    page = v.page

    def ticked():
        return [i.get_attribute('value') for i in page.locator('.esp-tiles :checked').all()]

    def tap():
        _pick(page, 'prep_5', 6)
        _pick(page, 'prep', 4)
        _pick(page, 'prep', 1)
        assert ticked() == ['6', '2', '3', '4']

    v.open('/espresso')
    usual = ticked()
    assert usual == ['5', '1', '2', '3']
    tap()
    v.open('/espresso')
    assert ticked() == usual
    tap()
    page.reload()
    assert ticked() == usual
    tap()
    v.open('/espresso/setup')
    page.go_back()
    page.wait_for_load_state()
    assert ticked() == usual
    # Settings changed by hand are still there, and so is what was ticked for a shot under way.
    page.fill('[name=dose_g]', '18.3')
    tap()
    page.click('#esp-start')
    page.wait_for_selector('#esp-tap')
    v.open('/espresso')
    assert ticked() == ['6', '2', '3', '4'] and page.input_value('[name=dose_g]') == '18.3'


def test_prep_is_put_in_order_on_setup(espresso, log):
    _six_kinds_of_prep(log)
    v = espresso()
    v.open('/espresso/setup#prep')
    page = v.page

    def listed():
        return [int(i.get_attribute('value')) for i in page.locator('#esp-order [name=ids]').all()]

    def move(name, way):
        page.locator(f'[aria-label="Move {name} {way}"]').click()

    page.locator('#esp-order-ask').click()
    assert listed() == [5, 6, 1, 2, 3, 4]           # the linked ones first, as on the shot form
    move('Shake', 'up')
    page.locator('#esp-order-ask').click()          # Cancel puts it back
    page.locator('#esp-order-ask').click()
    assert listed() == [5, 6, 1, 2, 3, 4]
    move('Shake', 'up')
    move('Shake', 'up')
    move('One portafilter', 'down')
    assert listed() == [6, 5, 1, 4, 2, 3]
    # At the end of its list it goes no further, and the keyboard stays on it.
    assert page.locator('[aria-label="Move One portafilter down"]').is_disabled()
    assert page.evaluate('document.activeElement.getAttribute("aria-label")') == 'Move One portafilter up'
    v.assert_clean(fits=True)
    page.locator('#esp-order [type=submit]').click()
    page.wait_for_url('**saved=**')
    v.open('/espresso')
    assert [i.get_attribute('value') for i in page.locator('.esp-tiles input:not([type=hidden])').all()] == list('651423')
    v.assert_clean()


def test_a_shot_is_timed_scored_and_saved_by_tapping(espresso, log):
    _six_kinds_of_prep(log)
    v = espresso()
    v.page.clock.install()
    v.open('/espresso')
    page = v.page
    page.click('[data-pick=safe]')
    _pick(page, 'prep_5', 6)                    # the other portafilter, in place of the usual one
    _pick(page, 'prep', 4)
    page.click('#esp-start')
    page.clock.run_for(9000)
    page.click('#esp-tap')                      # the first drip
    page.clock.run_for(24000)
    page.click('#esp-tap')                      # the machine off
    page.wait_for_selector('#esp-save')
    page.clock.run_for(1000)                    # taps right after the timer's are ignored
    # The page closed by mistake, or the phone put down: the shot is still there.
    page.reload()
    page.click('[data-whole="37"]')
    page.click('[data-tenth="4"]')
    _pick(page, 'taste', 7)
    _pick(page, 'sour', 1)
    # An answer missed is asked for once, not saved without a word.
    page.click('#esp-save')
    assert len(log.shots()) == 1 and 'bitter' in page.inner_text('#esp-need')
    _pick(page, 'bitter', 0)
    page.click('#esp-save')
    page.wait_for_selector('.esp-saved')
    shot = log.shots()[-1]
    assert {k: shot[k] for k in ('total_s', 'flow_s', 'out_g', 'taste', 'sour', 'bitter', 'pick', 'prep')} == {
        'total_s': 33, 'flow_s': 24, 'out_g': 37.4, 'taste': 7, 'sour': 1, 'bitter': 0, 'pick': 'safe', 'prep': '1,2,3,4,6'}
    # And the form is ready for the next one.
    assert page.inner_text('#esp-start') == 'Start timer' and page.input_value('[name=total_s]') == ''
    v.assert_clean(fits=True)
