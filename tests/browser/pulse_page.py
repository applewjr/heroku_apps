"""Pulse's page in the browser tests: signed in, with a list of its own.

The `pulse` fixture (conftest.py) opens a window. Its database is
tests/pulse_fakes.py's SQLite one, and the lines are made up.
"""

import datetime as dt
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

try:
    from playwright.sync_api import Error  # noqa: E402
except ImportError:          # not installed: conftest.py skips the tests
    Error = Exception

import config  # noqa: E402
from functions import pulse_days, pulse_store  # noqa: E402
from pulse_fakes import NOW, RULE_PLACE, Device, under  # noqa: E402

STORE = pulse_store.PRACTICE
FIRST = 'Notes + Backlog'           # the first tab's name, until James gives it another
PC, BIG, PHONE = (1280, 800), (2560, 1300), (402, 874)
# The page uses each system's own font, and CI's is a lot wider than Windows's:
# what fitted on a PC was cut off there. Verdana (Windows) and DejaVu Sans (CI)
# have the same widths, so every test lays the page out alike on both.
# PULSE_FONT=system-ui runs them in the machine's own font.
FONT = os.environ.get('PULSE_FONT', 'Verdana, "DejaVu Sans"')


class Clock:
    """The server's time: noon on TODAY when the test starts. When a test moves
    it on, the page follows: it sets its clock by the server's answers."""

    def __init__(self):
        self.ahead = NOW.timestamp() - time.time()

    def time(self):
        return time.time() + self.ahead

    def now(self, tz=None):
        return dt.datetime.fromtimestamp(self.time(), tz or dt.timezone.utc)

    def days_on(self, n, hour=12):
        self.ahead += n * 86400 + (hour - 12) * 3600

    def day(self):
        return pulse_days.today_at(self.now()).isoformat()


class Window:
    """One device: its own storage and sign-in."""

    def __init__(self, browser, url, size=PC, mine=True, theme='dark', ahead=0, offline=False):
        phone = size == PHONE
        # Without offline, no service worker (static/pulse/sw.js): a test that
        # loses or holds requests has to see every one of them.
        self.context = browser.new_context(viewport={'width': size[0], 'height': size[1]}, is_mobile=phone,
                                           has_touch=phone, device_scale_factor=2 if phone else 1,
                                           permissions=['clipboard-read', 'clipboard-write'],
                                           service_workers='allow' if offline else 'block')
        self.context.route(lambda address: not address.startswith((url, 'blob:', 'data:')), lambda route: route.abort())
        self.context.add_init_script("""(() => {
            const font = new CSSStyleSheet();
            font.replaceSync('body, .nv, .nt { font-family: %s !important; }');
            document.adoptedStyleSheets = [font];
        })()""" % FONT)
        if ahead:                       # seconds: the device's clock, like the server's in the test
            self.context.add_init_script("""(() => {
                const Real = Date, ahead = %d;
                window.Date = class extends Real {
                    constructor(...a) { if (a.length) super(...a); else super(Real.now() + ahead); }
                    static now() { return Real.now() + ahead; }
                };
            })()""" % (ahead * 1000))
        self.url, self.problems = url, []
        self.page = self.open()
        self.sign_in(mine)
        if theme != 'dark':
            self.js("theme => Pulse.setTheme(theme)", theme)

    def open(self):
        page = self.context.new_page()
        page.set_default_timeout(6000)
        page.on('pageerror', lambda e: self.problems.append(str(e.stack or e)))
        page.on('console', lambda m: self.problems.append(m.text) if m.type == 'error' and 'Failed to load' not in m.text else None)
        page.goto(self.url + '/pulse')
        return page

    def sign_in(self, mine=True):
        self.page.fill('[name=username]', config.ADMIN_USERNAME)
        self.page.fill('[name=current-password]', config.ADMIN_PASSWORD)
        if mine:
            self.page.check('.own input')
        self.page.click('button[type=submit]')
        self.page.wait_for_selector('#root .panel')
        self.js('Pulse.grace = Pulse.stay = 700')   # how long a checked line and an Undo message stay: 3000 and 6000 for James
        self.caught_up(STORE.head().rev)

    def sign_in_runs_out(self):
        """Not while an answer is on its way: it can bring a renewed sign-in."""
        self.js("() => new Promise(held => { navigator.locks.request('pulse-sync', () => { held(); return new Promise(done => { window.letGo = done; }); }); })")
        self.context.clear_cookies()

    def until(self, code, arg=None, seconds=8, page=None):
        """Wait until `code` is true on the page. Not Playwright's own
        wait_for_function: the page's script-src doesn't allow it."""
        end = time.monotonic() + seconds
        while True:
            try:
                if (page or self.page).evaluate(code, arg):
                    return
            except Error as e:
                if 'navigation' not in str(e):      # the page is loading itself again
                    raise
            assert time.monotonic() < end, f'never happened: {code}'
            time.sleep(.03)

    def saved(self, seconds=8):
        """Until everything done here is on the server."""
        self.until("Pulse.status()[0] === 'ok'", seconds=seconds)

    def caught_up(self, rev, seconds=15):
        self.until("rev => { if (Pulse.base().rev >= rev && !Pulse.waiting().length) return true; Pulse.sync(); return false; }", rev, seconds)

    def js(self, code, arg=None):
        return self.page.evaluate(code, arg)

    def resize(self, width, height=800):
        """Make the window another size and wait until the page has heard. The
        styles change at once, but what the page measures itself comes with the
        resize event, which can be several sizes late on a slow machine."""
        self.js("""width => { window.heard = innerWidth === width;
            addEventListener('resize', function on() { if (innerWidth === width) { window.heard = true; removeEventListener('resize', on); } }); }""", width)
        self.page.set_viewport_size({'width': width, 'height': height})
        self.until('window.heard')

    def add_box(self, page=None):
        """Open the add box, as N does."""
        (page or self.page).evaluate('Pulse.quickAdd()')

    def key(self, *keys):
        for key in keys:
            self.page.keyboard.press(key)

    def type(self, text):
        self.page.keyboard.type(text)

    def line(self, text):
        """The row with exactly these words. A repeat's are on every day: the
        first of them is the one that's due next."""
        words = self.page.locator('.tx', has_text=re.compile(f'^{re.escape(text)}$'))
        return self.page.locator('.ln').filter(has=words).first

    def edit(self, text):
        """Put the caret at the end of a line."""
        self.line(text).locator('.tx').click()
        self.page.wait_for_selector('.ln.ed')
        self.key('End')

    def lines(self, where):
        """The lines under a panel ('today', 'backlog', a day), as [indent, words]."""
        return self.js("""where => {
            const id = where === 'today' ? 'd' + Pulse.today() : /^\\d/.test(where) ? 'd' + where : where;
            return [...document.querySelectorAll('#' + CSS.escape(id) + ' .ln')].map(x =>
                [+x.style.getPropertyValue('--d'), x.querySelector('.tx').textContent]);
        }""", where)

    def close(self):
        self.context.close()


def cut_off(page):
    """Anything on the page whose text doesn't fit: there must be none.
    Measured where everything ends up, not while something still slides."""
    return page.evaluate("""() => {
        document.getAnimations().forEach(a => { if (a.effect.getComputedTiming().endTime < Infinity) a.finish(); });
        const bad = [];
        document.querySelectorAll('body *').forEach(x => {
            const s = getComputedStyle(x), r = x.getBoundingClientRect();
            if (!r.width || !r.height || s.visibility === 'hidden' || !x.textContent.trim() || x.closest('select')) return;
            if (s.textOverflow === 'ellipsis' || x.scrollWidth > x.clientWidth + (x.querySelector('.ed, [contenteditable]') || x.closest('.ed') ? 4 : 1) && x.clientWidth && !/auto|scroll/.test(s.overflowX))
                bad.push(x.className + ' ' + x.scrollWidth + '>' + x.clientWidth + ' ' + x.textContent.slice(0, 40));
            if (r.right > innerWidth + 1) { const p = x.closest('.strip'); if (!p) bad.push('off the right: ' + x.className + ' ' + x.textContent.slice(0, 40)); }
        });
        if (document.documentElement.scrollWidth > innerWidth) bad.push('the page is wider than the screen');
        return bad;
    }""")


def dump(window):
    """The list a window shows, to compare with another's or the server's."""
    book = window.js("Pulse.book()")
    rows = sorted((r['id'], r['place'], r['day'], r['part'], r['parent'], r['pos'], r['text'])
                  for r in book['rows'].values() if r['state'] == 'open')
    pads = window.js("Pulse.tabsOf(Pulse.book()).map(t => [t.name, Pulse.padOf(Pulse.book(), t.id).text])")
    return json.loads(json.dumps(rows)), book['notes']['text'], pads


def seed(*lines, notes=None):
    """Put lines in the list: (text, place, [the ones under it])."""
    device, ops, last = Device('seed'), [], {}

    def add(text, to, kids=()):
        op = device.op('add', f'seedline{len(ops):04}', text=text, to=to, after=last.get(str(to)))
        last[str(to)] = op['line']
        ops.append(op)
        for kid in kids:
            words, below = (kid, ()) if isinstance(kid, str) else kid
            add(words, under(op['line']), below)

    for text, to, *kids in lines:
        add(text, to, *kids)
    if notes is not None:
        ops.append(device.op('notes', text=notes, over=0))
    head = STORE.head()
    answer = STORE.save(ops, head.rev, head.list_id, NOW)
    assert all(r['ok'] for r in answer['results']), answer['results']


def repeats(*some):
    """Put repeats in Settings: (text, when it's due, the ones under it...)."""
    device, ops, last = Device('repeats'), [], None

    def add(text, to, after=None):
        ops.append(device.op('add', f'repeat{len(ops):04}', text=text, to=to, after=after))
        return ops[-1]['line']

    for text, rule, *subs in some:
        last, before = add(text, RULE_PLACE, last), None
        for sub in subs:
            before = add(sub, under(last), before)
        ops.append(device.op('rule', last, set=rule))
    head = STORE.head()
    answer = STORE.save(ops, head.rev, head.list_id, NOW)
    assert all(r['ok'] for r in answer['results']), answer['results']


def server():
    """The server's open lines, Notes and tabs, as pulse_page.dump() has them."""
    found = STORE.everything()
    rows = sorted([r['id'], r['place'], r['day'], r['part'], r['parent'], r['pos'], r['text']]
                  for r in found['lines'] if r['state'] == 'open')
    tabs = found['tabs'] if found['tabs'] and not found['tabs'][0]['id'] else [{'id': '', 'name': FIRST}, *found['tabs']]
    return rows, found['notes'], [[tab['name'], tab.get('notes', found['notes'])] for tab in tabs]


def texts():
    return [r[-1] for r in server()[0]]


def paste(w, html, plain='x'):
    w.js("""([html, plain]) => {
        const d = new DataTransfer(); if (html) d.setData('text/html', html); d.setData('text/plain', plain);
        document.querySelector('.ln.ed .tx').dispatchEvent(new ClipboardEvent('paste', {clipboardData: d, bubbles: true, cancelable: true}));
    }""", [html, plain])
