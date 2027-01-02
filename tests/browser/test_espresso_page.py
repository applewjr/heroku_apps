"""The espresso pages (routes/espresso.py) in a real Chrome: a shot logged the
way it is at the machine, by tapping. The server's own side is
tests/test_espresso.py, whose tables and made-up log these use.
"""

import json
from datetime import timedelta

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


def _fill_in_a_shot(page):
    page.click('#esp-skip')
    page.fill('[name=out_g]', '36.5')
    page.press('[name=out_g]', 'Enter')
    for name, value in (('taste', 7), ('sour', 0), ('bitter', 0)):
        _pick(page, name, value)


def test_a_shot_saved_as_the_connection_drops_is_logged_once(espresso, log):
    # The server has it, but the phone never heard, so it still shows the shot
    # as waiting. Saving it again mustn't log it again.
    v = espresso()
    v.open('/espresso')
    page = v.page
    _fill_in_a_shot(page)

    def lose(sent):
        sent.fetch(max_redirects=0)
        sent.abort()
    page.route('**/espresso/log', lose)
    page.click('#esp-save')
    page.wait_for_timeout(500)
    page.unroute('**/espresso/log')
    assert len(log.shots()) == 2
    v.open('/espresso')
    assert page.input_value('[name=out_g]') == '36.5'
    page.click('#esp-save')
    page.wait_for_selector('.esp-saved')
    assert len(log.shots()) == 2
    # The next one is a new shot.
    v.open('/espresso')
    _fill_in_a_shot(page)
    page.click('#esp-save')
    page.wait_for_selector('.esp-saved')
    assert len(log.shots()) == 3


def test_going_back_after_a_save_starts_the_next_shot(espresso, log):
    # Not an empty score, which looks like the shot wasn't saved.
    v = espresso()
    v.open('/espresso')
    page = v.page
    _fill_in_a_shot(page)
    page.click('#esp-save')
    page.wait_for_selector('.esp-saved')
    page.go_back()
    page.wait_for_function("location.pathname === '/espresso' && document.readyState === 'complete'")
    assert page.is_visible('#esp-start') and not page.is_visible('#esp-save')


def _pull_a_shot(page):
    page.click('#esp-start')
    page.clock.run_for(9000)
    page.click('#esp-tap')
    page.clock.run_for(24000)
    page.click('#esp-tap')
    page.wait_for_selector('#esp-save')
    page.clock.run_for(1000)


def test_a_shot_waiting_for_its_score_is_found_again(espresso, log):
    # Whichever bag the page opens on, and the next morning too. Its profile
    # may have been turned off by then, and it was still pulled on it.
    log.conn.execute("INSERT INTO espresso_bags (id, roaster, name, roast, opened) VALUES (2, 'Roaster', 'Others', 'Dark', '2026-12-02')")
    v = espresso()
    v.page.clock.install()
    v.open('/espresso?bag=1')
    page = v.page
    _pick(page, 'profile_id', 3)
    _pull_a_shot(page)
    log.conn.execute('UPDATE espresso_profiles SET active = 0 WHERE id = 3')
    page.clock.fast_forward(20 * 3600 * 1000)
    v.open('/espresso?bag=2&saved=Bag+opened.')
    page.wait_for_selector('#esp-save')
    page.fill('[name=out_g]', '36.5')
    page.press('[name=out_g]', 'Enter')
    for name, value in (('taste', 7), ('sour', 0), ('bitter', 0)):
        _pick(page, name, value)
    page.click('#esp-save')
    page.wait_for_selector('.esp-saved')
    shot = log.shots()[-1]
    assert (shot['bag_id'], shot['profile_id'], shot['total_s'], shot['out_g']) == (1, 3, 33, 36.5)
    ago = pages.route._now() - shot['pulled_at']
    assert timedelta(hours=19.9) < ago < timedelta(hours=20.1)
    v.assert_clean()


@pytest.mark.parametrize('others', [0, 1])
def test_a_shot_waiting_on_a_bag_finished_since_goes_on_it_and_the_next_doesnt(espresso, log, others):
    v = espresso()
    v.page.clock.install()
    v.open('/espresso?bag=1')
    page = v.page
    _pull_a_shot(page)
    log.conn.execute("UPDATE espresso_bags SET finished = '2026-12-05' WHERE id = 1")
    if others:
        log.conn.execute("INSERT INTO espresso_bags (id, roaster, name, roast, opened) VALUES (2, 'Roaster', 'Others', 'Dark', '2026-12-05')")
    page.clock.fast_forward(50 * 3600 * 1000)
    v.open('/espresso')
    page.wait_for_selector('#esp-save')
    assert page.is_visible('#esp-since')        # when it was pulled
    page.fill('[name=out_g]', '36.5')
    page.press('[name=out_g]', 'Enter')
    for name, value in (('taste', 7), ('sour', 0), ('bitter', 0)):
        _pick(page, name, value)
    page.click('#esp-save')
    page.wait_for_selector('.esp-saved')
    shot = log.shots()[-1]
    assert (shot['bag_id'], shot['out_g']) == (1, 36.5)
    # Nor does the next one if the page it was scored on is opened again.
    for path in (None, '/espresso?bag=1&held=1'):
        if path:
            v.open(path)
        page.wait_for_url(lambda url: 'held' not in url)
        page.wait_for_load_state()
        assert page.evaluate("[...document.querySelectorAll('#esp-form [name=bag_id]')].map(b => b.value)") == ['2'] * others
    v.assert_clean()


def test_a_page_left_open_is_loaded_again_when_its_come_back_to(espresso, log):
    # Or a shot goes on yesterday's bag.
    v = espresso()
    v.page.clock.install()
    v.open('/espresso')
    page = v.page

    def back_after(minutes):
        page.clock.fast_forward(minutes * 60 * 1000)
        page.evaluate("window.same = true; document.dispatchEvent(new Event('visibilitychange'))")
        page.wait_for_timeout(300)
        page.wait_for_load_state()
        return not page.evaluate('window.same || false')
    assert back_after(5)
    # Not from under a hand that's setting it up.
    page.click('.esp-knob:has([name=grind]) [data-step="0.5"]')
    assert not back_after(5) and back_after(40)
    _pull_a_shot(page)
    assert not back_after(600) and page.is_visible('#esp-save')
    v.assert_clean()


@pytest.mark.parametrize('change', [
    'linked = NULL WHERE id > 4', 'linked = 1 WHERE id IN (1, 5, 6)', 'linked = 1 WHERE id IN (1, 4)', "state = 'off' WHERE id = 6",
    'linked = 2 WHERE id IN (2, 3)'])
def test_a_waiting_shot_keeps_its_prep_when_links_change_on_setup(espresso, log, change):
    _six_kinds_of_prep(log)
    v = espresso()
    v.page.clock.install()
    v.open('/espresso')
    page = v.page
    for name, value in (('prep_5', 6), ('prep', 4), ('prep', 1)):
        _pick(page, name, value)
    _pull_a_shot(page)
    log.conn.execute(f'UPDATE espresso_prep SET {change}')
    v.open('/espresso')
    page.fill('[name=out_g]', '36.5')
    page.press('[name=out_g]', 'Enter')
    for name, value in (('taste', 7), ('sour', 0), ('bitter', 0)):
        _pick(page, name, value)
    page.click('#esp-save')
    used = '2,3,4,6'
    if 'id IN (2, 3)' in change:        # it used both, and now can't have: he's asked which
        page.wait_for_selector('[name=prep_2]', state='attached')
        assert page.is_visible('.esp-tiles') and len(log.shots()) == 1
        _pick(page, 'prep_2', 3)
        page.click('#esp-start')
        page.click('#esp-save')
        used = '3,4,6'
    page.wait_for_selector('.esp-saved')
    assert log.shots()[-1]['prep'] == used
    v.assert_clean()


def test_a_dot_tapped_again_after_the_other_chart_shows_its_shot(espresso, log):
    # The last shots and all of them are two charts, with one place for the shot.
    log.conn.executemany("""INSERT INTO espresso_shots (pulled_at, bag_id, profile_id, grind, grind_era, dose_g, out_g, temp_f, taste)
        VALUES (?, 1, 2, ?, 2, 18, 38, 200, 6)""", [(f'2026-12-03 {i // 60:02}:{i % 60:02}:00', i / 2) for i in range(80)])
    v = espresso(phone=False)
    v.open('/espresso/history')
    page = v.page
    last, every = [b.get_attribute('data-span') for b in page.locator('.esp-spans button').all()]

    def tap(span, shot):
        page.click(f'.esp-spans [data-span="{span}"]')
        page.locator(f'.esp-chart[data-span="{span}"] [data-shot="{shot}"]').dispatch_event('pointerdown', page.evaluate(
            """([span, shot]) => { const r = document.querySelector(`.esp-chart[data-span="${span}"] [data-shot="${shot}"]`).getBoundingClientRect();
            return { bubbles: true, clientX: r.x + r.width / 2, clientY: r.y + r.height / 2 }; }""", [span, str(shot)]))
        return page.evaluate("id => document.querySelector('#esp-picked tr').dataset.line === document.getElementById('shot-' + id).dataset.line", str(shot))
    assert tap(last, 50) and tap(every, 10) and tap(last, 50) and tap(every, 10)
    v.assert_clean()


def test_a_grind_changed_by_hand_doesnt_outlive_its_suggestion(espresso, log):
    # After a re-zero, say, when the old numbers mean something else.
    v = espresso()
    v.open('/espresso')
    page = v.page
    page.click('.esp-knob:has([name=grind]) [data-step="0.5"]')
    changed = page.input_value('[name=grind]')
    v.open('/espresso')
    assert page.input_value('[name=grind]') == changed
    log.conn.execute("INSERT INTO espresso_upkeep (kind_id, done_at, moved) VALUES (1, '2026-12-03 08:00:00', 5)")
    v.open('/espresso')
    said = page.evaluate("JSON.parse(document.getElementById('esp-suggestions').value).next.grind")
    assert float(page.input_value('[name=grind]')) == said != float(changed)


def test_the_timer_says_how_long_the_shot_should_take_as_its_set(espresso, log):
    v = espresso()
    v.open('/espresso')
    page = v.page
    shown = json.loads(page.input_value('#esp-suggestions'))['next']

    def said():
        page.click('#esp-start')
        page.wait_for_selector('#esp-takes')
        return int(page.inner_text('#esp-takes b').removesuffix(' s'))

    assert not page.is_visible('#esp-takes')        # only beside the timer
    assert said() == shown['seconds']
    page.go_back()
    # Two steps finer, by hand: longer than what was suggested would take.
    page.fill('[name=grind]', str(shown['grind'] - 2))
    page.wait_for_timeout(800)                      # taps right after the timer's are ignored
    assert said() > shown['seconds'] * 1.2
    v.assert_clean(fits=True)


def test_a_new_pull_keeps_nothing_from_a_score_backed_out_of(espresso, log):
    # Most of all not its When, which the score of a timed shot doesn't show.
    v = espresso()
    v.page.clock.install()
    v.open('/espresso')
    page = v.page
    page.click('#esp-skip')
    page.fill('[name=pulled_at]', '2026-12-03T07:00')
    page.fill('[name=notes]', 'the wrong one')
    page.locator('[name=bad]').click(force=True)
    _pick(page, 'sour', 2)
    page.click('#esp-back')
    _pull_a_shot(page)
    page.fill('[name=out_g]', '36.5')
    page.press('[name=out_g]', 'Enter')
    for name, value in (('taste', 7), ('sour', 0), ('bitter', 0)):
        _pick(page, name, value)
    page.click('#esp-save')
    page.wait_for_selector('.esp-saved')
    shot = log.shots()[-1]
    assert (shot['total_s'], shot['sour'], shot['bad'], shot['notes']) == (33, 0, 0, '')
    assert str(shot['pulled_at'])[:10] != '2026-12-03'


def test_adding_prep_says_it_cant_be_deleted_and_asks_first(espresso, log):
    v = espresso()
    v.open('/espresso/setup#prep')
    page, asked = v.page, []

    def add(answer):
        page.once('dialog', lambda d: (asked.append(d.message), d.accept() if answer else d.dismiss()))
        page.fill('#esp-prep-name', 'Stir')
        page.press('#esp-prep-name', 'Enter')

    add(False)
    assert log.rows('SELECT name FROM espresso_prep') == []
    add(True)
    page.wait_for_url('**saved=**')
    assert log.rows('SELECT name FROM espresso_prep') == [{'name': 'Stir'}]
    assert len(asked) == 2 and 'Add Stir?' in asked[0] and 'not delete' in asked[0]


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


##### the pours off the scale #####

def _pour_lands(log, ended, grams=36.2, seconds=24, shot=None):
    """A pour that starts slow and speeds up, as the scale sends it."""
    times = [i / 9 for i in range(-45, (seconds + 5) * 9)]
    poured = [min(max(t, 0), seconds) / seconds for t in times]
    readings = [[round(t, 2), round(grams * (0.4 * p + 0.6 * p * p) + 0.1 * (i % 2), 1)] for i, (t, p) in enumerate(zip(times, poured))]
    log.conn.execute('INSERT INTO espresso_pours (shot_id, dripped_at, ended_at, out_g, readings) VALUES (?, ?, ?, ?, ?)',
                     (shot, str(ended - timedelta(seconds=seconds)), str(ended), grams, json.dumps(readings)))


def _score_opens(espresso, pull=None):
    """(the Visit, its page on Score with a shot just timed, what it asks the
    scale). Nothing yet: the first ask is 9 seconds after Machine off."""
    v = espresso()
    page, asked = v.page, []
    page.set_viewport_size({'width': 402, 'height': 874})       # James's iPhone
    page.on('request', lambda r: asked.append(r.url) if 'from_scale' in r.url else None)
    page.clock.install()
    v.open('/espresso')
    (pull or _pull_a_shot)(page)
    page.clock.run_for(1000)                    # taps right after the timer's are ignored
    assert asked == []
    return v, page, asked


def _later(page, seconds, asks=False):
    """That many seconds on, with its answer if the page should ask by then."""
    if asks:
        with page.expect_response('**/from_scale*'):
            page.clock.run_for(seconds * 1000)
    else:
        page.clock.run_for(seconds * 1000)
    page.wait_for_timeout(200)


def _missed_drip(page):
    page.click('#esp-start')
    page.clock.run_for(33000)
    page.click('#esp-missed')
    page.wait_for_selector('#esp-save')


def _says(page):
    return page.input_value('[name=out_g]'), page.inner_text('#esp-ratio'), page.inner_text('#esp-fell')


def test_the_scales_grams_are_there_9_seconds_after_machine_off(espresso, log):
    v, page, asked = _score_opens(espresso)     # 2 seconds after it
    _later(page, 5)
    _pour_lands(log, pages.route._now() - timedelta(seconds=6))         # the page's clock runs ahead of the server's
    assert asked == [] and _says(page)[0] == ''
    _later(page, 3, asks=True)
    assert _says(page) == ('36.2', '1 to 2.0, from the scale', 'First drip at 9 s')      # the tap stays
    assert page.get_attribute('[data-whole="36"]', 'aria-pressed') == page.get_attribute('[data-tenth="2"]', 'aria-pressed') == 'true'
    _later(page, 60)
    assert len(asked) == 1
    # They're still the scale's after a reload, and his own once changed.
    page.reload()
    assert _says(page)[:2] == ('36.2', '1 to 2.0, from the scale')
    page.click('[data-tenth="4"]')
    assert _says(page)[:2] == ('36.4', '1 to 2.0')
    for name, value in (('taste', 7), ('sour', 0), ('bitter', 0)):
        _pick(page, name, value)
    page.click('#esp-save')
    page.wait_for_selector('.esp-saved')
    shot = log.shots()[-1]
    assert (shot['out_g'], shot['total_s'], shot['flow_s']) == (36.4, 33, 24)
    v.assert_clean(fits=True)


def test_a_pour_that_comes_ten_seconds_late_is_still_filled_in(espresso, log):
    v, page, asked = _score_opens(espresso, _missed_drip)
    before = _says(page)
    assert before == ('', 'as the scale says', 'First drip not caught')
    tall = page.evaluate('document.documentElement.scrollHeight')
    _later(page, 9, asks=True)
    assert _says(page) == before
    _pour_lands(log, pages.route._now() - timedelta(seconds=14))
    _later(page, 6, asks=True)
    grams, ratio, fell = _says(page)
    assert (grams, ratio) == ('36.2', '1 to 2.0, from the scale')
    assert fell in [f'First drip at {s} s, from the scale' for s in (7, 8, 9)]
    assert page.evaluate('document.documentElement.scrollHeight') == tall       # nothing moved under his thumb
    _later(page, 60)
    assert len(asked) == 2
    v.assert_clean(fits=True)


@pytest.mark.parametrize('pull', [_pull_a_shot, _missed_drip])
@pytest.mark.parametrize('enter, there', [
    (lambda page: page.fill('[name=out_g]', '37.5'), '37.5'),
    (lambda page: page.click('[data-whole="37"]'), '37'),           # half of it
    (lambda page: page.click('[data-tenth="5"]'), ''),              # the other half
    (lambda page: page.focus('[name=out_g]'), '')])                 # about to type
def test_what_he_enters_is_never_replaced(espresso, log, pull, enter, there):
    v, page, asked = _score_opens(espresso, pull)
    enter(page)
    _pour_lands(log, pages.route._now() - timedelta(seconds=8))
    _later(page, 9, asks=pull is _missed_drip or not there)
    _later(page, 6)
    grams, ratio, fell = _says(page)
    assert grams == there and ('scale says' in ratio or ratio == '1 to 2.1')
    assert ('from the scale' in fell) == (pull is _missed_drip)
    v.assert_clean(fits=True)


def test_the_scales_grams_rubbed_out_dont_come_back(espresso, log):
    _pour_lands(log, pages.route._now() + timedelta(seconds=1))
    v, page, asked = _score_opens(espresso, _missed_drip)
    _later(page, 9, asks=True)
    assert _says(page)[0] == '36.2'
    page.fill('[name=out_g]', '')
    page.evaluate("location.hash = 'set'")
    page.evaluate("location.hash = 'score'")
    _later(page, 60)
    assert _says(page)[0] == '' and len(asked) == 1


def test_score_left_early_doesnt_ask_until_its_back(espresso, log):
    v, page, asked = _score_opens(espresso)
    page.evaluate("location.hash = 'set'")
    _later(page, 60)
    assert asked == []
    with page.expect_response('**/from_scale*'):
        page.evaluate("location.hash = 'score'")        # long after Machine off, so at once
    _later(page, 14)
    assert len(asked) == 1
    _later(page, 2, asks=True)
    _later(page, 60)
    assert len(asked) == 2


def test_with_no_scale_score_looks_as_it_always_did(espresso, log):
    v, page, asked = _score_opens(espresso)
    before = page.inner_text('[data-part=score]')
    _later(page, 8, asks=True)
    _later(page, 6, asks=True)
    _later(page, 120)
    assert len(asked) == 2 and page.inner_text('[data-part=score]') == before
    # Nor is it a worry if the site can't be reached.
    page.route('**/espresso/from_scale*', lambda sent: sent.fulfill(status=500, body='no'))
    page.evaluate("location.hash = 'set'")
    with page.expect_response('**/from_scale*'):
        page.evaluate("location.hash = 'score'")
    page.wait_for_timeout(200)
    assert page.inner_text('[data-part=score]') == before


@pytest.mark.parametrize('phone', [True, False])
def test_a_shot_opens_to_its_pour(espresso, log, phone):
    log.conn.execute("""INSERT INTO espresso_shots (id, pulled_at, bag_id, profile_id, grind, grind_era, dose_g, out_g, temp_f, total_s, flow_s, taste)
                        VALUES (2, '2026-12-31 08:30:22', 1, 3, 13, 2, 18, 36.2, 200, 33, 24, 7)""")
    _pour_lands(log, pages.route.datetime(2026, 12, 31, 8, 30, 23), shot=2)
    v = espresso(phone)
    v.open('/espresso/history#shots')
    page = v.page
    assert page.locator('#esp-every .esp-opens').count() == 1 and page.locator('.esp-pour').count() == 0
    page.click('#shot-2 .esp-opens')
    page.wait_for_selector('.esp-pour .esp-plot')
    assert page.inner_text('.esp-pour .esp-tip').startswith('The scale said 36.2 g. Fastest at 34 s: 2.')
    # Pointing at it says what it was then, and the pressure.
    box = page.locator('.esp-pour .esp-plot').bounding_box()
    page.mouse.move(box['x'] + box['width'] * 20 / 34, box['y'] + 50)
    assert page.inner_text('.esp-pour .esp-tip').startswith('At 20.') and page.inner_text('.esp-pour .esp-tip').endswith(', 6 bar.')
    v.assert_clean(fits=True)
    # It goes wherever its shot goes, and shut it's gone.
    page.fill('#esp-find', 'nothing like it')
    assert not page.is_visible('.esp-pour') and not page.is_visible('.esp-month')
    page.fill('#esp-find', '')
    assert page.is_visible('.esp-pour')
    page.click('#shot-2 .esp-opens')
    assert page.locator('.esp-pour').count() == 0
    # The Taste chart's copy of the row is only a picture.
    page.click('.esp-parts a[href="#taste"]')
    assert page.locator('#esp-picked .esp-shape').count() == 1 and page.locator('#esp-picked .esp-opens').count() == 0


def test_a_shot_shut_and_opened_while_its_pour_loads_asks_once(espresso, log):
    # Two at once, and the first one failing late would wipe the chart.
    _pour_lands(log, pages.route.datetime(2026, 12, 2, 8, 0, 1), shot=1)
    v = espresso()
    page, sent = v.page, []
    page.route('**/shot_pour*', lambda request: sent.append(request))
    v.open('/espresso/history#shots')
    for _ in range(3):      # open, shut, open
        page.click('#shot-1 .esp-opens')
    page.wait_for_timeout(200)
    assert len(sent) == 1
    sent[0].abort()
    page.wait_for_selector("text=Couldn't get this pour")
    # And it can be tried again.
    page.unroute('**/shot_pour*')
    for _ in range(2):
        page.click('#shot-1 .esp-opens')
    page.wait_for_selector('.esp-pour .esp-plot')
    assert not page.is_visible("text=Couldn't get this pour")


def test_a_pour_without_a_shot_is_sorted_out_on_history(espresso, log):
    day = pages.route.datetime(2026, 12, 31, 9)
    log.conn.execute("UPDATE espresso_shots SET pulled_at = '2026-12-31 08:00:00'")
    _pour_lands(log, day, 31)
    _pour_lands(log, day + timedelta(hours=1), 90)
    v = espresso()
    page = v.page
    page.on('dialog', lambda d: d.accept())
    v.open('/espresso/history#shots')
    assert not page.is_visible('.esp-lost')
    page.click('text=2 pours without a shot')
    v.assert_clean(fits=True)
    page.click('.esp-lost li:last-child >> text=Not a shot')
    page.click('text=1 pour without a shot')
    page.click('text=This shot')
    page.wait_for_selector('#shot-1 .esp-opens')
    assert page.locator('.esp-lost').count() == 0
    assert log.rows('SELECT shot_id, out_g FROM espresso_pours') == [{'shot_id': 1, 'out_g': 31}]
    v.assert_clean(fits=True)
