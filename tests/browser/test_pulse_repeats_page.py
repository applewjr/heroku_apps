"""Pulse's repeats in a real Chrome: Settings, the menu of a line, the days
they fill in, and what happens when they're missed. The server's own side is
tests/test_pulse_repeats.py. Made-up lines only, the repo is public.
"""

import json
import os
import random
from datetime import timedelta

import pytest

from functions import pulse_days, pulse_ops, pulse_repeats
from pulse_fakes import BACKLOG, DUE, NOW, RULE_PLACE, TODAY, Device, day, random_op, random_rule, under
from pulse_page import BIG, PC, PHONE, STORE, cut_off, dump, repeats, seed, server

ALL, WEEK = [0, 1, 2, 3, 4, 5, 6], [0, 1, 2, 3, 4]
CAT = ('feed the cat', {'slots': [['m', '', ALL]]}, 'wet food', 'clean the bowl')
WALK = ('1700 - stretch', {'slots': [['e', '', WEEK], ['m', '0800', [5, 6]]]}, '1700 - long walk')
PLANTS = ('water the plants', {'slots': [['e', '', [0, 3]]]})
ANSWERED = "!/Loading/.test(document.querySelector('.checked').textContent)"        # what Settings asks the server for is there


def on(n):
    return day(n)['day']


def tags(w):
    """[words, tag] of the lines of today that have one."""
    return w.js("""() => [...document.querySelectorAll('.big .ln')].filter(x => x.querySelector('.tag'))
        .map(x => [x.querySelector('.tx').textContent, x.querySelector('.tag').textContent])""")


def settings(w):
    w.page.click('#setb')
    w.page.wait_for_selector('.set')
    w.until(ANSWERED)


def row(w, text):
    """A repeat's row in Settings."""
    return w.page.locator('.rule[data-rule]').filter(has=w.page.locator('.tx', has_text=text)).first


def click(w, text, *slots):
    for slot in slots:
        row(w, text).locator(f'[aria-label="{slot}"]').click()


def later(w, clock, days, hour=12):
    """The page's clock and the server's, some days on."""
    clock.days_on(days, hour)
    w.js('Pulse.sync()')
    w.until("day => Pulse.today() === day && Pulse.base().day === day", clock.day())
    w.js('Pulse.draw()')


# ---- the page and the server do the same

def test_both_know_the_same_days(pulse):
    w = pulse()
    for rule, start, days, want in DUE:
        got = w.js("""([rule, start, days]) => {
            const out = []; rule = Object.assign(Pulse.newRule(), rule);
            for (let n = 0; n < days; n++) {
                const day = Pulse.plus(start, n), found = Pulse.slotsOn(rule, day).map(s => s[0]); if (!found.length) continue;
                out.push(+day.slice(5, 7) + '/' + +day.slice(8) + (found.join() === 'e' ? '' : ' ' + found.join(' ')));
            }
            return out.join(', ');
        }""", [rule, start, days])
        assert got == want, rule


def test_the_page_and_the_server_do_the_same_with_repeats(pulse, monkeypatch, clock):
    """Some days of changes to a list with repeats, and then one more batch,
    done by both. Only the server makes copies, so not in that batch."""
    w = pulse()
    for seed_no in range(*map(int, os.environ.get('PULSE_SEEDS', '0 8').split())):
        rng, device, now = random.Random(seed_no), Device(f'try{seed_no:04}'), NOW
        monkeypatch.setattr(pulse_ops.secrets, 'token_hex', lambda n, rng=rng: f'{rng.getrandbits(8 * n):0{2 * n}x}')
        first = STORE.head()
        begin = [device.op('add', f'{seed_no}repeat{n:05}', text=f'repeat {n}', to=RULE_PLACE, after=None) for n in range(3)]
        begin += [device.op('add', f'{seed_no}subsub{n:05}', text=f'below {n}', to=under(begin[n]['line']), after=None) for n in range(2)]
        begin += [device.op('rule', begin[n]['line'], set={'slots': [['e', '', ALL], ['m', '0700', [n, n + 1]]]}) for n in range(3)]
        begin.append(device.op('add', f'{seed_no}lineaaaa', text='a', to=day(), after=None))
        STORE.save(begin, first.rev, first.list_id, now)
        mine = [op['line'] for op in begin[:3]]

        def some(device, most, answer):
            sent, last, ops = {r['id']: r for r in answer['lines']}, {}, []

            def whole(id):                      # a closed line can come without the one it's under
                return id is None or id in sent and whole(sent[id]['parent'])

            lines, there = [id for id in sent if whole(id)], [id for id in mine if id in sent]
            for _ in range(rng.randint(1, most)):
                known = {r['id']: r['text_rev'] for r in answer['lines']}
                op = random_rule(rng, device, there, lines) if there and rng.random() < .3 else random_op(rng, device, lines, known, TODAY)
                if op['kind'] in ('text', 'add'):
                    if op['kind'] == 'text' and op['line'] in last:
                        op['on'] = last[op['line']]
                    last[op['line']] = op['id']
                ops.append(op)
            return ops

        for _ in range(6):
            now += timedelta(days=rng.choice([0, 0, 1, 1, 3]))
            head = STORE.head()
            STORE.save(some(device, 12, STORE.state(0, '', now)), head.rev, head.list_id, now)
        before = json.loads(json.dumps(STORE.state(0, '', now)))
        now += timedelta(days=rng.choice([0, 1, 4]))
        ops = some(Device(f'end{seed_no:04}'), 25, before)
        with monkeypatch.context() as quiet:
            quiet.setattr(pulse_repeats, 'refill', lambda *_a, **_k: None)
            answer = STORE.save(ops, before['rev'], before['list'], now)
            after = json.loads(json.dumps(STORE.state(0, '', now)))
        assert len(answer['results']) == len(ops)
        good = {r['id'] for r in answer['results'] if r['ok']}
        shown = w.js("""([ops, before, today, good]) => {
            const book = {rows: {}, rules: {}, notes: {text: '', rev: 0}}, did = {}, real = Pulse.today; Pulse.today = () => today;
            before.lines.forEach(r => { book.rows[r.id] = r; }); (before.rules || []).forEach(r => { book.rules[r.id] = r; });
            if (today > before.day) Pulse.tidy(book, true);
            ops.forEach(op => {
                if (op.undoes) { const was = did[op.undoes]; op.closed = was && was.kind === (op.kind === 'uncheck' ? 'check' : 'remove') && was.closed || []; }
                if (good.includes(op.id)) Pulse.apply(book, op); did[op.id] = op;
            });
            Pulse.tidy(book); Pulse.today = real; return book;
        }""", [ops, before, pulse_days.today_at(now).isoformat(), sorted(good)])
        fields = ('place', 'day', 'part', 'parent', 'pos', 'state', 'text', 'own', 'series', 'series_day', 'slot', 'once')
        live = ('open', 'miss')
        want = {r['id']: [r[f] for f in fields] for r in after['lines'] if r['state'] in live}
        got = {id: [r[f] for f in fields] for id, r in shown['rows'].items() if r['state'] in live}
        assert got == want, seed_no
        rules = {r['id']: {k: v for k, v in r.items() if k != 'rev'} for r in after['rules']}
        assert {id: {k: v for k, v in r.items() if k != 'rev'} for id, r in shown['rules'].items() if id in rules} == rules, seed_no


# ---- Settings

def test_adding_a_repeat_in_settings(pulse):
    w = pulse()
    settings(w)
    assert 'Nothing repeats yet' in w.page.inner_text('.set')
    w.page.click('[data-act=addrepeat]')
    w.page.click('.rule[data-rule] [aria-label="Wed morning"]')         # before a word is typed
    w.type('feed the cat')
    w.key('Enter')
    w.type('water the plants')
    w.key('Enter', 'Escape')
    click(w, 'feed the cat', 'Fri evening')
    click(w, 'water the plants', 'Thu day', 'Thu evening', 'Thu day')
    w.edit('feed the cat')
    w.key('Enter', 'Tab')
    w.type('wet food')
    w.key('Escape')
    w.saved()
    assert row(w, 'feed the cat').locator('.next').inner_text() == 'Wed\u00a03/10'
    w.page.click('#setb')
    assert w.lines('today') == [[0, 'feed the cat'], [1, 'wet food']]
    assert w.lines(on(1)) == [[0, 'water the plants']]
    assert w.lines(on(2)) == [[0, 'feed the cat'], [1, 'wet food']]
    assert w.page.locator('#later').count() == 0                        # two weeks are filled in, and only one shows
    # Its words changed: the days follow, but not the one written in by hand.
    w.edit('wet food')
    w.type(' and dry')
    w.key('Escape')
    settings(w)
    w.edit('wet food')
    w.type(' only')
    w.key('Escape')
    w.saved()
    w.page.click('#setb')
    assert w.lines('today')[1] == [1, 'wet food and dry'] and w.lines(on(2))[1] == [1, 'wet food only']
    # And all of it can be taken back.
    for _ in range(12):
        w.key('Control+z')
    w.saved()
    assert server()[0] == [] == w.lines('today') + w.lines(on(1)) + w.lines(on(2))


def test_settings_has_no_checking_or_picking(pulse):
    repeats(CAT, PLANTS)
    w = pulse()
    settings(w)
    w.edit('feed the cat')
    w.key('Control+Enter')
    w.line('water the plants').locator('.tx').click(modifiers=['Shift'])
    assert w.page.locator('.picked').is_hidden() and w.page.locator('.set .box:visible').count() == 0
    w.key('Escape')
    w.saved()
    assert len([r for r in server()[0] if r[1] == 'rule']) == 2


def test_how_often(pulse):
    repeats(PLANTS)
    w = pulse()
    settings(w)
    plants = row(w, 'water the plants')

    def coming():
        return plants.locator('.next').inner_text().replace('\u00a0', ' ')

    def choose(name, value):
        plants.locator(f'[aria-label="{name}"]').select_option(value)

    assert coming() == 'Thu 3/11'
    choose('How often', 'week2')
    assert coming() == 'Thu 3/11, Mon 3/22, Thu 3/25'
    start = plants.locator('[aria-label="Start date"]')
    assert start.input_value() == on(1)
    start.focus()
    w.type('03182027')                                                  # typed one digit at a time, it keeps its place
    assert start.input_value() == '2027-03-18' and w.js("document.activeElement.getAttribute('aria-label')") == 'Start date'
    assert coming() == 'Thu 3/18, Mon 3/29, Thu 4/1'
    choose('How often', 'day')
    assert plants.locator('[aria-label="Day of the month"]').input_value() == '18' and coming() == 'Thu 3/18, Sun 4/18, Tue 5/18'
    choose('Day of the month', '31')
    assert "or the month's last day" in plants.inner_text() and coming() == 'Wed 3/31, Fri 4/30, Mon 5/31'
    choose('How often', 'nth')
    choose('Which one', '-1')
    choose('Weekday', '4')
    assert coming() == 'Fri 3/26, Fri 4/30, Fri 5/28'
    choose('How often', 'last')
    assert coming() == 'Wed 3/31, Fri 4/30, Mon 5/31'
    plants.locator('[aria-label="That day\'s morning"]').click()
    w.saved()
    assert STORE.state(0, '', NOW)['rules'][0]['month_part'] == 'm'
    choose('How often', 'week')                                          # its weekdays were kept
    assert coming() == 'Thu 3/11' and plants.locator('.cell .on').count() == 2
    plants.locator('[data-act=until]').click()
    w.type('03092027')
    assert coming() == 'ended 3/9'
    plants.locator('[aria-label="Until"]').fill('2027-03-10')
    assert coming() == 'ends 3/10, before its next day (3/11)'
    plants.locator('[data-act=noend]').click()
    assert coming() == 'Thu 3/11'
    click(w, 'water the plants', 'Mon evening', 'Thu evening')
    assert coming() == 'no day picked'
    choose('If I miss it', 'drop')
    w.saved()
    rule = STORE.state(0, '', NOW)['rules'][0]
    assert (rule['if_missed'], rule['ends'], rule['how']) == ('drop', None, 'week')
    assert [r for r in server()[0] if r[1] == 'day'] == []


def test_a_time_for_each_part(pulse):
    repeats(WALK)
    w = pulse()
    settings(w)
    walk = row(w, 'stretch')
    morning = walk.locator('[aria-label^="Time in the morning"]')
    assert morning.input_value() == '0800'
    morning.fill('25')
    morning.press('Tab')
    assert morning.input_value() == '0800' and 'four digits' in w.page.inner_text('#toast')
    morning.fill('9:30')
    morning.press('Tab')
    w.saved()
    w.page.click('#setb')
    assert w.lines(on(3)) == [[0, '0930 - stretch'], [1, '0930 - long walk']]
    assert w.lines('today') == [[0, '1700 - stretch'], [1, '1700 - long walk']]


def test_the_rows_set_the_order_of_a_day(pulse):
    repeats(PLANTS, ('pay a bill', {'slots': [['e', '', [3]]]}), ('call home', {'slots': [['e', '', [3]]]}))
    w = pulse()
    assert w.lines(on(1)) == [[0, 'water the plants'], [0, 'pay a bill'], [0, 'call home']]
    settings(w)
    grip, to = w.line('call home'), w.line('water the plants').bounding_box()
    grip.hover()
    grip.locator('.grip').hover()
    w.page.mouse.down()
    w.page.mouse.move(to['x'] + 60, to['y'] + 2, steps=4)
    w.page.mouse.up()
    w.edit('water the plants')
    w.key('Alt+ArrowDown', 'Escape')
    w.saved()
    w.page.click('#setb')
    assert w.lines(on(1)) == [[0, 'call home'], [0, 'pay a bill'], [0, 'water the plants']]


# ---- from a line's menu

def pick(w, text, *names):
    for name in names:
        w.line(text).hover()
        w.line(text).locator('[data-act=menu]').click()
        w.page.click(f'#menu button:text-is("{name}")')


def test_making_a_line_repeat_from_its_menu(pulse):
    seed(('0700 - run', day(0, 'm'), [('shoes', ['laces'])]), ('someday', BACKLOG))
    w = pulse()
    before = dump(w)
    run = [[0, '0700 - run'], [1, 'shoes'], [2, 'laces']]
    pick(w, '0700 - run', 'Every day')
    w.saved()
    assert [w.lines('today'), w.lines(on(1)), w.lines(on(6))] == [run] * 3
    assert w.page.locator('#later').count() == 0
    pick(w, '0700 - run', 'Every other Wed, starting 3/10')
    w.saved()
    assert [w.lines('today'), w.lines(on(1)), w.lines(on(6))] == [run, [], []]
    w.key('Control+z')
    w.saved()
    assert w.lines(on(1)) == run
    pick(w, '0700 - run', 'Stop repeating')
    w.saved()
    assert [w.lines('today'), w.lines(on(1))] == [run, []]
    w.key('Control+z')
    w.saved()
    assert [w.lines('today'), w.lines(on(1))] == [run, run]
    w.key('Control+z')
    w.saved()
    assert dump(w) == before and server()[0] == [list(r) for r in before[0]]
    pick(w, 'someday', 'Weekdays')                                       # from Backlog: it starts today
    w.saved()
    assert w.lines('backlog') == [] and [0, 'someday'] in w.lines('today') and [0, 'someday'] in w.lines(on(5))
    pick(w, 'someday', 'Open in Settings')
    w.until(ANSWERED)                                                    # that draws the page again: the row stays marked
    assert row(w, 'someday').is_visible() and 'here' in row(w, 'someday').get_attribute('class')


def test_a_weekend_line_made_to_repeat_on_weekdays_stays(pulse, clock):
    clock.days_on(3)                                                     # a Saturday
    seed(('call', day(3, 'm'), ['number']))
    w = pulse()
    before = dump(w)
    pick(w, 'call', 'Weekdays')
    w.saved()
    call = [[0, 'call'], [1, 'number']]
    assert [w.lines('today'), w.lines(on(4)), w.lines(on(5))] == [call, [], call] and dump(w)[0] == json.loads(json.dumps(server()[0]))
    w.key('Control+z')
    w.saved()
    assert dump(w) == before and server()[0] == [list(r) for r in before[0]]


@pytest.mark.parametrize('name, coming', [
    ('Every Wed', 'Wed 3/10'), ('Monthly, on day 10', 'Wed 3/10, Sat 4/10, Mon 5/10'), ('Monthly, 2nd Wed', 'Wed 3/10, Wed 4/14, Wed 5/12')])
def test_what_the_menu_sets(pulse, name, coming):
    seed(('a chore', day(0, 'd')))
    w = pulse()
    pick(w, 'a chore', name)
    w.saved()
    settings(w)
    assert row(w, 'a chore').locator('.next').inner_text().replace('\u00a0', ' ') == coming


def test_the_menu_marks_how_it_repeats_now(pulse):
    seed(('a chore', day(0, 'd')))
    repeats(('1700 - run', {'slots': [['e', '1700', [0, 1, 2, 3, 4]]]}), ('swim', {'slots': [['e', '', [0, 2]]]}))
    w = pulse()

    def marked(text):
        w.line(text).hover()
        w.line(text).locator('[data-act=menu]').click()
        return w.page.locator('#menu [aria-current]').all_inner_texts()

    assert marked('a chore') == []
    w.key('Escape')
    assert marked('swim') == []                                          # Mon and Wed: none of these
    w.key('Escape')
    assert marked('1700 - run') == ['Weekdays']
    w.page.click('#menu [aria-current]')                                 # what it is already: its time stays
    assert w.js('Pulse.waiting().length') == 0 and w.page.locator('#menu').count() == 0
    for name in ('Every Wed', 'Every other Wed, starting 3/10', 'Monthly, on day 10', 'Monthly, 2nd Wed', 'Every day'):
        pick(w, 'a chore', name)
        assert marked('a chore') == [name]
        w.key('Escape')
    w.saved()


def test_a_repeat_changed_elsewhere_while_its_menu_is_open(pulse):
    repeats(('1700 - run', {'slots': [['e', '1700', [0, 1, 2, 3, 4]]]}))
    w, phone = pulse(), Device('phone')
    run = next(r['id'] for r in STORE.everything()['lines'] if r['place'] == 'rule')

    def slots():
        return next(r['slots'] for r in STORE.everything()['rules'] if r['id'] == run)

    def pick_after(days, name):
        """Open the menu, let the phone change the days, then pick."""
        w.line('1700 - run').hover()
        w.line('1700 - run').locator('[data-act=menu]').click()
        head = STORE.head()
        STORE.save([phone.op('rule', run, set={'slots': [['e', '1700', days]]})], head.rev, head.list_id, NOW)
        w.caught_up(STORE.head().rev)
        w.page.click(f'#menu button:text-is("{name}")')
        w.saved()

    pick_after(ALL, 'Weekdays')                                          # marked when it opened, but not so anymore
    assert [s[2] for s in slots()] == [[0, 1, 2, 3, 4]]
    pick_after(ALL, 'Every day')                                         # not marked then, and it is by now: its time stays
    assert slots() == [['e', '1700', ALL]]


# ---- as days go by

def test_folding_a_repeat_folds_it_every_day(pulse, clock):
    repeats(CAT)
    w = pulse()
    w.line('feed the cat').locator('.fold').first.click()
    assert w.lines('today') == w.lines(on(1)) == [[0, 'feed the cat']]
    later(w, clock, 1)
    assert w.lines('today') == [[0, 'feed the cat']]
    w.page.locator('.big .ln .fold').first.click()
    assert w.lines(on(2)) == [[0, 'feed the cat'], [1, 'wet food'], [1, 'clean the bowl']]


def test_what_a_missed_one_says(pulse, clock):
    repeats(CAT, PLANTS, ('free thing', {'slots': [['e', '', ALL]], 'if_missed': 'drop'}))
    seed(('mine', day(0, 'm')))
    w = pulse()
    assert tags(w) == []
    later(w, clock, 1)
    assert sorted(tags(w)) == [['feed the cat', 'not done yesterday'], ['mine', 'from Wed']]
    assert [t for _, t in w.lines('today')].count('feed the cat') == 1
    later(w, clock, 1)                                                  # a Friday: the plants were due on Thursday
    assert sorted(tags(w)) == [['feed the cat', 'missed 2 in a row'], ['mine', 'from Wed'], ['water the plants', 'from Thu']]
    later(w, clock, 3)
    assert ['water the plants', 'not done last Thu'] in tags(w) and ['feed the cat', 'missed 5 in a row'] in tags(w)
    later(w, clock, 4)                                                  # Friday again: Thu, Mon, Thu
    assert ['water the plants', 'missed 3 in a row'] in tags(w)
    assert not [t for t in tags(w) if t[0] == 'free thing']
    # Doing it once is enough: the missed ones don't come back.
    for text in ('feed the cat', 'water the plants'):
        w.line(text).locator('.box').first.click()
    w.until("!document.querySelector('.ln.done')")
    w.saved()
    assert not {'feed the cat', 'water the plants'} & {t for _, t in w.lines('today')}
    later(w, clock, 1)
    assert [t for t in tags(w) if t[0] == 'feed the cat'] == [] and [0, 'feed the cat'] in w.lines('today')


def test_what_was_typed_in_a_repeat_stays_in_view(pulse, clock):
    repeats(CAT, PLANTS, ('free thing', {'slots': [['e', '', ALL]], 'if_missed': 'drop'}))
    w = pulse()
    for text, note in (('wet food', 'the tin at the back'), ('free thing', 'code is on the desk')):
        w.edit(text)
        w.key('Enter', 'Tab')
        w.type(note)
        w.key('Escape')
    w.edit('clean the bowl')
    w.type(' twice')
    w.key('Escape')
    w.saved()
    for days in (1, 6, 7):
        later(w, clock, days)
        lines = w.lines('today')
        assert [2, 'the tin at the back'] in lines and [1, 'clean the bowl twice'] in lines and [1, 'code is on the desk'] in lines
        assert [t for _, t in lines].count('feed the cat') == 1


def test_a_new_day_without_signal(pulse, clock):
    """At 0300 the page folds the missed ones itself, and once it has signal
    both have the same list."""
    repeats(CAT, WALK, PLANTS)
    w = pulse()
    w.context.route('**/pulse/**', lambda route: route.abort())
    # A request sent before this can still be on its way, and its answer would
    # bring the new day too: the page would end up two days on. Syncs take
    # turns, so once this one has failed, none is left.
    w.js('Pulse.sync()')
    w.until("Pulse.status()[1].startsWith('Offline')")
    clock.days_on(1)
    w.js("ahead => { const real = Pulse.now; Pulse.now = () => real() + ahead; }", 86400000)
    w.js("Pulse.changed()")
    assert ['feed the cat', 'not done yesterday'] in tags(w)
    w.edit('wet food')
    w.type(' today')
    w.key('Escape')
    pick(w, 'water the plants', 'Every day')
    w.line('1700 - stretch').locator('.box').first.click()
    w.until("!document.querySelector('.ln.done')")
    shown = w.lines(on(1))
    w.context.unroute('**/pulse/**')
    w.js('Pulse.sync()')
    w.saved()
    w.page.reload()
    w.page.wait_for_selector('#root .panel')
    w.saved()
    assert w.lines(on(1)) == shown and [1, 'wet food today'] in shown
    assert json.loads(json.dumps(dump(w))) == json.loads(json.dumps(server()))


def test_a_line_never_leaves_while_the_caret_is_in_it(pulse):
    repeats(CAT)
    seed(('call the office', day(0, 'd')), ('later on', day(0, 'd')))
    pc, phone = pulse(), pulse()
    tomorrow = pc.page.locator(f'#d{on(1)} .ln', has_text='feed the cat')
    tomorrow.locator('.tx').click()                                      # the caret is in tomorrow's
    settings(phone)
    click(phone, 'feed the cat', 'Thu morning')                          # and it isn't due on Thursdays anymore
    phone.saved()
    pc.caught_up(STORE.head().rev)
    pc.key('End')
    pc.type(' anyway')
    pc.key('Escape')
    pc.saved()
    assert pc.lines(on(1))[0] == [0, 'feed the cat anyway']
    pc.edit('call the office')
    phone.page.click('#setb')
    for text in ('call the office', 'later on'):
        phone.line(text).locator('.box').click()
    phone.saved()
    pc.caught_up(STORE.head().rev)
    assert [0, 'call the office'] in pc.lines('today') and [0, 'later on'] not in pc.lines('today')
    pc.key('Escape')                                                     # nothing typed: it leaves now
    assert [0, 'call the office'] not in pc.lines('today')


# ---- the template from the Doc

TEMPLATE = """/Mon
\tMORNING
\t\tFeed the cat
\t0900-1700 - WORK
\t\tOil the hinges
\tEVENING
\t\t1700 - feed the ducks
\t\t\t1700 - take the old bread
\t\tWater the plants
\t\tWind the clock
25/Thurs
\tMORNING
\t\tFeed the cat
\t0900-1700 - WORK
\t\tOil the hinges
\t\tCount the spoons
\tEVENING
\t\tSweep the steps
\t\t1700 - feed the ducks
\t\t\t1700 - take the old bread
\t\tWind the clock
\t\tCheck the mail
Saturday
\tMORNING
\t\tPicnic today
\t\t\t0815 - fill the basket
\t\t\t\tblanket
\t\t\t0925 - find a tree
\t\t0800 - feed the ducks
\t\t\t0800 - take the old bread
\tDAY
\t\t1200-1300 - lunch with Sam
\t\t1700 - feed the ducks
\t\t\t1700 - take the old bread
\tEVENING
\t\tWind the clock
a stray line"""


def template(n):
    """The lines of one of its days, as Window.lines() has them."""
    out, here = [], False
    for line in TEMPLATE.splitlines():
        depth = len(line) - len(line.lstrip('\t'))
        if not depth:
            here = {'/Mon': 5, '25/Thurs': 1, 'Saturday': 3}.get(line) == n
        elif here and depth > 1:
            out.append([depth - 2, line.strip()])
    return out


def give(w, plain):
    w.js("""plain => {
        const d = new DataTransfer(), t = document.querySelector('#template'); d.setData('text/plain', plain); t.focus();
        t.dispatchEvent(new ClipboardEvent('paste', {clipboardData: d, bubbles: true, cancelable: true}));
    }""", plain)


def test_pasting_the_template(pulse):
    # Some of this week is on the list already, typed by hand.
    seed(('Oil the hinges', day(1, 'd')), ('1700 - feed the ducks', day(1), ['1700 - take the old bread', 'my own note']),
         ('Water the plants', day(5)), ('Water the plants', day(6)))
    w = pulse()
    before = dump(w)
    settings(w)
    give(w, 'one\ntwo')
    assert 'No days in that' in w.page.inner_text('#toast')
    give(w, TEMPLATE)
    said = w.page.inner_text('.set')
    assert 'Check your template' in said and 'makes 10 repeats' in said and 'a stray line' in said
    assert '3 lines on your days already say the same' in said
    assert [x.split('\n')[0] for x in w.page.locator('.found .what').all_inner_texts()] == [
        'Feed the cat', 'Oil the hinges', 'Count the spoons', 'Sweep the steps', 'Picnic today', '1200-1300 - lunch with Sam',
        '1700 - feed the ducks', 'Water the plants', 'Wind the clock', 'Check the mail']
    w.saved()
    assert len(server()[0]) == 6                                        # nothing yet
    w.page.click('[data-act=savetemplate]')
    w.saved()
    assert w.page.locator('.rule[data-rule]').count() == 10
    w.page.click('#setb')
    note = template(1)
    note.insert(note.index([1, '1700 - take the old bread']) + 1, [1, 'my own note'])
    assert sorted(w.lines(on(1))) == sorted(note)
    assert w.lines(on(3)) == template(3)
    assert w.lines(on(5)) == template(5)
    assert w.lines(on(6)) == [[0, 'Water the plants']] and w.lines('today') == []
    settings(w)
    give(w, TEMPLATE.replace('MORNING', 'MORN').replace('EVENING', 'EVE'))      # the page's own words for them
    assert 'Everything in it repeats already' in w.page.inner_text('.set')
    w.page.click('[data-act=notemplate]')
    w.key('Control+z')                                                  # one step takes all of it back
    w.saved()
    assert dump(w) == before


# ---- checked off lately

def test_the_boxes_in_settings_stay_while_checked_off_lately_loads(pulse):
    """It's asked for when Settings opens, and the answer can take a while. A
    file being picked by then, or a caret in the template, isn't lost."""
    w, held = pulse(), []
    w.context.route('**/pulse/checked', held.append)
    w.page.click('#setb')
    with w.page.expect_file_chooser() as got:
        w.page.click('#restorefile')
    w.page.click('#template')
    w.until("document.activeElement.id === 'template'")
    assert held and 'Loading' in w.page.inner_text('.checked')
    held[0].continue_()
    w.until(ANSWERED)
    assert w.js('document.activeElement.id') == 'template'
    for text in ('not a list', 'not a list'):       # the same file twice: it says so both times
        w.js("document.querySelector('#toast')?.remove()")
        got.value.set_files({'name': 'a.json', 'mimeType': 'application/json', 'buffer': text.encode()})
        w.page.wait_for_selector('#toast:has-text("That isn\'t a file from Pulse")')
    got.value.set_files({'name': 'a.json', 'mimeType': 'application/json',
                         'buffer': json.dumps(STORE.everything()).encode()})
    w.page.wait_for_selector('[data-act=restore]')
    w.page.click('[data-act=restorenot]')
    w.page.wait_for_selector('#restorefile')


def test_checked_off_lately(pulse, clock):
    repeats(CAT)
    seed(('call the office', day(0, 'd'), ['ask about **the** form']), ('later on', day(0, 'd')))
    w = pulse()
    for text in ('call the office', 'later on'):
        w.line(text).locator('.box').first.click()
    w.until("!document.querySelector('.ln.done')")
    w.saved()
    later(w, clock, 2)
    settings(w)
    found = w.page.locator('.checked .one')
    assert found.count() == 2 and 'later on' in found.nth(0).inner_text() and 'Wed 3/10 12:0' in found.nth(1).inner_text()
    found.nth(1).locator('button').click()
    w.saved()
    assert w.page.locator('.checked .one').count() == 1
    w.page.click('#setb')
    lines = w.lines('today')
    assert [0, 'call the office'] in lines and [1, 'ask about the form'] in lines and [0, 'later on'] not in lines
    # Undo of that checks it off again.
    settings(w)
    w.page.locator('.checked .one button').first.click()
    w.page.click('#toast button')
    w.page.click('#setb')
    w.saved()
    assert [0, 'later on'] not in w.lines('today') and dump(w)[0] == json.loads(json.dumps(server()[0]))
    w.key('Control+z')
    w.saved()
    assert [0, 'call the office'] not in w.lines('today') and 'call the office' not in [r[-1] for r in server()[0]]


# ---- phone, and nothing cut off

def test_repeats_on_the_phone(pulse):
    repeats(CAT)
    seed(('call the office', day(0, 'd')))
    w = pulse(size=PHONE)
    w.page.tap('.ln:has-text("call the office") .tx')
    w.page.tap('#keys [aria-label="Move or repeat"]')
    w.page.tap('#menu button:text-is("Weekdays")')
    w.saved()
    assert w.lines(on(1)) == [[0, 'feed the cat'], [1, 'wet food'], [1, 'clean the bowl'], [0, 'call the office']]
    w.page.tap('#setb')
    call = row(w, 'call the office')
    call.locator('[aria-label="Thu day"]').tap()
    call.locator('[aria-label="Sat morning"]').tap()
    w.saved()
    assert call.locator('.cell .on').all_inner_texts() == ['D', 'D', 'D', 'D', 'M']
    call.locator('.tx').tap()
    w.key('End')
    w.type(' back')
    assert w.page.locator('#keys [aria-label="Check off"]').is_hidden()
    w.page.tap('#keys [aria-label=Up]')
    w.page.tap('#keys [aria-label=Done]')
    w.saved()
    w.page.tap('#setb')
    assert w.lines(on(3))[0] == [0, 'call the office back']


@pytest.mark.parametrize('size', [PC, (1024, 1280), BIG, PHONE])          # 1024: half of a 2048 screen
def test_no_words_are_cut_off_in_settings(pulse, clock, size):
    long = 'a long line about the bins, the glass and the paper, and which of them goes out on which day of the month'
    repeats(CAT, WALK, (long, {'how': 'week2', 'starts': on(1), 'slots': [['e', '', [3]]]}, long),
            ('pay the rent', {'how': 'day', 'month_day': 31, 'month_part': 'm', 'ends': '2027-12-31'}),
            ('book club', {'how': 'nth', 'month_nth': -1, 'month_wd': 1, 'month_part': 'e'}), ('nothing', {'slots': []}),
            ('the longest dates', {'how': 'week2', 'starts': '2027-12-15', 'slots': [['e', '', [2]]]}))
    link = 'https://example.com/' + 'x' * 90
    seed((long, day(0, 'd'), [long]), (link, day(0, 'd')))
    w = pulse(size=size)
    for text in (long, link):
        w.line(text).locator('.box').first.click()
    w.until("!document.querySelector('.ln.done')")
    w.saved()
    settings(w)
    w.page.locator('.checked .one').first.wait_for()
    w.js("document.querySelectorAll('.rule button.fold').forEach(b => b.click())")
    assert 'Wed\xa012/29' in w.page.locator('.rule .next').all_inner_texts()[-1]
    for part in ('normal', 'small', 'large'):
        w.page.click(f'.others button:text-is("{part}")')
        assert cut_off(w.page) == [], part
    give(w, TEMPLATE)
    assert cut_off(w.page) == [] and w.page.locator('.found').count() == 1
