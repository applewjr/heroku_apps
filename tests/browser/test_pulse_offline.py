"""Pulse without signal (static/pulse/sw.js), in a real Chrome: the page it
keeps on the device. Made-up lines only, the repo is public.
"""

import time

import pytest

from pulse_fakes import day
from pulse_page import STORE, seed, texts

SOME = [('water the plants', day(0, 'd')), ('call the office', day(0, 'd'))]

# The page is kept, and the worker that serves it is in charge.
KEPT = "navigator.serviceWorker.controller && caches.match('/pulse', {ignoreVary: true}).then(Boolean)"
SHOWN = "document.documentElement.dataset.version"
NOTHING_KEPT = "caches.match('/pulse', {ignoreVary: true}).then(page => !page)"


@pytest.fixture
def server(flask_app):
    """A server of its own, to switch off."""
    from conftest import LiveServer
    server = LiveServer(flask_app)
    server.accepting = True
    yield server
    server.wait_idle()
    server.down()


@pytest.fixture
def app(pulse, server):
    """app(**how) -> a window that may keep the page, as James's devices do."""
    def go(**how):
        return pulse(url=server.url, offline=True, **how)
    return go


def test_it_opens_without_signal_and_sends_what_was_typed(app, server):
    seed(*SOME)
    w = app()
    w.until(KEPT)
    w.page.close()                          # the app is closed
    server.down()
    w.page = w.open()                       # and opened again, in a dead spot
    w.page.wait_for_selector('#root .panel')
    assert w.line('water the plants').count() == 1
    w.until("Pulse.status()[0] === 'off'")
    w.add_box()
    w.page.fill('#add', 'typed with no signal')
    w.key('Enter')
    server.up()
    w.js('Pulse.sync()')
    w.saved(seconds=15)
    assert 'typed with no signal' in texts()


def test_the_kept_page_serves_when_the_site_is_down_or_slow(app, server, monkeypatch):
    seed(*SOME)
    w = app()
    w.until(KEPT)
    server.accepting = False                # every answer is a 503
    w.page.reload()
    w.page.wait_for_selector('#root .panel')
    assert w.line('water the plants').count() == 1
    server.accepting = True
    import routes.pulse as rt
    real = rt.render_template

    def slow(*args, **more):
        time.sleep(8)
        return real(*args, **more)

    monkeypatch.setattr(rt, 'render_template', slow)
    began = time.monotonic()
    w.page.reload()                         # nobody waits for the server
    w.page.wait_for_selector('#root .panel')
    assert time.monotonic() - began < 2 and w.line('water the plants').count() == 1
    server.wait_idle()


def test_a_new_version_replaces_the_kept_one_whole(app, monkeypatch):
    seed(*SOME)
    w = app()
    w.until(KEPT)
    import routes.pulse as rt
    old = rt.VERSION
    monkeypatch.setattr(rt, 'VERSION', 'newer')
    w.page.reload()                         # the kept one first, and then it loads itself again
    w.page.wait_for_selector('#root .panel')
    assert w.js(SHOWN) == old
    w.until(SHOWN + " === 'newer'")
    w.until("caches.keys().then(names => names.join() === 'pulse-newer')", seconds=20)
    w.until("caches.open('pulse-newer').then(c => c.keys()).then(all => all.filter(r => r.url.endsWith('v=newer')).length === 7"
            " && all.some(r => r.url.endsWith('/pulse')))")


def test_one_old_file_and_the_new_version_is_not_kept(app, flask_app, monkeypatch):
    """During a deploy the old version can still answer for one of the files."""
    seed(*SOME)
    w = app()
    w.until(KEPT)
    import routes.pulse as rt
    old, real, asked = rt.VERSION, rt.say_which_version, []

    def mixed(response):
        response = real(response)
        if rt.request.path == '/static/pulse/list.js' and rt.request.args.get('v') == 'newer':
            asked.append(1)
            response.headers['X-Pulse-Version'] = old
        return response

    after = flask_app.after_request_funcs[None]
    monkeypatch.setitem(flask_app.after_request_funcs, None, [mixed if f is real else f for f in after])
    monkeypatch.setattr(rt, 'VERSION', 'newer')
    w.js('navigator.serviceWorker.getRegistration().then(r => r.update()).catch(() => {})')
    w.until("navigator.serviceWorker.getRegistration().then(r => !r.installing && !r.waiting)")
    assert asked and w.js("caches.match('/pulse', {cacheName: 'pulse-newer', ignoreVary: true}).then(page => !page)")
    w.page.reload()                         # the whole one from before still opens
    w.page.wait_for_selector('#root .panel')
    assert w.js(SHOWN) == old and w.line('water the plants').count() == 1
    # Once the deploy is over the new one is kept.
    monkeypatch.setitem(flask_app.after_request_funcs, None, after)
    w.until(SHOWN + " === 'newer'", seconds=15)
    w.js('navigator.serviceWorker.getRegistration().then(r => r.update()).catch(() => {})')
    w.until("caches.match('/pulse', {cacheName: 'pulse-newer', ignoreVary: true}).then(Boolean)", seconds=20)


def test_a_new_version_that_can_not_be_had_leaves_the_kept_page(app, server, monkeypatch):
    seed(*SOME)
    w = app()
    w.until(KEPT)
    w.js("caches.keys().then(names => Promise.all(names.map(n => caches.open(n).then(c => c.put('/pulse/newest', new Response(''))))))")
    server.accepting = False                # it asked for the newest page, and just then the site is down
    w.page.reload()
    w.page.wait_for_selector('#root .panel')
    assert w.line('water the plants').count() == 1 and w.js(KEPT)
    server.accepting = True


def test_only_pulse_s_own_page_is_kept_and_only_for_it(app, server):
    seed(*SOME)
    w = app()
    w.until(KEPT)
    assert w.js('navigator.serviceWorker.getRegistrations().then(all => all.map(r => new URL(r.scope).pathname))') == ['/pulse']
    other = w.context.new_page()            # the rest of the site is as it was
    other.goto(server.url + '/about')
    assert other.evaluate('navigator.serviceWorker.controller') is None
    other.close()
    w.page.click('#setb')
    w.page.click('text=Sign out here')
    w.page.wait_for_selector('#signin')
    w.page.reload()                         # the form, through the worker
    w.page.wait_for_selector('#signin')
    assert w.js(NOTHING_KEPT)


def test_a_page_that_arrives_after_signing_out_is_not_kept(app, server, monkeypatch):
    seed(*SOME)
    w = app()
    w.until(KEPT)
    import routes.pulse as rt
    real, answered = rt.render_template, []

    def slow(template, **more):
        if template == 'pulse.html':
            time.sleep(8)
            answered.append(1)
        return real(template, **more)

    monkeypatch.setattr(rt, 'render_template', slow)
    w.page.reload()                         # the kept page, while the server is still at it
    w.page.wait_for_selector('#root .panel')
    w.page.click('#setb')
    w.page.click('text=Sign out here')
    w.page.wait_for_selector('#signin')
    assert not answered                     # that page is still to come
    server.wait_idle()
    w.page.wait_for_timeout(500)
    assert answered and w.js(NOTHING_KEPT)
    monkeypatch.setattr(rt, 'render_template', real)
    w.sign_in()                             # and the next sign-in keeps it again
    w.until(KEPT)


def test_sign_out_everywhere_takes_the_kept_page_too(app, pulse):
    seed(*SOME)
    w = app()
    w.until(KEPT)
    there = pulse()
    there.page.click('#setb')
    there.page.click('text=Sign out everywhere')
    there.page.click('text=Yes, sign out every device')
    there.page.wait_for_selector('#signin')
    w.page.reload()                         # the kept page, until the server's first answer
    w.page.wait_for_selector('#over')
    w.until(NOTHING_KEPT)
    assert w.page.locator('.ln').count() == 0 and w.js("localStorage.getItem('pulse:base')") is None
    w.page.reload()
    w.page.wait_for_selector('#signin')
    assert STORE.head().out == 1


def test_a_device_that_is_not_his_keeps_no_page(app):
    seed(*SOME)
    w = app(mine=False)
    w.page.wait_for_timeout(500)
    assert w.js('navigator.serviceWorker.getRegistrations().then(all => all.length)') == 0
    assert w.js('caches.keys().then(names => names.length)') == 0


def test_switched_off_every_device_drops_the_kept_page(app, monkeypatch):
    seed(*SOME)
    w = app()
    w.until(KEPT)
    import routes.pulse as rt
    monkeypatch.setattr(rt, 'OFFLINE', False)
    w.page.reload()
    w.page.wait_for_selector('#root .panel')
    w.until('Promise.all([caches.keys(), navigator.serviceWorker.getRegistrations()]).then(([names, all]) => !names.length && !all.length)',
            seconds=20)
    w.page.reload()
    w.page.wait_for_selector('#root .panel')
    w.page.wait_for_timeout(500)
    assert w.js('navigator.serviceWorker.getRegistrations().then(all => all.length)') == 0
