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


def test_every_prep_button_shows_before_the_shot_is_started(espresso, log):
    # James wants them as a reminder every time (2026-12-27), so on his phone
    # none may be under the main button.
    log.conn.executemany('INSERT INTO espresso_prep (name, state) VALUES (?, ?)', [
        ('Stir', 'usual'), ('Screen on the puck', 'usual'), ('A tamper that levels itself', 'usual'),
        ('Shake', 'sometimes'), ('One portafilter', 'usual'), ('Another portafilter', 'sometimes')])
    v = espresso()
    v.page.set_viewport_size({'width': 402, 'height': 714})     # an iPhone 16 Pro in Safari
    v.open('/espresso')
    page = v.page
    ends = [box.bounding_box() for box in page.locator('.esp-tiles .esp-choice').all()]
    assert len(ends) == 6
    assert max(b['y'] + b['height'] for b in ends) <= page.locator('.esp-dock:visible').bounding_box()['y']


def test_a_shot_is_timed_scored_and_saved_by_tapping(espresso, log):
    v = espresso()
    v.page.clock.install()
    v.open('/espresso')
    page = v.page
    page.click('[data-pick=safe]')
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
    assert {k: shot[k] for k in ('total_s', 'flow_s', 'out_g', 'taste', 'sour', 'bitter', 'pick')} == {
        'total_s': 33, 'flow_s': 24, 'out_g': 37.4, 'taste': 7, 'sour': 1, 'bitter': 0, 'pick': 'safe'}
    # And the form is ready for the next one.
    assert page.inner_text('#esp-start') == 'Start timer' and page.input_value('[name=total_s]') == ''
    v.assert_clean(fits=True)
