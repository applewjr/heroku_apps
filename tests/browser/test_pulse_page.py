"""Pulse's page (routes/pulse.py) in a real Chrome: typing and the rest of
what James does all day, then saving when things go wrong. The server's own
side is tests/test_pulse.py. Made-up lines only, the repo is public.
"""

import base64
import json
import os
import random
import re
import time

import pytest

import config
from functions import pulse_calendar, pulse_code, pulse_days, pulse_ops, pulse_store
from scheduled_tasks_pulse import pulse_email
from pulse_fakes import BACKLOG, ENDS, NOW, PARTS_BY_ENDS, PARTS_OF, TODAY, Device, day, random_op, under, waiting
from pulse_page import BIG, FIRST, PC, PHONE, STORE, cut_off, dump, paste, repeats, seed, server, texts
from test_pulse_calendar import Calendars, all_day, timed

SOME = [('water the plants', day(0, 'd')), ('call the office', day(0, 'd'), ['ask about the form', 'and the fee']),
        ('a third thing', day(0, 'd'))]


# ---- typing

def test_typing_like_a_document(pulse):
    seed(*SOME)
    w = pulse()
    w.edit('water the plants')
    w.key('Enter')
    w.type('buy cat litter')
    w.key('Enter', 'Tab')
    w.type('the big bag')
    w.key('Escape')
    assert w.lines('today')[:3] == [[0, 'water the plants'], [0, 'buy cat litter'], [1, 'the big bag']]
    w.edit('buy cat litter')
    w.key('Alt+ArrowUp', 'Escape')
    assert w.lines('today')[:3] == [[0, 'buy cat litter'], [1, 'the big bag'], [0, 'water the plants']]
    w.edit('the big bag')
    w.key('Shift+Tab', 'Escape')
    assert [0, 'the big bag'] in w.lines('today')
    w.edit('the big bag')
    w.key('Control+a', 'Delete', 'Backspace', 'Escape')
    assert 'the big bag' not in str(w.lines('today'))
    # Enter in the middle splits, at the start opens a line above, Backspace at the start joins.
    w.edit('water the plants')
    w.key(*['ArrowLeft'] * 7, 'Enter')
    w.key('Escape')
    assert w.lines('today')[1:3] == [[0, 'water the'], [0, 'plants']]
    w.edit('plants')
    w.key('Home', 'Backspace', 'Escape')
    w.edit('water the plants')
    w.key('Home', 'Enter')
    w.type('above it')
    w.key('Escape')
    assert w.lines('today')[:3] == [[0, 'buy cat litter'], [0, 'above it'], [0, 'water the plants']]
    w.edit('above it')
    w.key('Home', *['Shift+ArrowRight'] * 5, 'Control+b', 'Escape')
    assert w.line('above it').locator('b').inner_text() == 'above'
    w.edit('above it')
    w.key('ArrowDown')
    assert w.page.locator('.ln.ed .tx').inner_text() == 'water the plants'
    w.key('Escape')
    # Alt+Down past the end of a part goes into the next one.
    w.edit('a third thing')
    w.key('Alt+ArrowDown', 'Escape')
    w.saved()
    assert dump(w) == server()
    assert [r['part'] for r in STORE.everything()['lines'] if r['text'] == 'a third thing'] == ['e']


def test_checking_off_and_undo(pulse):
    seed(*SOME)
    w = pulse()
    w.line('call the office').locator('.box').first.click()
    assert 'done' in w.line('call the office').get_attribute('class')
    assert w.page.inner_text('#toast button') == 'Undo'
    w.until("!document.querySelector('.ln.done')")
    assert w.lines('today') == [[0, 'water the plants'], [0, 'a third thing']]
    w.key('Control+z')
    assert w.lines('today')[1:4] == [[0, 'call the office'], [1, 'ask about the form'], [1, 'and the fee']]
    assert w.page.locator('.ln.done').count() == 0
    # Clicking it again while it's struck puts it back too.
    w.line('a third thing').locator('.box').click()
    w.line('a third thing').locator('.box').click()
    assert w.page.locator('.ln.done').count() == 0
    w.key('Control+z')
    assert [0, 'a third thing'] not in w.lines('today')
    w.key('Control+z')
    w.edit('a third thing')
    w.key('Control+Enter')
    w.until("!document.querySelector('.ln.done')")
    w.saved()
    assert texts() == ['water the plants', 'call the office', 'ask about the form', 'and the fee']


def test_deleted_lines_can_be_put_back_later(pulse):
    seed(*SOME)
    w = pulse()
    before = dump(w)
    menu(w, 'call the office').get_by_text('Delete', exact=True).click()
    # Emptying a line deletes it too, with its words.
    w.edit('water the plants')
    w.key('Control+a', 'Delete', 'Escape')
    assert w.page.inner_text('#toast').startswith('Deleted')
    w.page.click('#toast button')
    assert w.lines('today')[0] == [0, 'water the plants']
    w.edit('water the plants')
    w.key('Control+a', 'Delete', 'Escape')
    w.saved()
    assert texts() == ['a third thing']
    other = pulse()                         # never had those lines
    other.page.click('#setb')
    for text in ('water the plants', 'call the office'):
        one = other.page.locator('.checked .one').filter(has_text=text)
        assert 'deleted' in one.inner_text()
        one.locator('button').click()
    other.saved()
    other.page.click('#setb')
    assert dump(other) == before


def test_a_line_from_another_device_is_not_checked_off_unseen(pulse):
    seed(*SOME)
    pc, phone = pulse(), pulse(size=PHONE)
    ids = {line['text']: line['id'] for line in STORE.everything()['lines']}
    no_answer(phone)
    phone.line('call the office').locator('.box').first.tap()
    head = STORE.head()
    STORE.save([Device('seed2').op('add', 'newline00000', text='and bring the letter', to=under(ids['call the office']), after=ids['and the fee'])],
               head.rev, head.list_id, NOW)
    phone.until("!document.querySelector('.ln.done')")
    answers_again(phone)
    phone.saved()
    pc.caught_up(STORE.head().rev)
    for w in (pc, phone):
        assert w.lines('today') == [[0, 'water the plants'], [0, 'call the office'], [1, 'and bring the letter'], [0, 'a third thing']]
        assert dump(w) == server()


def test_a_move_the_server_will_not_take_is_said(pulse):
    seed(*SOME)
    w = pulse()
    ids = {line['text']: line['id'] for line in STORE.everything()['lines']}
    no_answer(w)
    w.edit('a third thing')
    w.key('Tab', 'Escape')
    assert w.lines('today')[-1] == [1, 'a third thing']
    head = STORE.head()
    STORE.save([Device('seed2').op('remove', ids['call the office'])], head.rev, head.list_id, NOW)
    answers_again(w)
    w.page.wait_for_selector('#toast:has-text("a third thing couldn\'t be moved: the line it goes under is gone")')
    assert w.lines('today') == [[0, 'water the plants'], [0, 'a third thing']] and dump(w) == server()


def test_one_checked_while_another_leaves_gets_its_own_time(pulse):
    seed(*SOME)
    w = pulse()
    held = []                   # an answer just as the first one leaves would draw it anew, and that moment could be missed
    w.context.route('**/pulse/ops', held.append)
    left = w.js("""() => new Promise(done => {
        const box = n => document.querySelectorAll('.big .ln:not(.sub) .box')[n];
        Pulse.grace = 50; box(0).click();
        const never = setTimeout(() => done('nothing left'), 5000), look = setInterval(() => {
            if (!document.querySelector('.ln.bye')) return;
            clearInterval(look); clearTimeout(never); Pulse.grace = 5000; box(2).click();
            setTimeout(() => done([...document.querySelectorAll('.ln.done .tx')].map(x => x.textContent)), 400);
        }, 2);
    })""")
    assert left == ['a third thing'] and 'water the plants' not in [t for _, t in w.lines('today')]
    for route in held:
        route.continue_()


def test_checking_off_while_typing_in_another_line_keeps_both(pulse):
    seed(*SOME)
    w = pulse()
    w.edit('water the plants')
    w.type(' today')
    box = w.line('a third thing').locator('.box').bounding_box()
    w.page.mouse.move(box['x'] + 6, box['y'] + 8)
    w.page.mouse.down()
    w.page.wait_for_timeout(120)
    w.page.mouse.up()
    w.until("document.querySelector('.ln.done') && !document.querySelector('.ln.ed')")
    w.saved()
    assert 'water the plants today' in texts() and 'a third thing' not in texts()


def test_undo_leaves_words_alone_that_another_device_added_to(pulse):
    seed(*SOME)
    w, phone = pulse(), pulse(size=PHONE)
    w.edit('a third thing')
    w.type(' one')
    w.key('Escape')
    w.saved()
    phone.caught_up(STORE.head().rev)
    phone.edit('a third thing one')
    phone.type(' two')
    phone.key('Escape')
    phone.saved()
    w.caught_up(STORE.head().rev)
    w.key('Control+z')
    assert 'stays as it is' in w.page.inner_text('#toast')
    w.saved()
    assert 'a third thing one two' in texts()


def test_undo_never_opens_a_line_that_another_device_checked_off(pulse):
    seed(*SOME)
    w, phone = pulse(), pulse(size=PHONE)
    w.edit('a third thing')
    w.type(' one')
    w.key('Escape')
    w.saved()
    phone.caught_up(STORE.head().rev)
    phone.line('a third thing one').locator('.box').tap()
    phone.until("!document.querySelector('.ln.done')")
    phone.saved()
    w.caught_up(STORE.head().rev)
    w.key('Control+z')
    assert 'stays as it is' in w.page.inner_text('#toast')
    w.saved()
    assert [r['state'] for r in STORE.everything()['lines'] if r['text'].startswith('a third thing')] == ['done']


def spot(w, line, word):
    """The middle of a word on the screen, in the line that has these words."""
    return w.js("""([line, word]) => {
        const tx = [...document.querySelectorAll('.ln .tx')].find(x => x.textContent.includes(line)), walk = document.createTreeWalker(tx, NodeFilter.SHOW_TEXT);
        while (walk.nextNode()) {
            const at = walk.currentNode.data.indexOf(word), r = document.createRange(); if (at < 0) continue;
            r.setStart(walk.currentNode, at); r.setEnd(walk.currentNode, at + word.length); const b = r.getBoundingClientRect(); return [b.x + b.width / 2, b.y + b.height / 2];
        }
    }""", [line, word])


@pytest.mark.parametrize('text, line, word', [
    ('call **Kim** about the river house', 'about the river', 'river'), ('call **Kim** about the river house', 'about the river', 'Kim'),
    ('read [the article](https://example.com/a) before Friday', 'before Friday', 'before'), ('**1500 - all bold** and more', 'all bold', 'bold'),
    ('see https://example.com/abc then **0800 - early** end', 'then', 'early'), ('1000 - bread', 'bread', 'bread')])
def test_a_click_puts_the_caret_where_it_was(pulse, text, line, word):
    seed((text, day(0, 'd')))
    w = pulse()
    x, y = spot(w, line, word)
    w.page.mouse.click(x, y)
    w.page.wait_for_selector('.ln.ed')
    w.type('|')
    before, after = w.js("document.querySelector('.ln.ed .tx').textContent").split('|')
    assert before + after == text and text.index(word) < len(before) < text.index(word) + len(word)
    w.key('Backspace', 'Escape')
    w.page.wait_for_timeout(500)                        # or the next click counts as this one's second
    w.page.mouse.dblclick(*spot(w, line, word))
    assert w.js('String(getSelection())').strip() == word


def test_ctrl_z_takes_back_bold_and_the_typing_before_it(pulse):
    seed(*SOME)
    w = pulse()
    words = "document.querySelector('.ln.ed .tx').textContent"
    w.edit('a third thing')
    w.type(' now')
    w.key('Control+Shift+ArrowLeft', 'Control+b')
    assert w.js(words) == 'a third thing **now**'
    w.key('Control+z')
    assert w.js(words) == 'a third thing now'
    w.key('Control+z')                                  # all of it at once, not a letter
    assert w.js(words) == 'a third thing'
    w.key('Escape')
    w.saved()
    assert 'a third thing' in texts()


def test_copying_with_the_mouse_takes_the_words_only(pulse):
    seed(('from before', day(-1, 'd')), *SOME)
    w = pulse()
    (x, y), (x2, y2) = spot(w, 'call the office', 'call'), spot(w, 'from before', 'before')
    w.page.mouse.move(x - 12, y)                        # just before the first word
    w.page.mouse.down()
    w.page.mouse.move(x2 + 60, y2, steps=4)             # past the tag that says since when
    w.page.mouse.up()
    assert w.js('String(getSelection())').split() == 'call the office ask about the form and the fee a third thing from before'.split()


def test_one_line_pasted_with_its_line_break(pulse):
    seed(*SOME)
    w = pulse()
    w.edit('a third thing')
    w.type(' ')
    paste(w, '', 'from a cell\r\n')
    w.key('Escape')
    w.saved()
    assert 'a third thing from a cell' in texts()


def test_quick_add_lands_where_it_belongs(pulse):
    seed(('0900 - early', day(0, 'd')), ('1400 - late', day(0, 'd')), ('no time', day(0, 'd')))
    w = pulse()
    w.key('n')
    w.type('1300 - in between')
    w.key('Enter')
    w.type('just now')
    w.key('Enter')
    assert [t for _, t in w.lines('today')] == ['just now', '0900 - early', '1300 - in between', '1400 - late', 'no time']
    assert w.js('document.activeElement.id') == 'add'       # it stays open for the next one
    w.page.fill('#add', 'half typed')
    w.key('Escape')
    assert w.page.is_hidden('#qa')
    w.key('n')
    assert w.page.input_value('#add') == 'half typed'       # nothing typed is thrown away
    w.page.fill('#add', '')
    w.page.select_option('#where', day(3)['day'])
    w.add_box()
    w.page.fill('#add', '<img src=x onerror=alert(1)> **bold** https://example.com/a/b?c=1')
    w.key('Enter')
    assert w.page.locator('#root img').count() == 0
    assert w.page.locator("#root a[href='https://example.com/a/b?c=1']").count() == 1
    assert [r['part'] for r in STORE.everything()['lines'] if 'img' in r['text']] in ([], ['a'])


def test_ctrl_z_in_a_line_goes_on_to_the_last_step(pulse):
    seed(*SOME)
    w = pulse()
    first = w.lines('today')

    def caret():
        return w.js("(() => { const t = document.querySelector('.ln.ed .tx'), r = getSelection().getRangeAt(0).cloneRange(); if (!t) return null; r.setStart(t, 0); return [t.textContent, r.toString().length]; })()")

    w.edit('a third thing')
    w.type(' now')
    w.key('Tab')
    w.type(' or')
    w.key('Control+z')                                  # the typing since the Tab, then the Tab, then the typing before it
    assert w.lines('today')[-1] == [1, 'a third thing now']
    w.key('Control+z')
    assert w.lines('today')[-1] == [0, 'a third thing now'] and caret() == ['a third thing now', 17]
    w.key('Control+z')
    assert w.lines('today') == first and caret() == ['a third thing', 13]
    w.key(*['ArrowLeft'] * 5, 'Enter')                  # split it
    assert w.lines('today')[-2:] == [[0, 'a third'], [0, 'thing']]
    w.key('Control+z')
    assert w.lines('today') == first and caret() == ['a third thing', 7]
    w.key('Home', 'Backspace')                          # join it to the one above
    assert w.lines('today')[-1] == [1, 'and the fee a third thing']
    w.key('Control+z')
    assert w.lines('today') == first and caret() == ['a third thing', 0]
    w.key('Alt+ArrowUp', 'Control+z')
    assert w.lines('today') == first
    w.key('End', 'Enter', 'Control+z')                  # a new line, nothing in it yet
    assert w.lines('today') == first and caret() == ['a third thing', 13]
    w.key('Enter')
    w.type('x')
    w.key('Backspace', 'Control+z')                     # typed and taken out again: that's the browser's to bring back
    assert w.lines('today')[-1] == [0, 'x']
    w.key('Control+z', 'Control+z')
    assert w.lines('today') == first and caret() == ['a third thing', 13]
    w.key('Escape')
    w.saved()
    assert dump(w) == server()


def test_ctrl_z_in_the_empty_add_box(pulse):
    seed(*SOME)
    w = pulse()
    first = w.lines('today')
    w.key('n')
    w.type('one')
    w.key('Enter')
    assert len(w.lines('today')) == len(first) + 1
    w.saved()                                           # an answer in the middle of a word makes Chrome undo it in two steps
    w.type('two')
    w.key('Control+z')                                  # the box's own typing first
    assert w.page.input_value('#add') == '' and len(w.lines('today')) == len(first) + 1
    w.key('Control+z')
    assert w.lines('today') == first and w.js('document.activeElement.id') == 'add'


@pytest.mark.parametrize('size', [PC, PHONE])
def test_added_lines_stay_in_the_order_typed(pulse, size):
    seed(*SOME, ('1400 - late', day(0, 'd')))
    w = pulse(size=size)
    box = '#add2' if size == PHONE else '#add'
    if size == PC:
        w.key('n')

    def add(*lines):
        for line in lines:
            w.page.focus(box)
            w.type(line)
            w.key('Enter')

    add('one', '1500 - after that', 'two', 'three')     # noon on a weekday: 1500 is in the evening
    assert [t for _, t in w.lines('today')][:3] == ['one', 'two', 'three'] and w.lines('today')[-1] == [0, '1500 - after that']
    w.js("document.activeElement.blur()")               # done there: the next one goes on top again
    w.page.wait_for_timeout(80)
    if size == PC:
        w.key('n')
    add('newer')
    assert [t for _, t in w.lines('today')][:2] == ['newer', 'one']
    w.saved()
    assert dump(w) == server()


@pytest.mark.parametrize('size', [PC, PHONE])
def test_a_list_pasted_in_the_add_box(pulse, size):
    seed(*SOME)
    w = pulse(size=size)
    box = '#add2' if size == PHONE else '#add'
    if size == PC:
        w.key('n')

    def paste_in(text):
        w.js("""([box, text]) => { const d = new DataTransfer(); d.setData('text/plain', text); document.querySelector(box).focus();
            document.querySelector(box).dispatchEvent(new ClipboardEvent('paste', {clipboardData: d, bubbles: true, cancelable: true})); }""", [box, text])

    w.page.fill(box, 'half typed')
    w.page.select_option('#where2' if size == PHONE else '#where', day(2)['day'])
    paste_in('milk\n1100 - bake\nbread\n  - whole wheat\n  - rye\nbutter')
    assert w.lines(day(2)['day']) == [[0, 'milk'], [0, 'bread'], [1, 'whole wheat'], [1, 'rye'], [0, 'butter'], [0, '1100 - bake']]
    assert 'Pasted 6 lines' in w.page.inner_text('#toast') and w.page.input_value(box) == 'half typed'
    w.page.click('#toast button')
    assert w.lines(day(2)['day']) == []
    w.saved()
    assert dump(w) == server()


def test_the_phones_menu_is_about_the_line_typed_in(pulse):
    seed(*SOME)
    w = pulse(size=PHONE)
    w.line('and the fee').locator('.tx').tap()
    w.page.tap('#keys [aria-label="Move or repeat"]')
    assert w.page.locator('#menu b').first.inner_text().startswith('and the fee')
    assert 'Repeat' not in w.page.inner_text('#menu')   # it repeats along with the line it's under
    w.page.tap('#menu button:text-is("Delete")')
    assert w.lines('today')[-3:] == [[0, 'call the office'], [1, 'ask about the form'], [0, 'a third thing']]


def test_enter_in_another_day_moves_it(pulse):
    seed(*SOME)
    w = pulse()
    w.line('a third thing').hover()
    w.line('a third thing').locator('[data-act=menu]').click()
    w.page.fill('#menu input[type=date]', day(20)['day'])
    w.page.press('#menu input[type=date]', 'Enter')
    assert w.page.locator('#menu').count() == 0 and w.lines('later') == [[0, 'a third thing']]


def test_dropping_a_line_on_a_day_in_the_top_row(pulse):
    seed(*SOME, ('1000 - early', day(2, 'd')), ('1400 - late', day(2, 'd')), ('1200 - lunch', day(0, 'd')))
    w = pulse()

    def drag(text, to):
        row = w.line(text)
        row.hover()
        grip, there = row.locator('.grip').first.bounding_box(), w.page.locator(f'#strip [data-key="{to}"]').bounding_box()
        w.page.mouse.move(grip['x'] + 4, grip['y'] + 8)
        w.page.mouse.down()
        w.page.mouse.move(there['x'] + 10, there['y'] + 10, steps=5)
        lit = w.page.locator('#strip .lit').count()
        assert w.page.locator(f'#strip [data-key="{to}"]').bounding_box() == there
        w.page.mouse.up()
        assert w.page.locator('#strip .lit').count() == 0
        return lit

    assert drag('1200 - lunch', day(2)['day']) == 1
    assert [t for _, t in w.lines(day(2)['day'])] == ['1000 - early', '1200 - lunch', '1400 - late']
    assert 'Moved to Fri 12' in w.page.inner_text('#toast')
    w.page.click('#toast button')
    before = w.lines('today')
    assert drag('call the office', day(0)['day']) == 0 and w.lines('today') == before       # it's on that day
    assert drag('and the fee', day(1)['day']) == 1
    assert w.lines(day(1)['day']) == [[0, 'and the fee']]
    w.saved()
    assert dump(w) == server()


@pytest.mark.parametrize('size', [PC, PHONE])
def test_search_finds_notes(pulse, size):
    seed(*SOME, notes='Dentist 555-0100\n\nGift list\n\t\u2022 Alex: headphones\n\t\u2022 Mom: photo book\n' + 'more\n' * 80 + 'the very last thing')
    w = pulse(size=size)
    if size == PHONE:
        assert w.page.is_hidden('#find')
        w.page.tap('#findb')
        assert w.js('document.activeElement.id') == 'find' and cut_off(w.page) == []
    else:
        w.key('/')
    w.type('alex head')
    assert w.page.locator('.hits button').count() == 1
    assert w.page.inner_text('.hits').split('\n')[0] == 'Alex: headphones' and 'under Gift list' in w.page.inner_text('.hits') and 'Notes' in w.page.inner_text('.hits')
    w.page.fill('#find', 'very last')
    (w.page.tap if size == PHONE else w.page.click)('.hits button')
    w.until("""() => { const x = document.querySelector('.nv > .hit'); if (!x) return false; const b = x.getBoundingClientRect(); return x.textContent === 'the very last thing' && b.top > 0 && b.bottom < innerHeight; }""")
    w.until("!document.querySelector('.nv > .hit')")
    if size == PHONE:
        assert w.page.is_hidden('#find')
        w.page.tap('#findb')
        w.type('office')
        w.page.tap('.hits button')
        w.until("document.querySelector('.ln.hit')")
        w.page.tap('#findb')
        w.page.tap('#findx')
        assert w.page.is_hidden('#find') and w.page.is_visible('#strip')


def test_a_time_after_midnight_belongs_to_the_evening_before(pulse):
    w = pulse()
    assert w.js("some => some.map(([day, time]) => Pulse.partAt(day, time))",
                [[f'2027-01-{n:02}', time] for n, time, _ in PARTS_OF]) == [part for _, _, part in PARTS_OF]
    assert w.js("([some, ends]) => some.map(([day, time]) => Pulse.partAt(day, time, ends))",
                [[[f'2027-01-{n:02}', time] for n, time, _ in PARTS_BY_ENDS], ENDS]) == [part for _, _, part in PARTS_BY_ENDS]
    seed(('2300 - dishes', day(0, 'e')), ('tomorrow one', day(1, 'd')))
    w.caught_up(STORE.head().rev)
    w.add_box()
    w.page.fill('#add', '0030 - moon')
    w.key('Enter')
    w.page.select_option('#where', day(1)['day'])
    w.page.fill('#add', '0100 - stars')
    w.key('Enter')
    assert 'Added at the end of Wed 10, which lasts until 0300' in w.page.inner_text('#toast')
    assert w.lines('today') == [[0, '2300 - dishes'], [0, '0030 - moon'], [0, '0100 - stars']]
    assert w.lines(day(1)['day']) == [[0, 'tomorrow one']]
    w.saved()
    assert dump(w) == server()


def test_words_in_the_add_box_are_kept(pulse):
    w = pulse()
    w.key('N')                              # with Caps Lock on
    w.type('half a thought')
    w.page.select_option('#where', 'backlog')
    w.page.reload()
    w.page.wait_for_selector('#qa:visible')
    assert w.page.input_value('#add') == 'half a thought' and w.page.input_value('#where') == 'backlog'
    other = w.open()
    other.wait_for_selector('#qa:visible')
    w.page.click('#setb')
    w.page.click('[data-act=signout]')
    w.page.wait_for_selector('#toast:has-text("There are words in the add box")')
    w.page.focus('#add')
    w.key('Enter')
    assert w.lines('backlog') == [[0, 'half a thought']]
    w.until("!document.getElementById('add').value", page=other)        # so it isn't added there again
    w.saved()
    w.page.reload()
    w.page.wait_for_selector('#root .panel')
    assert w.page.input_value('#add') == '' and texts() == ['half a thought']


@pytest.mark.parametrize('mine', [True, False])
def test_leaving_asks_only_where_words_would_be_lost(pulse, mine):
    w, asked = pulse(mine=mine), []
    w.page.on('dialog', lambda d: (asked.append(d.type), d.accept()))
    w.page.click('#setb')
    w.page.click('#setb')
    w.page.reload()
    w.page.wait_for_selector('#root .panel')
    assert asked == []
    w.add_box()
    w.type('not added yet')
    w.page.reload()
    assert asked == ([] if mine else ['beforeunload'])


def no_room_for(w, key):
    """The browser's storage is full for this key and has room for the rest. None: for all."""
    w.js("""key => {
        const real = window.setReal = window.setReal || Storage.prototype.setItem;
        Storage.prototype.setItem = function (k, v) {
            if (k === 'pulse:' + key) throw new DOMException('no room', 'QuotaExceededError');
            return real.call(this, k, v);
        };
    }""", key)


def test_refused_words_the_browser_could_not_keep_are_not_lost_on_leaving(pulse):
    seed(*SOME)
    w, asked = pulse(), []
    w.page.on('dialog', lambda d: (asked.append(d.type), d.dismiss()))
    no_room_for(w, 'refused')
    w.edit('water the plants')
    w.page.keyboard.insert_text(' ' + 'z' * 4100)
    w.key('Escape')
    w.page.wait_for_selector('.refused')
    w.line('a third thing').locator('.box').click()
    w.until("!document.querySelector('.ln.done') && !Pulse.waiting().length")
    w.js("Pulse.write('size', 'normal')")                   # there was room for that
    assert w.js("Pulse.full") is False and w.js("localStorage.getItem('pulse:refused')") is None
    # Another tab with refused words of its own doesn't push them out either.
    w.js("""() => { const more = JSON.stringify([{id: 'other', line: 'x', text: 'from the other tab', why: 'made up'}]);
        setReal.call(localStorage, 'pulse:refused', more);
        dispatchEvent(new StorageEvent('storage', {key: 'pulse:refused', newValue: more, storageArea: localStorage})); }""")
    assert w.page.locator('.refused .words').count() == 2
    w.js("setTimeout(() => location.reload())")             # Playwright's own reload would wait for it
    w.until("Pulse.refused().length === 2")
    deadline = time.monotonic() + 5
    while not asked and time.monotonic() < deadline:
        w.page.wait_for_timeout(50)
    assert asked == ['beforeunload'] and w.page.locator('.refused .words').count() == 2      # he stayed
    # The next save tries again, now that there is room.
    no_room_for(w, None)
    w.line('call the office').locator('.box').first.click()
    w.until("(localStorage.getItem('pulse:refused') || '').includes('zzz')")
    w.page.reload()
    w.page.wait_for_selector('.refused')
    assert asked == ['beforeunload'] and 'z' * 4100 in w.page.inner_text('#root') and 'from the other tab' in w.page.inner_text('#root')


def test_a_new_version_waits_for_a_draft_the_browser_could_not_keep(pulse, monkeypatch):
    w, asked = pulse(), []
    w.page.on('dialog', lambda d: (asked.append(d.type), d.accept()))
    no_room_for(w, 'draft')
    w.add_box()
    w.type('half a thought')
    w.page.click('.big .dayh .ct')                          # no longer in the box
    w.js("Pulse.write('size', 'normal')")                   # and something else did fit
    import routes.pulse as rt
    monkeypatch.setattr(rt, 'VERSION', 'newer')
    w.js('Pulse.sync()')
    w.until('Pulse.newVersion')
    w.page.wait_for_timeout(3300)                           # it looks every 3 seconds
    assert w.page.input_value('#add') == 'half a thought' and w.js('document.documentElement.dataset.version') != 'newer'
    no_room_for(w, None)
    w.page.focus('#add')
    w.key('End')
    w.type('s')
    w.page.click('.big .dayh .ct')
    w.until("document.documentElement.dataset.version === 'newer'")
    w.page.wait_for_selector('#qa:visible')
    assert w.page.input_value('#add') == 'half a thoughts' and asked == []


def test_search_goes_to_the_line(pulse):
    seed(*SOME, ('friday', day(2, 'd'), ['buy gloves']), ('someday soon', BACKLOG), ('far off', day(20, 'd')))
    repeats(('feed the cat', {'slots': [['m', '', [0, 1, 2, 3, 4, 5, 6]]]}))
    w = pulse()
    w.line('friday').locator('.fold').first.click()
    w.key('/')
    w.type('glove')
    assert w.page.locator('.hits button').count() == 1
    assert 'under friday' in w.page.inner_text('.hits') and 'Fri 12' in w.page.inner_text('.hits')
    w.key('Enter')
    w.until("document.querySelector('.ln.hit')")        # opened what it was folded into
    assert w.page.locator('.ln.hit .tx').inner_text() == 'buy gloves' and w.page.is_hidden('#hits')
    w.until("!document.querySelector('.ln.hit')")
    w.key('/')
    w.type('cat')                                       # on every day, and listed once
    assert w.page.locator('.hits button').count() == 1
    w.key('Escape')
    assert w.page.input_value('#find') == '' and w.page.is_hidden('#hits')
    w.page.click('#setb')                               # from Settings too, with the mouse
    w.page.click('#find')
    w.type('soon someday')
    w.page.click('.hits button')
    assert w.page.locator('.set').count() == 0 and w.page.locator('.ln.hit .tx').inner_text() == 'someday soon'
    w.key('/')
    w.type('nothing says this')
    assert 'No open line or note says that' in w.page.inner_text('.hits')
    w.page.fill('#find', 'far off')                     # past Later's reach it would still be found
    assert w.page.locator('.hits button').count() == 1


def test_search_leaves_out_what_was_just_checked_off(pulse):
    seed(*SOME)
    repeats(('feed the cat', {'slots': [['m', '', [0, 1, 2, 3, 4, 5, 6]]]}))
    w = pulse()
    w.js('Pulse.grace = 60000')                         # it stays on the page, struck out
    w.line('feed the cat').locator('.box').click()
    w.line('water the plants').locator('.box').click()
    w.key('/')
    w.type('cat')
    assert w.page.locator('.hits .where').all_inner_texts() == ['Thu 11']      # tomorrow's, which is open
    w.page.fill('#find', 'water')
    assert w.page.locator('.hits button').count() == 0


def test_the_days_along_the_top(pulse, clock):
    seed(*SOME, ('a week out', day(7, 'd')), ('past that', day(8, 'd')))
    w = pulse()
    strip = "[...document.querySelectorAll('#strip > *')].map(x => x.textContent)"
    assert w.js(strip) == ['MAR', 'Wed10', 'Thu11', 'Fri12', 'Sat13', 'Sun14', 'Mon15', 'Tue16', 'Wed17']
    assert w.lines(day(7)['day']) == [[0, 'a week out']] and w.lines('later') == [[0, 'past that']]
    # The line under a day goes straight to the one clicked, the last one too.
    w.page.click(f'#strip [data-key="{day(7)["day"]}"]')
    assert w.page.locator('#strip .at').get_attribute('data-key') == day(7)['day']
    clock.days_on(21)
    w.js('Pulse.sync()')
    w.until('day => Pulse.today() === day', day(21)['day'])
    w.js('Pulse.changed()')
    assert w.js(strip)[:4] == ['MAR', 'Wed31', 'APR', 'Thu1']
    assert w.page.locator('#strip .at').count() == 1    # the day clicked is gone, the line isn't
    assert cut_off(w.page) == []


def test_the_top_row_names_the_day_in_view(pulse):
    seed(*SOME, *[(f'line {n} of day {d}', day(d, 'd'), ['one', 'two']) for d in range(1, 8) for n in range(4)])
    w = pulse()

    def named():
        w.page.wait_for_timeout(300)                    # it rolls for 0.2 seconds
        return w.js("[...document.querySelectorAll('.tophead')].filter(x => getComputedStyle(x).visibility === 'visible').map(x => x.querySelector('.nm').textContent)")

    assert named() == ['Wednesday 10']
    for n, name in ((1, 'Thursday 11'), (7, 'Wednesday 17'), (2, 'Friday 12')):
        w.page.click(f'#strip [data-key="{day(n)["day"]}"]')
        assert named() == [name]
    # Folding from there: the list stays at that day.
    w.page.click('.seen > .tophead .nm')
    assert named() == ['Friday 12'] and w.lines(day(2)['day']) == []
    w.page.click('.seen > .tophead .nm')
    assert named() == ['Friday 12'] and len(w.lines(day(2)['day'])) == 12
    w.js("document.querySelector('.col.days').scrollTop = 0")
    assert named() == ['Wednesday 10']


def quick_minutes(w):
    """The page looks for a new day every 30 seconds. From here on it's every 0.3."""
    w.context.add_init_script('const every = setInterval; window.setInterval = (f, ms) => every(f, ms === 30000 ? 300 : ms)')
    w.page.reload()
    w.page.wait_for_selector('#root .panel')


def test_a_new_day_brings_the_list_and_the_top_row_to_today(pulse, clock):
    seed(*SOME, *[(f'line {n} of day {d}', day(d, 'd'), ['one', 'two']) for d in range(1, 8) for n in range(4)])
    w = pulse()
    quick_minutes(w)
    w.page.click(f'#strip [data-key="{day(3)["day"]}"]')
    w.until("document.querySelector('.col.days').scrollTop > 100")
    clock.days_on(1)
    w.js('Pulse.sync()')
    w.until("""day => Pulse.today() === day && document.querySelector('.col.days').scrollTop === 0
        && document.querySelector('.panel.seen').dataset.day === day && document.querySelector('#strip .at').dataset.key === day""", day(1)['day'])


def test_a_change_from_elsewhere_leaves_the_list_where_it_is(pulse):
    seed(*SOME, *[(f'line {n} of day {d}', day(d, 'mde'[n % 3]), ['one', 'two']) for d in range(8) for n in range(6)])
    w = pulse()
    assert w.js("""() => {
        const c = document.querySelector('.col.days'), jumps = [];
        for (let y = 1; y < 1800; y += 7) { c.scrollTop = y; const at = c.scrollTop; Pulse.changed(); if (Math.abs(c.scrollTop - at) > 1) jumps.push([at, c.scrollTop]); }
        return jumps;
    }""") == []


@pytest.mark.parametrize('late', [0, 60, 250])          # ms: at the start of the glide, or in the middle of it
def test_a_day_picked_while_a_line_is_being_saved(pulse, late):
    seed(*SOME, *[(f'line {n} of day {d}', day(d, 'd'), ['one', 'two']) for d in range(1, 8) for n in range(4)])
    w = pulse()

    def hold(route):
        answer = route.fetch()
        time.sleep(late / 1000)
        route.fulfill(response=answer)
    w.context.route('**/pulse/ops', hold)
    w.edit('water the plants')
    w.type(' now')
    w.page.click(f'#strip [data-key="{day(3)["day"]}"]')
    w.until("""day => { const top = x => x.getBoundingClientRect().top; return Math.abs(top(document.getElementById('d' + day)) - top(document.querySelector('.col.days'))) < 40; }""", day(3)['day'])
    w.saved()


def test_a_long_holiday_leaves_the_days_along_the_top_alone(pulse):
    seed(*SOME)
    w = pulse()
    w.js("""day => { Pulse.base().holidays = { [day]: "Columbus Day / Indigenous Peoples' Day" }; Pulse.changed(); document.querySelector('.practice').remove(); }""", TODAY.isoformat())
    for width in (1024, 1100, 1280, 1366, 1500, 1720):
        w.resize(width)
        w.until("""() => { const top = document.querySelector('.seen > .tophead'), right = Math.max(...[...top.children].map(x => x.getBoundingClientRect().right));
            return top.querySelector('.hol').offsetHeight <= 44 && right < document.querySelector('#strip').getBoundingClientRect().left; }""")
    assert w.page.inner_text('.seen > .tophead').split()[:3] == ['Wednesday', '10', 'March']       # what went at the narrow ones is back


def test_a_full_line_has_no_empty_row_for_its_buttons(pulse):
    seed(('a line that goes on and on until it fills the row ' * 2 + 'and stops', day(0, 'd'), ['one']), ('the next', day(0, 'd')))
    w = pulse()
    low = 0
    for width in range(1000, 1400, 20):
        w.page.mouse.move(2, 2)
        w.resize(width)
        ln = w.page.locator('.ln').first
        rows = ln.evaluate("""x => { const r = document.createRange(); r.selectNodeContents(x.querySelector('.tx'));
            const end = Math.max(x.querySelector('.body > .fold').getBoundingClientRect().bottom, ...[...r.getClientRects()].map(b => b.bottom)); return x.getBoundingClientRect().bottom - end; }""")
        assert rows < 5, width
        tall = ln.bounding_box()['height']
        ln.locator('.tx').hover(position={'x': 20, 'y': 5})
        assert ln.bounding_box()['height'] == tall      # they come in without moving anything
        low += ln.locator('.tools.low').count()
        for button in ('.fold', '[data-act=send]', '[data-act=menu]'):      # nothing lies over them, and none is outside the column
            assert ln.locator(f'.body {button}').evaluate("x => { const b = x.getBoundingClientRect(); return x.contains(document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2)); }"), (width, button)
        assert w.js("[...document.querySelectorAll('.col')].every(c => c.scrollWidth <= c.clientWidth)")
        if ln.locator('.tools.low').count():            # drawing the page again leaves them there
            w.js('Pulse.draw()')
            w.until("document.querySelector('.ln .tools.low')")
    assert low                                          # at some of these widths there was no room


def test_the_columns_can_be_dragged(pulse):
    seed(*SOME, notes='some notes')
    w = pulse()

    def widths():
        return w.js("[...document.querySelectorAll('.wrap > .col')].map(x => Math.round(x.getBoundingClientRect().width))")

    def drag(by):
        bar = w.page.locator('.split').bounding_box()
        w.page.mouse.move(bar['x'] + 4, 400)
        w.page.mouse.down()
        w.page.mouse.move(bar['x'] + 4 + by, 400, steps=4)
        w.page.mouse.up()

    first = widths()
    drag(-150)
    assert abs(widths()[0] - (first[0] - 150)) <= 2
    kept = widths()
    w.page.reload()
    w.page.wait_for_selector('#root .panel')
    assert widths() == kept
    for by in (-2000, 2000):                            # neither can be dragged away
        drag(by)
        assert min(widths()) >= 240 and cut_off(w.page) == []
    widest = widths()[0]
    w.page.locator('.split').press('ArrowLeft')
    assert widths()[0] < widest
    w.page.dblclick('.split')
    assert widths() == first


def test_the_crystal_turns_only_while_someone_is_there(pulse):
    w = pulse()

    gem = "document.getElementById('gem').toDataURL()"

    def turns():
        w.until(f'before => {gem} !== before', w.js(gem))

    w.page.mouse.move(300, 300)
    turns()
    w.js("() => { const now = performance.now.bind(performance); performance.now = () => now() + 31000; }")
    w.page.wait_for_timeout(400)
    before = w.js(gem)
    w.page.wait_for_timeout(350)
    assert w.js(gem) == before                          # nothing for 30 seconds: it costs a tenth of a processor core otherwise
    w.page.mouse.move(320, 320)
    turns()


def test_pasting_a_list_from_a_google_doc(pulse):
    seed(('here', BACKLOG))
    w = pulse()
    w.edit('here')
    w.key('Control+a', 'Delete')
    paste(w, '<b style="font-weight:normal"><ul><li aria-level="1" dir="ltr"><p><span style="font-weight:400">Thursday</span></p></li>'
             '<ul><li aria-level="2"><p><span style="font-weight:400">Pay the </span><span style="font-weight:700">big</span>'
             '<span style="font-weight:400"> bill</span></p></li><ul><li aria-level="3"><p><a href="https://example.com/pay">'
             '<span>pay here</span></a></p></li></ul></ul><li aria-level="1"><p><span>Friday</span></p></li></ul></b>')
    assert w.lines('backlog') == [[0, 'Thursday'], [1, 'Pay the big bill'], [2, 'pay here'], [0, 'Friday']]
    w.saved()
    assert set(texts()) == {'Thursday', 'Pay the **big** bill', '[pay here](https://example.com/pay)', 'Friday'}
    w.key('Control+z')
    assert w.lines('backlog') == []
    w.page.click('#backlog .dayh [data-act=newline]')
    paste(w, '', 'one\n  - two\n    - three\nfour')
    assert w.lines('backlog')[:4] == [[0, 'one'], [1, 'two'], [2, 'three'], [0, 'four']]


def test_dragging_a_line_to_another_day(pulse):
    seed(*SOME, ('friday one', day(2, 'd')), ('friday two', day(2, 'd')))
    w = pulse()
    row, to = w.line('call the office'), w.line('friday two').bounding_box()
    row.hover()
    grip = row.locator('.grip').first.bounding_box()
    w.page.mouse.move(grip['x'] + 4, grip['y'] + 8)
    w.page.mouse.down()
    w.page.mouse.move(to['x'] + 60, to['y'] + 3, steps=5)
    w.page.mouse.up()
    assert w.lines(day(2)['day']) == [[0, 'friday one'], [0, 'call the office'], [1, 'ask about the form'], [1, 'and the fee'], [0, 'friday two']]
    w.key('Control+z')
    assert w.lines('today')[1] == [0, 'call the office']


@pytest.mark.parametrize('onto', ['call the office', 'and the fee'])
def test_a_line_dropped_on_itself_or_a_line_under_it_stays(pulse, onto):
    seed(*SOME, ('the last one', day(0, 'e')))
    w = pulse()
    before, row, to = w.lines('today'), w.line('call the office'), w.line(onto).bounding_box()
    row.hover()
    grip = row.locator('.grip').first.bounding_box()
    w.page.mouse.move(grip['x'] + 4, grip['y'] + 8)
    w.page.mouse.down()
    w.page.mouse.move(to['x'] + 60, to['y'] + to['height'] - 3, steps=5)
    assert w.page.locator('.drop').is_hidden()          # no bar: there's nowhere to go
    w.page.mouse.up()
    assert w.lines('today') == before and w.js('Pulse.waiting().length') == 0


@pytest.mark.parametrize('how', ['Escape', 'pointercancel'])
def test_a_drag_that_is_broken_off_moves_nothing(pulse, how):
    seed(*SOME)
    w = pulse()
    before, to = dump(w), w.line('a third thing').bounding_box()
    w.line('water the plants').hover()
    grip = w.line('water the plants').locator('.grip').first.bounding_box()
    w.page.mouse.move(grip['x'] + 4, grip['y'] + 8)
    w.page.mouse.down()
    w.page.mouse.move(to['x'] + 60, to['y'] + to['height'] - 2, steps=5)
    assert w.page.locator('.ghost').count() == 1
    if how == 'Escape':
        w.key('Escape')
    else:
        w.js("dispatchEvent(new PointerEvent('pointercancel'))")
    assert w.page.locator('.ghost, .dragging').count() == 0
    w.page.mouse.up()
    assert dump(w) == before == server()


def test_backspace_never_joins_a_line_into_another_day(pulse):
    seed(('today', day(0, 'd')), ('first of friday', day(2, 'd')), ('second', day(2, 'd')))
    w = pulse()
    w.edit('first of friday')
    w.key('Home', 'Backspace')
    assert w.lines('today') == [[0, 'today']] and w.lines(day(2)['day'])[0] == [0, 'first of friday']
    w.key('Escape')
    w.edit('second')
    w.key('Home', 'Backspace', 'Escape')
    assert w.lines(day(2)['day']) == [[0, 'first of friday second']]


def test_where_a_link_ends(pulse):
    seed(('see https://example.com/a_(b), or (https://example.com/c). [this](https://example.com/d_(e)/f) too', day(0, 'd')),
         notes='go to https://example.com/n.')
    w = pulse()
    assert w.js("[...document.querySelectorAll('#root .tx a, #root .nv a')].map(a => [a.getAttribute('href'), a.textContent])") == [
        ['https://example.com/a_(b)', 'https://example.com/a_(b)'], ['https://example.com/c', 'https://example.com/c'],
        ['https://example.com/d_(e)/f', 'this'], ['https://example.com/n', 'https://example.com/n']]
    assert w.lines('today') == [[0, 'see https://example.com/a_(b), or (https://example.com/c). this too']]
    assert w.page.inner_text('.nv').strip() == 'go to https://example.com/n.'


def test_a_line_put_under_the_dragged_one_meanwhile_takes_no_drop(pulse):
    seed(*SOME)
    w, moves = pulse(), []
    ids = {line['text']: line['id'] for line in STORE.everything()['lines']}
    row, to = w.line('water the plants'), w.line('a third thing').bounding_box()
    row.hover()
    grip = row.locator('.grip').first.bounding_box()
    w.page.mouse.move(grip['x'] + 4, grip['y'] + 8)
    w.page.mouse.down()
    w.page.mouse.move(to['x'] + 60, to['y'] + 3, steps=5)
    # Another device puts the line it's over under the dragged one, mid-drag.
    head = STORE.head()
    STORE.save([Device('phone').op('move', ids['a third thing'], to=under(ids['water the plants']), after=None)],
               head.rev, head.list_id, NOW)
    w.caught_up(STORE.head().rev)
    w.page.on('request', lambda r: moves.append(r.post_data) if '"kind":"move"' in (r.post_data or '') else None)
    w.page.mouse.up()
    w.saved()
    assert moves == [] and w.lines('today')[:2] == [[0, 'water the plants'], [1, 'a third thing']]
    assert dump(w) == server()


def test_plus_puts_the_line_on_top_of_its_part(pulse):
    seed(*SOME, ('one more', day(0, 'e')), ('someday', BACKLOG))
    w = pulse()
    part = w.lines('today')
    w.page.locator('.big .part[data-p=e] [data-act=newline]').click()
    w.type('first of all')
    w.key('Escape')
    evening = [r['text'] for r in sorted((r for r in w.js('Object.values(Pulse.book().rows)') if r['part'] == 'e' and r['day'] == TODAY.isoformat()),
                                         key=lambda r: r['pos'])]
    assert evening[0] == 'first of all' and len(evening) > 1 and len(w.lines('today')) == len(part) + 1
    w.page.click('#backlog .dayh [data-act=newline]')
    w.type('before it')
    w.key('Escape')
    assert w.lines('backlog') == [[0, 'before it'], [0, 'someday']]
    w.saved()
    assert dump(w) == server()


PARTS_SHOWN = """day => [...document.querySelectorAll('#d' + CSS.escape(day) + ' > .part')].map(p => p.firstChild.data)"""


def test_a_part_of_the_day_is_there_until_its_time_is_over(pulse, clock):
    seed(('one more', day(0, 'e')))
    w = pulse()                                 # noon on a Wednesday
    assert w.js(PARTS_SHOWN, day(0)['day']) == ['WORK', 'EVE']
    assert w.js(PARTS_SHOWN, day(2)['day']) == ['MORN', 'WORK', 'EVE'] and w.js(PARTS_SHOWN, day(3)['day']) == ['MORN', 'DAY', 'EVE']
    w.page.locator(f'.part[data-day="{day(3)["day"]}"][data-p=m] [data-act=newline]').click()
    w.type('early on Saturday')
    w.key('Escape')
    w.saved()
    assert [(r['day'], r['part']) for r in STORE.everything()['lines'] if r['text'] == 'early on Saturday'] == [(day(3)['day'], 'm')]
    clock.days_on(0, 16)
    w.js('Pulse.sync()')
    w.until("Pulse.clock() >= '1600'")
    w.js('Pulse.draw()')
    assert w.js(PARTS_SHOWN, day(0)['day']) == ['EVE']


@pytest.mark.parametrize('size', [PC, PHONE])
def test_james_sets_when_a_part_of_the_day_ends(pulse, size):
    seed(('no time', day(0, 'd')), ('1400 - before it', day(0, 'd')), ('1445 - goes along', day(0, 'd')),
         ('1450 - on another day too', day(2, 'd')), ('1500 - tea', day(0, 'e')), ('1455 - put there by hand', day(0, 'm')))
    repeats(('1440 - a repeat stays', {'how': 'week', 'slots': [['d', '', [2]]]}))
    w, other = pulse(size=size), pulse()

    def in_order():
        return [(r[2], r[3], r[-1]) for r in sorted(dump(w)[0], key=lambda r: (r[2] or '', r[3] or '', r[5]))]

    before = in_order()
    w.page.click('#setb')
    box = w.page.locator('[data-end=week_d]')

    def end(time):
        box.fill(time)
        box.press('Tab')
        return w.page.inner_text('#toast')

    assert 'four digits' in end('25') and box.input_value() == '1500'
    assert 'MORN has to end' in end('0500') and box.input_value() == '1500'
    assert end('14:30').startswith('Mon to Fri: WORK ends at 1430. 2 lines with a time went along')
    assert box.input_value() == '1430' and w.js('document.activeElement.dataset.end') == 'weekend_m'       # Tab went on
    assert cut_off(w.page) == []
    w.saved()

    def part_of():
        return {r['text']: r['part'] for r in STORE.everything()['lines'] if r['place'] == 'day' and r['day'] <= day(2)['day']}

    assert part_of() == {'no time': 'd', '1400 - before it': 'd', '1445 - goes along': 'e', '1450 - on another day too': 'e',
                         '1500 - tea': 'e', '1455 - put there by hand': 'm', '1440 - a repeat stays': 'd'}
    other.caught_up(STORE.head().rev)
    assert dump(other) == dump(w) == server() and other.js('Pulse.book().ends.week_d') == '1430'
    # A new one goes by it, on the other device as well.
    other.add_box()
    other.page.fill('#add', '1435 - new')
    other.key('Enter')
    other.saved()
    assert part_of()['1435 - new'] == 'e'
    other.js('Pulse.undo()')
    other.saved()
    # One Undo takes it all back, each line to where it was.
    w.caught_up(STORE.head().rev)
    w.js('Pulse.undo()')
    w.saved()
    assert dump(w) == server() and in_order() == before and w.page.input_value('[data-end=week_d]') == '1500'


def test_a_device_that_was_on_an_older_pulse_gets_what_that_one_did_not_know(pulse):
    """It let them pass, and counted the change as one it had."""
    w, other = pulse(), pulse()
    other.js("Pulse.setEnd('week_d', '1430')")
    other.js("Pulse.op({kind: 'tab', tab: 'tablinks', name: 'Links'}); Pulse.op({kind: 'notes', tab: 'tablinks', text: 'a link'})")
    other.saved()
    w.caught_up(STORE.head().rev)
    for new in (['ends'], ['tabs', 'pads']):
        w.js("new_ => { const kept = Object.assign({}, Pulse.base()); new_.forEach(k => delete kept[k]); Pulse.write('base', kept); }", new)
        w.page.reload()
        w.page.wait_for_selector('#root .panel')
        w.until("Pulse.book().ends.week_d === '1430' && Pulse.padOf(Pulse.book(), 'tablinks').text === 'a link' && Pulse.tabsOf(Pulse.book()).length === 2")


def test_undo_stays_longer_for_what_is_not_checked_off(pulse):
    seed(*SOME)
    w = pulse()
    w.js('Pulse.grace = 100, Pulse.stay = 60000')
    w.line('water the plants').locator('.box').click()
    w.until("!document.querySelector('.ln.done, #toast')")
    w.line('a third thing').hover()
    w.line('a third thing').locator('[title="Move or repeat"]').click()
    w.page.locator('#menu').get_by_text('Delete').click()
    w.page.wait_for_timeout(400)
    w.page.locator('#toast button').click()
    assert 'a third thing' in [t for _, t in w.lines('today')]


def test_an_empty_line_goes_away_when_it_is_dragged_or_gets_a_menu(pulse):
    seed(*SOME)
    w = pulse()
    w.page.locator('.big .part.now [data-act=newline]').click()
    w.page.wait_for_selector('.ln.ed')
    w.page.locator('.ln.ed').hover()
    at = w.page.locator('.ln.ed .grip').bounding_box()
    w.page.mouse.move(at['x'] + 4, at['y'] + 8)
    w.page.mouse.down()
    w.page.mouse.move(at['x'] + 40, at['y'] + 60, steps=3)
    w.page.mouse.up()
    w.until("!document.querySelector('.ln.ed')")
    assert len(w.lines('today')) == 5 and w.page.locator('.ghost, .dragging').count() == 0
    w.add_box()
    w.page.fill('#add', 'and the page still works')
    w.key('Enter')
    assert 'and the page still works' in [t for _, t in w.lines('today')]
    w.saved()
    # On the phone the menu is a button over the keyboard.
    phone = pulse(size=PHONE)
    phone.edit('a third thing')
    phone.key('Control+a', 'Delete')
    phone.page.click('#keys [title="Move or repeat"]')
    phone.until("!document.querySelector('.ln.ed')")
    phone.saved()
    assert phone.page.locator('#menu').count() == 0 and 'a third thing' not in texts()


def test_picking_several_lines(pulse):
    seed(*SOME)
    w = pulse()
    w.line('water the plants').locator('.tx').click()
    w.line('and the fee').locator('.tx').click(modifiers=['Shift'])
    assert w.page.inner_text('#picked span') == '4 lines'
    w.key('Control+c')
    w.page.wait_for_selector('#toast')
    assert w.js('navigator.clipboard.readText()') == 'water the plants\ncall the office\n\task about the form\n\tand the fee'
    w.key('Delete')
    assert w.lines('today') == [[0, 'a third thing']]
    w.key('Control+z')
    assert len(w.lines('today')) == 5
    w.line('water the plants').locator('.tx').click()
    w.line('call the office').locator('.tx').click(modifiers=['Shift'])
    w.page.click('#picked button[value=move]')
    w.page.click('#menu .mv button:has-text("Backlog")')
    assert w.lines('backlog') == [[0, 'water the plants'], [0, 'call the office'], [1, 'ask about the form'], [1, 'and the fee']]


def test_moving_to_a_far_day_and_back(pulse):
    seed(*SOME, ('old one', day(-4, 'd')))
    w = pulse()
    assert w.lines('today')[0] == [0, 'old one'] and 'from Sat' in w.line('old one').inner_text()
    w.line('old one').hover()
    w.line('old one').locator('[data-act=tobacklog]').click()
    assert w.lines('backlog') == [[0, 'old one']]
    w.line('a third thing').hover()
    w.line('a third thing').locator('[data-act=menu]').click()
    w.page.fill('#menu input[type=date]', day(30)['day'])
    w.page.click('#menu label button')
    assert w.lines('later') == [[0, 'a third thing']]
    w.saved()
    assert dump(w) == server()


def test_notes(pulse):
    w = pulse()
    w.page.click('.nv')
    w.type('gate code is on the fridge')
    w.key('Enter')
    w.type('- car')
    w.key('Enter', 'Tab')
    w.type('wipers https://example.com/wipers')
    w.key('Enter')
    w.type('oil')
    text = lambda: w.js('Pulse.book().notes.text')      # noqa: E731
    assert text() == 'gate code is on the fridge\n• car\n\t• wipers https://example.com/wipers\n\t• oil'
    w.key('Shift+Tab', 'Enter', 'Enter')
    w.type('plain')
    w.key('Tab')
    w.type('text')
    assert text().endswith('\n• oil\nplain\ttext')
    w.key('Home', 'Shift+ArrowUp', 'Shift+ArrowUp', 'Tab')
    assert text().split('\n')[2:] == ['\t\t• wipers https://example.com/wipers', '\t• oil', 'plain\ttext']
    w.key('Control+z')
    assert text().split('\n')[3] == '• oil'
    w.page.click('.big .dayh .ct')
    w.page.wait_for_selector(".nv a[href='https://example.com/wipers']")
    w.saved()
    assert server()[1] == text()
    w.page.reload()
    w.page.wait_for_selector('.nv')
    assert 'wipers' in w.page.inner_text('.nv')


@pytest.mark.parametrize('size', [PC, PHONE])
def test_a_link_in_notes_with_words_of_its_own(pulse, size):
    note = 'Log [Professional skills](https://example.com/d/1?tab=t.x) and (more)\n\t• [a (b)](https://example.com/w_(x)) https://example.com/plain, end'
    seed(notes=note)
    w = pulse(size=size)
    assert w.page.inner_text('.nv').split('\n') == ['Log Professional skills and (more)', '• a (b) https://example.com/plain, end']
    assert w.js("[...document.querySelectorAll('.nv a')].map(a => a.href)") == ['https://example.com/d/1?tab=t.x', 'https://example.com/w_(x)', 'https://example.com/plain']

    def click_before(row, words):
        # Where these words start, on the screen.
        x, y = w.js("""([row, words]) => { const r = document.createRange(), walk = document.createTreeWalker(document.querySelectorAll('.nv > div')[row], NodeFilter.SHOW_TEXT);
            while (walk.nextNode()) { const i = walk.currentNode.data.indexOf(words); if (i >= 0) { r.setStart(walk.currentNode, i); r.setEnd(walk.currentNode, i + 1); const b = r.getBoundingClientRect(); return [b.left + 1, b.top + b.height / 2]; } } }""", [row, words])
        w.page.mouse.click(x, y)
        w.page.wait_for_selector('.nt')
        at = w.js("document.querySelector('.nt').selectionStart")
        w.key('Escape')
        return note[at:]

    # The caret goes to the words clicked, whatever is hidden before them.
    assert click_before(0, 'og').startswith('og [Pro') and click_before(0, 'and').startswith('and (more)')
    assert click_before(1, 'end') == 'end'
    box = w.page.locator('.nv > div').first.bounding_box()
    w.page.mouse.click(box['x'] + box['width'] - 4, box['y'] + 4)       # after the end of a line
    assert note[w.js("document.querySelector('.nt').selectionStart"):].startswith('\n\t•')
    w.key('Escape')
    if size == PC:
        w.key('/')
        w.type('professional')
        assert w.page.locator('.hits .words').inner_text() == 'Log Professional skills and (more)'


@pytest.mark.parametrize('size', [PC, PHONE])
def test_nothing_covers_the_line_around_what_is_typed_in(pulse, size):
    seed(('someday', BACKLOG), notes='one\ntwo')
    w = pulse(size=size)
    for where, box in (('.nv', '.nt'), ('#backlog .tx', '.ln.ed .tx')):
        w.page.click(where)
        inside, top = w.js("""box => { const x = document.querySelector(box), r = x.getBoundingClientRect();
            return [getComputedStyle(x).boxShadow.includes('inset'), x.contains(document.elementFromPoint(r.left + 30, r.top + .5))]; }""", box)
        assert inside and top, box
        w.key('Escape')


def tab(w, name):
    return w.page.locator('.tab', has_text=re.compile(f'^{re.escape(name)}'))


@pytest.mark.parametrize('size', [PC, PHONE])
def test_tabs_above_notes(pulse, size):
    seed(('someday', BACKLOG), notes='first notes')
    w, other = pulse(size=size), pulse()

    def add(name):
        if size == PHONE:
            w.page.click('[data-act=tabmenu]')
            w.page.click('#menu button:has-text("Add a tab")')
        else:
            w.page.click('[data-act=addtab]')
        w.type(name)

    def names():
        return [t.strip() for t in w.page.locator('.tab').all_inner_texts()]

    add('Pulse  ideas ')
    w.key('Enter')
    assert names() == [FIRST, 'Pulse ideas'] and w.page.locator('#backlog').count() == 0
    w.page.click('.nv')
    w.type('an idea')
    w.key('Escape')
    add('nothing')
    w.key('Escape')
    add('')
    w.key('Enter')
    assert names() == [FIRST, 'Pulse ideas']
    add('Links')
    w.page.click('.nv')                                                  # clicking away keeps the name too
    w.until("document.querySelectorAll('.tab').length === 3 && !document.querySelector('#tabname')")
    w.key('Escape')
    tab(w, 'Links').click()
    w.page.click('.nv')
    w.type('a link')
    tab(w, FIRST).click()                                                # what's typed is kept
    assert w.page.inner_text('.nv') == 'first notes' and w.lines('backlog') == [[0, 'someday']]
    w.saved()
    assert dump(w) == server() and server()[2] == [[FIRST, 'first notes'], ['Pulse ideas', 'an idea'], ['Links', 'a link']]
    other.caught_up(STORE.head().rev)
    assert dump(other) == server()
    # Each device keeps which one it's on.
    tab(w, 'Links').click()
    w.page.reload()
    w.page.wait_for_selector('.nv')
    assert w.page.inner_text('.nv') == 'a link' and other.page.inner_text('.nv') == 'first notes' and cut_off(w.page) == []
    # A name, for the first one as well.
    for old, new in (('Links', 'Good links'), (FIRST, 'Now')):
        if w.page.locator('.tab.on').inner_text() != old:                # a click on that one folds it
            tab(w, old).click()
        w.page.click('[data-act=tabmenu]')
        w.page.click('#menu button:has-text("Rename")')
        assert w.page.input_value('#tabname') == old
        w.type(new)
        w.key('Enter')
    assert names() == ['Now', 'Pulse ideas', 'Good links']
    w.page.click('[data-act=tabmenu]')
    assert w.page.locator('#menu button:has-text("Delete")').count() == 0        # the first one stays
    w.key('Escape')
    # Off, and back with its notes.
    tab(w, 'Good links').click()
    w.page.click('[data-act=tabmenu]')
    w.page.click('#menu button:has-text("Delete")')
    assert names() == ['Now', 'Pulse ideas'] and w.page.inner_text('.nv') == 'first notes'
    w.page.click('#toast button')
    assert names() == ['Now', 'Pulse ideas', 'Good links'] and w.page.inner_text('.nv') == 'a link'
    w.saved()
    assert dump(w) == server()


def test_undo_in_a_tab_is_about_that_tab(pulse):
    seed(notes='first notes')
    w = pulse()
    w.page.click('[data-act=addtab]')
    w.type('Links')
    w.key('Enter')
    w.page.click('.nv')
    w.type('a link')
    w.key('Escape')
    tab(w, FIRST).click()
    w.key('Control+z')                                                   # it goes to what it takes back
    assert w.page.locator('.tab.on').inner_text() == 'Links' and w.js("Pulse.tabsOf(Pulse.book()).map(t => Pulse.padOf(Pulse.book(), t.id).text)") == ['first notes', '']
    w.key('Control+z')
    assert w.page.locator('.tab').count() == 1
    w.saved()
    assert dump(w) == server() and server()[1] == 'first notes'


def test_a_tab_deleted_on_another_device_while_typing_there(pulse):
    seed(notes='first notes')
    w, other = pulse(), pulse()
    w.page.click('[data-act=addtab]')
    w.type('Links')
    w.key('Enter')
    w.page.click('.nv')
    w.type('a link')
    w.saved()
    other.caught_up(STORE.head().rev)
    drop = "() => { const t = Pulse.tabsOf(Pulse.book())[1]; Pulse.act(() => Pulse.op({kind: 'tab_gone', tab: t.id})); }"
    other.js(drop)
    other.saved()
    w.caught_up(STORE.head().rev)
    assert w.js("document.activeElement.id") == 'notes'
    w.type(', another')                                                  # that brings it back
    w.saved()
    assert dump(w) == server() and server()[2][1] == ['Links', 'a link, another']
    # Without typing on, it's gone once the caret leaves.
    other.caught_up(STORE.head().rev)
    other.js(drop)
    other.saved()
    w.caught_up(STORE.head().rev)
    w.key('Escape')
    assert w.page.locator('.tab').count() == 1 and w.page.inner_text('.nv') == 'first notes'
    w.saved()
    assert dump(w) == server()


def test_search_and_drops_reach_a_tab_that_is_not_shown(pulse):
    seed(*SOME, ('someday soon', BACKLOG))
    head, dev = STORE.head(), Device('tabs')
    STORE.save([dev.op('tab', tab='tablinks', name='Links'), dev.op('notes', tab='tablinks', text='one\nthe manual', over=0)], head.rev, head.list_id, NOW)
    w = pulse()
    w.key('/')
    w.type('manual')
    assert w.page.inner_text('.hits .where') == 'Links'
    w.key('Enter')
    w.page.wait_for_selector('.nv > .hit:has-text("the manual")')
    # Backlog isn't there now, but a line can still go to it: on the first tab.
    row = w.line('a third thing')
    row.hover()
    grip, there = row.locator('.grip').bounding_box(), tab(w, FIRST).bounding_box()
    w.page.mouse.move(grip['x'] + 4, grip['y'] + 8)
    w.page.mouse.down()
    w.page.mouse.move(there['x'] + 20, there['y'] + 10, steps=5)
    assert w.page.locator('.tab.lit').count() == 1
    w.page.mouse.up()
    assert 'Moved to Backlog' in w.page.inner_text('#toast') and w.page.locator('.tab.on').inner_text() == 'Links'
    w.key('/')
    w.type('someday')
    w.key('Enter')
    w.page.wait_for_selector('#backlog .ln.hit')
    assert w.lines('backlog') == [[0, 'a third thing'], [0, 'someday soon']]


def test_notes_and_backlog_fold_together_on_the_phone(pulse):
    seed(('someday', BACKLOG), notes='first notes')
    w = pulse(size=PHONE)
    w.page.tap('.tab.on')
    assert w.page.locator('.nv').count() == w.page.locator('#backlog').count() == 0
    assert w.page.inner_text('.tab.on').split() == ['Notes', '+', 'Backlog', '1'] and cut_off(w.page) == []
    w.page.reload()
    w.page.wait_for_selector('.tab')
    assert w.page.locator('.nv').count() == 0
    w.page.tap('.tab.on')
    assert w.page.locator('.nv').count() == w.page.locator('#backlog').count() == 1
    assert w.page.locator('#backlog .dayh .fold').count() == 0
    # On the PC each folds by itself.
    pc = pulse()
    pc.page.click('.tab.on')
    assert pc.page.locator('.nv').count() == 0 and pc.lines('backlog') == [[0, 'someday']]


def age(w, text):
    """What a Backlog line says about its days, and whether that's in red."""
    chip = w.line(text).locator('.age')
    return (chip.inner_text(), 'old' in chip.get_attribute('class').split()) if chip.count() else None


@pytest.mark.parametrize('size', [PC, PHONE])
def test_backlog_says_how_many_days(pulse, clock, size):
    seed(*SOME, ('a week', waiting(7), ['under it']), ('longer', waiting(8)), ('shows to watch', {**BACKLOG, 'day': None}))
    w = pulse(size=size)
    assert [age(w, t) for t in ('a week', 'longer', 'shows to watch', 'under it')] == [('7d', False), ('8d', True), None, None]
    w.page.evaluate("Pulse.op({kind: 'move', line: Object.values(Pulse.book().rows).find(r => r.text === 'a third thing').id, to: {place: 'backlog'}, after: null}); Pulse.draw()")
    assert age(w, 'a third thing') == ('0d', False)
    # It has been on his mind for 10 days already.
    w.line('a third thing').locator('.age').click()
    w.page.click('#menu [aria-label="One day more"]')
    assert age(w, 'a third thing') == ('1d', False)
    w.page.fill('#menu input', '10')
    assert age(w, 'a third thing') == ('10d', True)
    w.page.press('#menu input', 'Enter')
    assert w.page.locator('#menu').count() == 0
    w.js('Pulse.undo()')                                                 # one step, however it was set
    assert age(w, 'a third thing') == ('0d', False)
    # Not counted, and counted again.
    w.line('longer').locator('.age').click()
    w.page.click('#menu button:has-text("count the days")')
    assert age(w, 'longer') is None
    w.page.click('#toast button')
    assert age(w, 'longer') == ('8d', True)
    if size == PC:
        w.line('shows to watch').hover()
        w.line('shows to watch').locator('[data-act=menu]').click()
        w.page.click('#menu button:has-text("Count the days")')
        assert age(w, 'shows to watch') == ('0d', False)
        # The other half of a line has waited as long. A new line hasn't.
        w.edit('longer')
        w.key('ArrowLeft', 'ArrowLeft', 'Enter', 'Escape')
        w.page.click('#backlog [data-act=newline]')
        w.type('brand new')
        w.key('Escape')
        assert (age(w, 'long'), age(w, 'er'), age(w, 'brand new')) == (('8d', True), ('8d', True), ('0d', False))
        # Its place in the list is another matter.
        w.edit('a week')
        w.key('Alt+ArrowDown', 'Escape')
        assert age(w, 'a week') == ('7d', False)
    w.saved()
    assert dump(w) == server()
    quick_minutes(w)
    assert age(w, 'a week') == ('7d', False)
    clock.days_on(1)
    STORE.forget()
    w.js('Pulse.sync()')
    w.until("""[...document.querySelectorAll('#backlog .ln')].some(line => line.querySelector('.tx').textContent === 'a week'
        && line.querySelector('.age').matches('.old') && line.querySelector('.age').textContent === '8d')""")


def test_undo_and_earlier_versions_of_notes(pulse):
    seed(notes='gate code\nparking')
    w = pulse()

    def rewrite(text):
        w.page.click('.nv')
        w.key('Control+a')
        w.type(text)
        w.key('Escape')
        w.saved()

    rewrite('oops')
    w.key('Control+Z')                      # with Caps Lock on
    w.saved()
    assert dump(w)[1] == server()[1] == 'gate code\nparking'
    # Undo never takes away what another device wrote there since.
    rewrite('mine')
    head = STORE.head()
    STORE.save([Device('phone').op('notes', text='mine and more', over=head.rev)], head.rev, head.list_id, NOW)
    w.caught_up(STORE.head().rev)
    w.key('Control+z')
    w.page.wait_for_selector('#toast:has-text("Notes have changed since")')
    assert server()[1] == 'mine and more'
    w.page.click('#setb')
    w.page.locator('.versions button', has_text='2 lines').first.click()
    w.page.wait_for_selector('.versions .old:has-text("parking")')
    w.page.click('[data-act=copynotes]')
    w.page.wait_for_selector('[data-act=copynotes]:has-text("Copied")')
    assert w.js('navigator.clipboard.readText()').replace('\r', '') == 'gate code\nparking'


def test_typing_in_notes_goes_on_when_the_phone_is_turned(pulse):
    seed(*SOME, notes='gate code')
    w = pulse()
    w.page.click('.nv')
    w.key('End')
    w.type(' is on')
    w.key('ArrowLeft', 'ArrowLeft')
    w.page.set_viewport_size({'width': PHONE[0], 'height': PHONE[1]})
    w.until("document.getElementById('root').dataset.layout === 'week-phone'")
    w.type('still ')
    assert w.page.get_attribute('.nt', 'aria-label') == 'Notes' and w.page.input_value('.nt') == 'gate code is still on'
    w.saved()
    assert server()[1] == 'gate code is still on'
    # Where Notes is folded, that ends the typing.
    w.js("Pulse.write('folds-pc', [{}, {notes: 1}])")
    w.page.set_viewport_size({'width': PC[0], 'height': PC[1]})
    w.until("document.getElementById('root').dataset.layout === 'week-pc'")
    assert w.page.locator('.nt').count() == 0 and not w.js("document.body.classList.contains('noting')")


def test_folds_stay_and_a_day_button_opens_its_day(pulse):
    seed(*SOME, ('friday', day(2, 'd'), ['one', 'two']))
    w = pulse()
    friday = day(2)['day']
    assert w.page.locator('.kids').count() == 0         # everything starts open
    w.line('call the office').locator('.fold').first.click()
    w.page.click(f'#d{friday} .dayh:not(.tophead) .fold')
    w.page.reload()
    w.page.wait_for_selector('#root .panel')
    w.js('Pulse.changed()')
    assert w.line('call the office').locator('.kids').inner_text() == '+2' and w.lines(friday) == []
    w.page.click(f'#strip [data-key="{friday}"]')
    assert w.lines(friday) == [[0, 'friday'], [1, 'one'], [1, 'two']]
    w.page.click('#setb')
    assert w.page.locator('.set').count() == 1
    w.page.click('#brand')                              # the name goes back to the list
    assert w.page.locator('.set').count() == 0 and w.page.locator('.big').count() == 1


def test_a_new_day(pulse, clock):
    seed(*SOME, ('for tomorrow', day(1, 'd')), ('later', day(8, 'e')))
    w = pulse()
    w.edit('water the plants')
    w.type(' well')
    w.key('Escape')
    w.saved()
    rev = STORE.head().rev
    clock.days_on(1, hour=2)                # 0200 is still today
    w.js('Pulse.sync()')
    w.until("Pulse.clock().startsWith('26')")
    assert w.js('Pulse.today()') == TODAY.isoformat()
    clock.days_on(0, hour=13)               # 0300
    w.js('Pulse.sync()')
    w.until('day => Pulse.today() === day', day(1)['day'])
    w.js('Pulse.changed()')
    assert [t for _, t in w.lines('today')][:1] == ['water the plants well'] and 'from Wed' in w.line('water the plants well').inner_text()
    assert [0, 'for tomorrow'] in w.lines('today')
    assert STORE.head().rev == rev          # nothing had to run for it


def test_on_the_phone(pulse):
    seed(*SOME)
    w = pulse(size=PHONE)
    page = w.page
    w.line('a third thing').locator('.tx').tap()
    assert page.is_visible('#keys') and page.is_hidden('#addbar')
    page.tap('#keys [aria-label=Indent]')
    assert w.lines('today')[-1] == [1, 'a third thing'] and page.locator('.ln.ed').count() == 1
    page.tap('#keys [aria-label=Outdent]')
    page.tap('#keys [aria-label=Up]')
    w.type('!')                             # and the keyboard is still there
    page.tap('#keys [aria-label=Done]')
    assert [d for d, _ in w.lines('today')] == [0, 0, 0, 1, 1] and '!' in w.lines('today')[1][1]
    page.fill('#add2', 'milk')
    page.tap('#addbar button')
    assert w.lines('today')[0] == [0, 'milk']
    w.line('milk').locator('.box').tap()
    w.until("!document.querySelector('.ln.done')")
    page.select_option('#where2', 'backlog')
    page.fill('#add2', 'someday')
    page.tap('#addbar button')
    assert w.lines('backlog') == [[0, 'someday']]
    page.tap('.nv')
    w.type('buy milk')
    page.tap('#keys [aria-label=Indent]')
    assert w.js('Pulse.book().notes.text') == '\tbuy milk' and w.js('document.activeElement.id') == 'notes'
    page.tap('#keys [aria-label=Done]')
    w.line('call the office').locator('.tx').tap()
    page.tap('#keys [aria-label="Move or repeat"]')
    page.tap('#menu .mv button:has-text("Backlog")')
    assert [0, 'call the office'] in w.lines('backlog')
    w.saved()
    assert dump(w) == server()


def test_on_the_phone_what_you_type_with_is_out_of_safari_s_way(pulse):
    # Safari draws over the bottom of the page while its keyboard is up.
    seed(*SOME, *[(f'line {n}', day(0, 'e')) for n in range(30)])
    w = pulse(size=PHONE)
    page = w.page

    def in_view(what):
        box = page.locator(what).bounding_box()
        # On top, with nothing over it: that's what a tap there would hit.
        return box['y'] >= 0 and box['y'] + box['height'] <= 60 and w.js(
            "([x, y, what]) => !!document.elementFromPoint(x, y).closest(what)", [box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, what])
    where = w.line('line 3').bounding_box()['y']
    page.tap('#add2')
    assert in_view('#add2') and in_view('#where2') and in_view('#addbar button')
    page.select_option('#where2', 'backlog')
    w.until("document.activeElement.id === 'add2'")             # picking the day doesn't end the typing
    page.wait_for_timeout(60)
    assert in_view('#add2') and w.line('line 3').bounding_box()['y'] == where
    w.type('milk')
    page.tap('#addbar button')
    assert w.lines('backlog') == [[0, 'milk']] and in_view('#add2')
    w.js('document.activeElement.blur()')
    w.until("!document.body.classList.contains('adding')")
    assert page.locator('#add2').bounding_box()['y'] > PHONE[1] - 80      # and back under the thumb
    w.line('line 3').locator('.tx').tap()
    for name in ('Indent', 'Up', 'Done'):
        assert in_view(f'#keys [aria-label={name}]')
    page.tap('#keys [aria-label=Done]')
    w.saved()
    assert dump(w) == server()


def keyboard(w, height, moved=0):
    """The iPhone's keyboard as Safari tells the page about it: `height` of it is
    left, and Safari moved the page up by `moved`."""
    w.js("""([height, moved]) => {
        Object.defineProperty(visualViewport, 'height', {get: () => height, configurable: true});
        Object.defineProperty(visualViewport, 'offsetTop', {get: () => moved, configurable: true});
        visualViewport.dispatchEvent(new Event('resize'));
    }""", [height, moved])


def test_the_iphone_s_keyboard_does_not_resize_the_list(pulse):
    # In a list that got shorter for the keyboard, iOS stops turning two quick
    # spaces into ". ". So it keeps its size, and what's typed in is scrolled into view.
    seed(*SOME, *[(f'line {n}', day(0, 'e')) for n in range(40)], notes='\n'.join(f'note {n}' for n in range(60)))
    w = pulse(size=PHONE)
    page = w.page
    size = "[document.querySelector('.wrap').clientHeight, document.querySelector('.wrap').scrollHeight, document.body.clientHeight]"
    before = w.js(size)

    def in_view(rect, moved=0):
        # Clear of the row on top, and of the 66 points Safari draws over.
        top, bottom = w.js(f'(() => {{ const r = {rect}; return [r.top, r.bottom]; }})()')
        return moved + 46 <= top and bottom <= moved + 440 - 60
    line = "document.querySelector('.ln.ed').getBoundingClientRect()"
    w.line('line 20').locator('.tx').scroll_into_view_if_needed()
    w.line('line 20').locator('.tx').tap()
    keyboard(w, 440)
    assert in_view(line) and w.js(size) == before
    keyboard(w, 440, moved=200)                     # Safari moves the page as well: the buttons follow
    assert in_view(line, moved=200) and page.locator('#keys').bounding_box()['y'] == 200
    keyboard(w, 440)
    w.key('End')
    for n in range(20):                             # and down the page, line after line
        w.key('Enter')
        w.type(f'new {n}')
        assert in_view(line), n
    page.tap('#keys [aria-label=Done]')
    keyboard(w, PHONE[1])
    page.locator('.nv').scroll_into_view_if_needed()
    before = w.js(size)
    page.tap('.nv', position={'x': 60, 'y': 10})
    keyboard(w, 440)
    assert w.js(size) == before
    w.js("document.querySelector('#notes').setSelectionRange(1e6, 1e6)")
    w.type(' and on')
    # Its last line is the caret's.
    assert in_view("(r => ({top: r.bottom - 21, bottom: r.bottom}))(document.querySelector('#notes').getBoundingClientRect())")
    w.js("document.querySelector('#notes').setSelectionRange(0, 0)")
    w.type('up ')
    assert in_view("(r => ({top: r.top, bottom: r.top + 21}))(document.querySelector('#notes').getBoundingClientRect())")
    page.tap('#keys [aria-label=Done]')
    before = w.js(size)
    page.tap('#add2')
    keyboard(w, 440)
    assert w.js(size) == before
    w.saved()
    assert dump(w) == server()


LONG = 'https://example.com/' + 'a-very-long-address-without-a-break/' * 6
WORDS = 'a line that goes on for a good while ' * 5


@pytest.mark.parametrize('size, theme', [(PHONE, 'dark'), (PC, 'light'), (BIG, 'dark')])
def test_no_words_are_cut_off(pulse, size, theme):
    kids = [WORDS, (LONG, [('x' * 300, [(WORDS, [])])])]
    seed((LONG, day(0, 'a')), (WORDS, day(-6, 'm'), kids), (r'C:\Example\tool.exe --with ' + 'arguments ' * 30, day(0, 'e')),
         ('w' * 200, day(3, 'd')), (WORDS, day(20, 'd')), (LONG, BACKLOG, kids), notes='\t\t• ' + LONG + '\n' + 'y' * 300)
    w = pulse(size=size, theme=theme)
    for name in ('small', 'normal', 'large'):
        w.js('size => { document.documentElement.dataset.size = size; }', name)
        assert cut_off(w.page) == []
    w.edit('w' * 200)
    assert cut_off(w.page) == []
    w.key('Escape')
    w.page.click('#setb')
    assert cut_off(w.page) == []


# ---- the page and the server do the same with a change

def test_the_page_and_the_server_follow_the_same_rules(pulse):
    w = pulse()
    for seed_no in range(6):
        rng, pc, lines = random.Random(seed_no), Device('pc'), ['lineaaaa']
        first = pc.op('add', 'lineaaaa', text='a', to=day(), after=None)
        book, ops, rev = pulse_ops.Book([], TODAY), [], 0
        for n in range(250):
            known = {id: r['text_rev'] for id, r in book.rows.items()}
            op = random_op(rng, pc, lines, known) if n else first
            ops.append(op)
            try:
                _, _, became = book.apply(op, NOW.replace(tzinfo=None))
            except pulse_ops.Refused:
                continue
            rev += 1
            book.finish(op, rev, NOW.replace(tzinfo=None), became)
        shown = w.js("""([ops, today]) => {
            const book = {rows: {}, notes: {text: '', rev: 0}}, did = {}, real = Pulse.today;
            Pulse.today = () => today;
            ops.forEach(op => {
                if (op.undoes) { const was = did[op.undoes]; op.closed = was && was.kind === (op.kind === 'uncheck' ? 'check' : 'remove') && was.closed || []; }
                Pulse.apply(book, op); did[op.id] = op;
            });
            Pulse.today = real; return book.rows;
        }""", [ops, TODAY.isoformat()])
        fields = ('place', 'day', 'part', 'parent', 'pos', 'state', 'text')
        want = {id: [json.loads(json.dumps(r[f], default=str)) for f in fields] for id, r in book.rows.items()}
        assert {id: [r[f] for f in fields] for id, r in shown.items()} == want, seed_no


# ---- when saving goes wrong

CALLS = re.compile(r'127\.0\.0\.1:\d+/pulse/')


def no_answer(w):
    w.context.route(CALLS, lambda route: route.abort())


def answers_again(w):
    w.context.unroute(CALLS)
    w.js('Pulse.sync()')


def test_an_answer_before_every_script_has_loaded(pulse):
    seed(*SOME)
    w, held = pulse(), []
    w.context.route('**/pulse/settings.js*', held.append)
    w.js("localStorage.removeItem('pulse:base')")
    w.page.reload(wait_until='commit')
    w.until("window.Pulse && Pulse.book")
    w.js("dispatchEvent(new Event('focus'))")
    w.until("Pulse.base().rev > 0")
    w.js("dispatchEvent(new StorageEvent('storage', {key: 'pulse:base', newValue: '{}', storageArea: localStorage}))")
    w.page.wait_for_timeout(100)
    held[0].continue_()
    w.page.wait_for_selector('#root .panel')
    assert w.line('water the plants').count() == 1      # and pulse() looks for errors on the page


def test_without_signal_everything_waits(pulse):
    seed(*SOME)
    w = pulse()
    no_answer(w)
    w.add_box()
    w.page.fill('#add', 'typed on a plane')
    w.key('Enter')
    w.until("document.querySelector('#sync').innerText.trim() === 'Offline, 1 waiting'")
    w.edit('water the plants')
    w.type(' twice')
    w.key('Escape')
    answers_again(w)
    w.saved()
    assert w.page.inner_text('#sync').strip() == 'Saved'
    assert 'typed on a plane' in texts() and 'water the plants twice' in texts()


def test_typing_on_does_not_put_off_the_next_try(pulse):
    seed(*SOME)
    w, tries = pulse(), []
    w.context.route(CALLS, lambda route: (tries.append(1), route.abort()))
    w.edit('water the plants')
    end = time.monotonic() + 4.5
    while time.monotonic() < end:
        w.type('a')
        w.key('Enter')
        w.page.wait_for_timeout(100)
    assert len(tries) >= 3                  # at once, after 1 s and after 2 more
    answers_again(w)
    w.key('Escape')
    w.saved()


def test_how_often_it_asks_for_news(pulse):
    """Every time is a line in the site's log, so a screen nobody touches asks
    less often. Coming back to it asks at once, and only once."""
    w, asked = pulse(), []
    w.saved()
    w.page.on('request', lambda request: '/pulse/state' in request.url and asked.append(1))
    w.js("""() => {
        const set = setTimeout, now = Date.now; window.waits = []; window.later = 0;
        window.setTimeout = (f, ms, ...more) => { if (f === Pulse.sync) waits.push(ms); return set(f, ms, ...more); };
        Date.now = () => now() + later;
    }""")

    def after(code):
        """How often it asked after `code`, and how long it waits now."""
        asked.clear()
        w.js('waits.length = 0')
        w.js(code)
        w.until('waits.length')
        w.page.wait_for_timeout(300)
        return len(asked), w.js('waits[waits.length - 1]')

    move = "dispatchEvent(new Event('pointermove'))"
    back = "dispatchEvent(new Event('focus')); document.dispatchEvent(new Event('visibilitychange')); dispatchEvent(new Event('pageshow'))"
    w.js(move)
    assert after('Pulse.sync(); 0') == (1, 30000)
    assert after('later += 50000; Pulse.sync(); 0') == (1, 30000)
    assert after('later += 15000; Pulse.sync(); 0') == (1, 300000)       # not touched for a minute
    assert after(move) == (1, 30000)
    asked.clear()
    w.js('later += 5000')
    w.js(move)                                                          # in use: the next one is soon enough
    w.page.wait_for_timeout(300)
    assert asked == []
    assert after('later += 65000; Pulse.sync(); 0') == (1, 300000)
    assert after('later += 5000; ' + back) == (1, 30000)


def test_a_closed_window_loses_nothing(pulse):
    seed(*SOME)
    w = pulse()
    no_answer(w)
    w.edit('water the plants')
    w.type(' and more')                     # still typing when the window goes
    other = w.open()
    w.page.close()
    w.page = other
    other.wait_for_selector('#root .panel')
    assert 'water the plants and more' in str(w.lines('today'))
    answers_again(w)
    w.saved(seconds=25)                     # on a busy machine Chrome can take seconds to let go of a closed window
    assert 'water the plants and more' in texts()
    assert w.js("Object.keys(localStorage).filter(k => k.startsWith('pulse:wait:'))") == []


def test_closing_right_after_typing_still_sends_it(pulse, live_server):
    seed(*SOME)
    w = pulse()
    w.edit('water the plants')
    w.type(' now')
    w.page.close()
    deadline = time.monotonic() + 5
    while 'water the plants now' not in texts() and time.monotonic() < deadline:
        time.sleep(.05)
    live_server.wait_idle()
    assert 'water the plants now' in texts()


def test_two_tabs_on_one_device(pulse):
    seed(*SOME)
    w = pulse()
    two = w.open()
    two.wait_for_selector('#root .panel')
    no_answer(w)
    w.page.bring_to_front()
    w.add_box()
    w.page.fill('#add', 'seen in both')
    w.key('Enter')
    w.until("document.body.innerText.includes('seen in both')", page=two)
    w.add_box(two)
    two.fill('#add', 'from the second')
    two.keyboard.press('Enter')
    w.until("document.body.innerText.includes('from the second')")
    answers_again(w)
    two.evaluate('Pulse.sync()')
    w.saved()
    w.until("Pulse.status()[0] === 'ok'", page=two)
    assert {'seen in both', 'from the second'} <= set(texts()) and len(texts()) == 7


def test_the_same_line_changed_on_two_devices(pulse):
    seed(*SOME, notes='start')
    pc, phone = pulse(), pulse(size=PHONE)
    no_answer(phone)
    phone.edit('water the plants')
    phone.type(' at noon')
    phone.key('Escape')
    pc.edit('water the plants')
    pc.type(' at night')
    pc.saved()
    pc.type(', twice')                      # still in the line while the phone's version comes in
    pc.saved()
    answers_again(phone)
    phone.saved()
    pc.caught_up(STORE.head().rev)
    pc.type(' over')
    pc.key('Escape')
    pc.saved()
    found = texts()
    assert 'water the plants at night, twice over' in found
    assert pulse_ops.OTHER + 'water the plants at noon' in found
    phone.caught_up(STORE.head().rev)
    assert dump(pc) == dump(phone) == server()


def test_typing_goes_on_where_it_was_when_the_other_version_wins(pulse):
    seed(*SOME)
    pc, phone = pulse(), pulse(size=PHONE)
    no_answer(phone)
    phone.edit('water the plants')
    phone.type(' at noon')
    phone.page.wait_for_timeout(50)
    pc.edit('water the plants')
    pc.type(' at night')
    pc.key('Escape')
    pc.saved()
    answers_again(phone)                    # its older words lose the line, and go under it
    phone.until("!Pulse.waiting().length")
    phone.type(' or so')
    phone.key('Escape')
    phone.saved()
    pc.caught_up(STORE.head().rev)
    assert 'water the plants at night' in texts() and pulse_ops.OTHER + 'water the plants at noon or so' in texts()
    assert dump(pc) == dump(phone) == server()


def test_undo_leaves_words_alone_that_came_in_while_typing(pulse):
    """The answer to the save is lost, so the page can't tell which words are
    its own when the line comes back with the other device's added."""
    seed(*SOME)
    w, phone = pulse(), pulse(size=PHONE)
    w.context.route(CALLS, lambda route: (route.fetch(), route.abort()))
    w.edit('a third thing')
    w.type(' one')
    phone.until("Pulse.sync(), Object.values(Pulse.base().lines).some(r => r.text === 'a third thing one')")
    phone.edit('a third thing one')
    phone.type(' two')
    phone.key('Escape')
    phone.saved()
    answers_again(w)
    w.caught_up(STORE.head().rev)
    assert w.js("document.querySelector('.ln.ed .tx').textContent") == 'a third thing one two'
    w.key('Escape', 'Control+z')
    assert 'stays as it is' in w.page.inner_text('#toast')
    w.saved()
    assert 'a third thing one two' in texts()
    w.edit('a third thing one two')             # what's typed after that can be taken back
    w.type(' three')
    w.key('Escape', 'Control+z')
    w.saved()
    assert 'a third thing one two' in texts()


@pytest.mark.parametrize('then', ['undo', 'split', 'empty'])
def test_the_other_version_keeps_the_line_whatever_comes_next(pulse, then):
    """The words typed here lost the line and went under it. The page still
    shows them in it until the caret leaves, so the next thing done to the line
    must not write over the other device's words."""
    seed(*SOME)
    pc, phone = pulse(), pulse()
    no_answer(phone)
    phone.edit('water the plants')
    phone.type(' at noon')
    phone.page.wait_for_timeout(50)
    pc.edit('water the plants')
    pc.type(' at night')
    pc.key('Escape')
    pc.saved()
    answers_again(phone)
    phone.until("!Pulse.waiting().length && Pulse.status()[0] === 'ok'")
    if then == 'undo':
        phone.key('Escape')
        assert phone.line('water the plants at night').count() == 1
        phone.key('Control+z')
        assert 'stays as it is' in phone.page.inner_text('#toast')
    elif then == 'split':
        phone.key(*['ArrowLeft'] * 5, 'Enter', 'Escape')
    else:
        phone.key('Control+a', 'Delete', 'Escape')
    phone.saved()
    found = texts()
    assert 'water the plants at night' in found
    if then == 'undo':
        assert pulse_ops.OTHER + 'water the plants at noon' in found
    elif then == 'split':
        assert pulse_ops.OTHER + 'water the plants at' in found and 'noon' in found
    pc.caught_up(STORE.head().rev)
    assert dump(pc) == dump(phone) == server()


def test_what_the_server_will_not_take_stays_on_the_page(pulse):
    seed(*SOME)
    w = pulse()
    w.edit('water the plants')
    w.page.keyboard.insert_text(' ' + 'z' * 4100)
    w.key('Escape')
    w.add_box()
    w.page.fill('#add', 'the next one')
    w.key('Enter')
    w.page.wait_for_selector('.refused')
    w.saved()
    assert 'the next one' in texts() and 'water the plants' in texts()
    assert '4,0' in w.page.inner_text('.refused .why') and 'z' * 4100 in w.page.inner_text('.refused .words')
    assert cut_off(w.page) == []
    w.page.click('.refused [data-act=refusedclose]')
    assert w.page.locator('.refused').count() == 0


def test_one_change_that_breaks_the_server_does_not_hold_up_the_rest(pulse, monkeypatch):
    seed(*SOME)
    w = pulse()
    real = pulse_store.Store._log

    def log(self, cursor, kind, at, op_id=None, device=None, target=None, was=None, became=None):
        if (was or {}).get('text') == 'a third thing':
            raise ValueError('a bug')
        return real(self, cursor, kind, at, op_id, device, target, was, became)

    monkeypatch.setattr(pulse_store.Store, '_log', log)
    w.js("Pulse.quick = setInterval(() => Pulse.sync(), 60)")          # not the real waits between tries
    w.edit('a third thing')
    w.type(' breaks it')
    w.key('Escape')
    w.add_box()
    w.page.fill('#add', 'after the bad one')
    w.key('Enter')
    w.page.wait_for_selector('.refused', timeout=15000)
    w.saved()
    assert 'after the bad one' in texts() and 'a third thing breaks it' in w.page.inner_text('.refused')


@pytest.mark.parametrize('keep', ["This device's list", "The server's list"])
def test_a_database_that_went_back_in_time(pulse, keep):
    seed(*SOME)
    w = pulse()
    with pulse_store.db_cursor() as (conn, cursor):         # an old backup: the last line isn't in it yet
        for table in (STORE.changes, STORE.lines):
            cursor.execute(f"DELETE FROM {table} WHERE id = %s", (5 if table == STORE.changes else 'seedline0004',))
    STORE.forget()
    w.js('Pulse.sync()')
    w.page.wait_for_selector('#over')
    assert 'This device has 5 lines, the server 4.' in w.page.inner_text('#over')
    w.page.click(f'#over button:has-text("{keep}")')
    w.page.wait_for_selector('#over', state='detached')
    w.saved()
    assert len(texts()) == (5 if keep.startswith('This') else 4)
    assert dump(w) == server()


# ---- signing in and out, and Settings

def test_a_sign_in_that_ran_out_keeps_what_was_typed(pulse):
    seed(*SOME)
    w = pulse()
    w.sign_in_runs_out()
    w.js('letGo()')
    w.add_box()
    w.page.fill('#add', 'typed signed out')
    w.key('Enter')
    w.page.wait_for_selector('#over [name=username]')
    assert 'typed signed out' in w.page.inner_text('#root')
    w.page.fill('#over [name=username]', config.ADMIN_USERNAME)
    w.page.fill('#over [name=current-password]', config.ADMIN_PASSWORD)
    w.page.click('#over button[type=submit]')
    w.page.wait_for_selector('#over', state='detached')
    w.saved()
    assert 'typed signed out' in texts()


def test_signing_in_with_a_code(pulse, clock, monkeypatch):
    # As on the live site: over the list, and on the sign-in page.
    seed(*SOME)
    w = pulse(size=PHONE)
    page = w.page
    monkeypatch.setattr(config, 'PULSE_CODE_KEY', base64.b32encode(b'12345678901234567890').decode())
    page.reload()
    page.wait_for_selector('#root .panel')

    def sign_in(form, code):
        page.wait_for_selector(form + ' [name=one-time-code]')
        for name, words in (('username', config.ADMIN_USERNAME), ('current-password', config.ADMIN_PASSWORD), ('one-time-code', code)):
            page.fill(f'{form} [name={name}]', words)
        page.tap(form + ' button[type=submit]')

    def code():
        return pulse_code.code_for(b'12345678901234567890', int(clock.time()) // 30)
    w.sign_in_runs_out()
    w.js('letGo(), Pulse.sync()')
    sign_in('#over', '12345')
    w.until("document.querySelector('#over .says').textContent.includes('only once')")
    assert page.input_value('#over [name=one-time-code]') == '' and cut_off(page) == []
    sign_in('#over', code())
    page.wait_for_selector('#over', state='detached')
    w.saved()
    w.sign_in_runs_out()
    page.reload()
    clock.ahead += 30                                           # the next code: each works once
    sign_in('#signin', code())
    page.wait_for_selector('#root .panel')
    w.until("document.getElementById('root').innerText.includes('a third thing')")


def test_the_sign_in_shows_where_nothing_can_be_kept(pulse):
    w = pulse()
    context = w.context.browser.new_context()
    context.add_init_script("Object.defineProperty(window, 'localStorage', "
                            "{ get() { throw new DOMException('no', 'SecurityError'); } })")
    page = context.new_page()
    page.goto(w.url + '/pulse')
    page.wait_for_selector('#signin [name=username]')
    assert page.get_attribute('html', 'data-theme') == 'dark'
    context.close()


def test_sign_out_everywhere_clears_the_other_device(pulse):
    seed(*SOME)
    pc, phone = pulse(), pulse(size=PHONE)
    pc.page.click('#setb')
    pc.page.click('[data-act=signoutall]')
    pc.page.click('[data-act=signoutall]')
    pc.page.wait_for_selector('#signin')
    phone.js('Pulse.sync()')
    phone.page.wait_for_selector('#over [name=username]')
    assert 'water the plants' not in phone.page.inner_text('body')
    for w in (pc, phone):
        assert 'water the plants' not in w.js('JSON.stringify(localStorage)')


@pytest.mark.parametrize('mine', [True, False])
def test_signing_out_clears_the_other_tabs_too(pulse, mine):
    seed(*SOME)
    w = pulse(mine=mine)
    other = w.open()
    other.wait_for_selector('.ln')
    asked = []
    other.route('**/pulse/state*', asked.append)            # an answer with the list, on its way while James signs out
    other.evaluate("Pulse.write('base', Object.assign(Pulse.base(), {rev: 0})), Pulse.sync(), 0")
    while not asked:
        other.wait_for_timeout(20)
    answer = asked[0].fetch()
    assert 'water the plants' in answer.text()
    w.page.click('#setb')
    w.page.click('[data-act=signout]')
    asked[0].fulfill(response=answer)
    w.page.wait_for_selector('#signin')
    other.wait_for_selector('#over [name=username]')
    for page in (w.page, other):
        assert 'water the plants' not in page.inner_text('body')
        assert 'water the plants' not in page.evaluate('JSON.stringify([localStorage, sessionStorage, window.Pulse && Pulse.base ? Pulse.base() : 0])')


def test_signing_out_waits_for_words_that_were_not_saved(pulse):
    w = pulse()
    w.js("Pulse.write('refused', [{id: 'x', line: 'y', text: 'keep me', why: 'made up'}])")
    w.page.reload()
    for act in ('signout', 'signoutall'):
        w.page.click('#setb')
        w.page.click(f'[data-act={act}]')
        w.page.wait_for_selector('#toast:has-text("weren\'t saved")')
        w.page.click('#setb')
    w.page.click('.refused [data-act=refusedclose]')
    w.page.click('#setb')
    w.page.click('[data-act=signout]')
    w.page.wait_for_selector('#signin')


def test_nothing_stays_on_a_device_that_is_not_his(pulse):
    seed(*SOME)
    w = pulse(mine=False)
    assert len(w.lines('today')) == 5
    assert 'water' not in w.js('JSON.stringify(localStorage)')


def test_download_everything_and_put_it_back(pulse, tmp_path):
    seed(*SOME, notes='keep this')
    w = pulse()
    w.page.click('#setb')
    with w.page.expect_download() as got:
        w.page.click('[data-act=download]')
    path = tmp_path / 'list.json'
    got.value.save_as(path)
    before = server()
    w.page.click('[data-act=size][value=large]')
    w.page.click('#brand')
    w.line('call the office').hover()
    w.line('call the office').locator('[data-act=menu]').click()
    w.page.click('#menu button:has-text("Delete")')
    w.page.click('.nv')
    w.key('Control+a', 'Delete')
    w.key('Escape')
    w.saved()
    assert server() != before
    w.page.click('#setb')
    w.page.set_input_files('#restorefile', path)
    w.page.wait_for_selector('[data-act=restore]')
    with w.page.expect_download() as safety:            # the list as it is now, first
        w.page.click('[data-act=restore]')
    assert safety.value.suggested_filename == 'pulse-before-restore.json'
    w.page.wait_for_selector('#toast:has-text("The list is back")')
    w.page.click('#brand')
    assert dump(w) == server() == before
    w.page.reload()
    assert w.js('document.documentElement.dataset.size') == 'large'


def test_the_file_from_the_morning_email_puts_the_list_back(pulse, tmp_path):
    seed(*SOME, notes='keep this é')
    w = pulse()
    before, path = dump(w), tmp_path / 'pulse.zip'
    [_words, file] = pulse_email.message(STORE.everything(), TODAY).iter_attachments()
    path.write_bytes(file.get_content())
    menu(w, 'call the office').get_by_text('Delete', exact=True).click()
    w.saved()
    w.page.click('#setb')
    w.page.set_input_files('#restorefile', path)
    with w.page.expect_download():
        w.page.click('[data-act=restore]')
    w.page.wait_for_selector('#toast:has-text("The list is back")')
    assert dump(w) == server() == before
    path.write_bytes(b'PK\3\4' + bytes(40))
    w.page.set_input_files('#restorefile', path)
    w.page.wait_for_selector('#toast:has-text("That isn\'t a file from Pulse")')


def test_the_server_s_list_is_taken_and_this_device_s_is_downloaded_whole(pulse):
    seed(*SOME, notes='old notes')
    w = pulse()
    w.context.route('**/pulse/ops', lambda route: route.abort())
    w.add_box()
    w.page.fill('#add', 'typed offline')
    w.key('Enter')
    w.page.click('.nv')
    w.key('Control+a')
    w.type('noted offline')
    w.key('Escape')
    # As if the server's database had been put back to before what this device has.
    w.js("""() => { const base = JSON.parse(localStorage.getItem('pulse:base')); base.rev += 100;
                    localStorage.setItem('pulse:base', JSON.stringify(base)); }""")
    w.context.unroute('**/pulse/ops')
    w.js('Pulse.sync()')
    w.page.wait_for_selector('#over:has-text("Which list")')
    with w.page.expect_download() as got:
        w.page.click('#over button:has-text("The server")')
    with open(got.value.path(), encoding='utf-8') as f:
        kept = json.load(f)
    assert 'typed offline' in {line['text'] for line in kept['lines']} and kept['notes'] == 'noted offline'
    w.page.wait_for_selector('#over', state='detached')
    w.saved()
    assert 'typed offline' in texts() and server()[1] == 'noted offline' and dump(w) == server()


def pick_file(w, *lines):
    """Settings, with a file picked that has these lines."""
    kept = {**STORE.everything(), 'lines': [
        {'id': f'fileline{n:04}', 'parent': None, 'part': 'd', 'pos': n, 'text': text, **day(0, 'd')} for n, text in enumerate(lines)]}
    if not w.page.locator('.set').count():
        w.page.click('#setb')
    w.page.set_input_files('#restorefile', {'name': 'a.json', 'mimeType': 'application/json', 'buffer': json.dumps(kept).encode()})
    w.page.wait_for_selector('[data-act=restore]')


def test_a_restore_or_download_waits_for_what_is_not_saved_yet(pulse):
    seed(*SOME)
    w, asked = pulse(), []
    add = "text => { Pulse.act(() => Pulse.op({kind: 'add', line: Pulse.newId(), text, to: {place: 'backlog'}, after: null})) }"
    pick_file(w, 'from the file')
    w.context.route('**/pulse/ops', lambda route: route.abort())
    w.context.route('**/pulse/download', asked.append)
    w.js(add, 'typed offline')
    for act in ('restore', 'download'):
        w.page.click(f'[data-act={act}]')
        w.page.wait_for_selector('#toast:has-text("Wait for Saved first")')
        w.js("document.getElementById('toast').remove()")
    assert not asked
    w.context.unroute('**/pulse/ops')
    w.js('Pulse.sync()')
    w.saved()
    # Typed while the download that comes first is on its way: that one doesn't have it.
    w.context.route('**/pulse/ops', lambda route: route.abort())
    w.page.click('[data-act=restore]')
    while not asked:
        w.page.wait_for_timeout(20)
    w.js(add, 'typed meanwhile')
    # And nothing else can be started, also after the page was drawn anew.
    w.js('Pulse.draw()')
    assert w.page.is_disabled('[data-act=restore]') and w.page.is_disabled('[data-act=restorenot]')
    asked[0].continue_()
    w.page.wait_for_selector('#toast:has-text("Wait for Saved first")')
    assert 'from the file' not in texts() and w.page.is_enabled('[data-act=restore]')
    w.context.unroute('**/pulse/ops')
    w.js('Pulse.sync()')
    w.saved()
    # Or typed and saved by then.
    w.page.click('[data-act=restore]')
    while len(asked) < 2:
        w.page.wait_for_timeout(20)
    answer = asked[1].fetch()
    w.js(add, 'saved meanwhile')
    w.saved()
    asked[1].fulfill(response=answer)
    w.page.wait_for_selector('#toast:has-text("changed just now")')
    assert 'from the file' not in texts()
    w.context.unroute('**/pulse/download')
    with w.page.expect_download() as got:
        w.page.click('[data-act=restore]')
    w.page.wait_for_selector('#toast:has-text("The list is back")')
    with open(got.value.path(), encoding='utf-8') as f:
        assert {'typed offline', 'typed meanwhile', 'saved meanwhile'} <= {line['text'] for line in json.load(f)['lines']}
    assert texts() == ['from the file'] and dump(w) == server()


def test_a_restore_without_an_answer_says_it_may_have_worked(pulse):
    seed(*SOME)
    w = pulse()

    def lose_the_answer(route):
        route.fetch()
        route.abort()

    w.context.route('**/pulse/restore', lose_the_answer)
    pick_file(w, 'from the file')
    w.page.click('[data-act=restore]')
    w.page.wait_for_selector('#toast:has-text("may or may not be back")')
    w.until("Object.values(Pulse.base().lines).some(r => r.text === 'from the file')")      # it's shown by itself
    w.page.click('#setb')
    assert texts() == ['from the file'] and w.lines('today') == [[0, 'from the file']]
    # One the server turned down says so, and why.
    w.context.unroute('**/pulse/restore')
    pick_file(w, 'x' * 10)
    w.context.route('**/pulse/restore', lambda route: route.fulfill(status=413, body='{}', content_type='application/json'))
    w.page.click('[data-act=restore]')
    w.page.wait_for_selector('#toast:has-text("nothing was changed")')
    assert texts() == ['from the file']


def test_an_error_report_never_holds_his_words(pulse):
    w, sent = pulse(), []
    w.page.on('request', lambda r: sent.append(r.post_data) if r.url.endswith('/js-error') else None)
    w.js("setTimeout(() => JSON.parse('water the plants'))")
    w.js("void Promise.reject(new RangeError('water the plants'))")
    w.page.wait_for_timeout(200)
    assert len(sent) == 2 and 'SyntaxError' in sent[0] and 'RangeError' in sent[1]
    assert 'water' not in ' '.join(sent) and '"path":"/pulse"' in sent[0]
    w.problems.clear()


def test_a_new_version_loads_itself_when_nothing_is_going_on(pulse, monkeypatch):
    seed(*SOME)
    w = pulse()
    w.edit('water the plants')
    import routes.pulse as rt
    monkeypatch.setattr(rt, 'VERSION', 'newer')
    w.type(' s')
    w.saved()
    w.page.wait_for_timeout(3200)
    assert w.page.locator('.ln.ed').count() == 1        # not while the caret is in a line
    w.key('Escape')
    w.until("document.documentElement.dataset.version === 'newer'")


# ---- the one that matters: nothing is ever lost

class Hands:
    """Someone at one window, doing anything at all, with the real mouse and
    keyboard. Every word typed is one of a kind, so none can go missing
    unnoticed. A word taken back with Undo is let go."""

    def __init__(self, window, rng, name):
        self.w, self.rng, self.name, self.n = window, rng, name, 0
        self.typed, self.taken_back = set(), set()

    def word(self):
        self.n += 1
        self.typed.add(f'{self.name}{self.n:04}')
        return f'{self.name}{self.n:04}'

    def there(self):
        """Every word in this window's list, checked off and deleted lines too.
        One can be typed right up against another, with no space."""
        return set(re.findall(r'(?:pc|ph)\d{4}', self.w.js(
            "JSON.stringify([Object.values(Pulse.book().rows).map(r => r.text), Pulse.book().notes.text, Pulse.book().pads])")))

    def click(self, css, what='', **how):
        """Click any one of these (`what`: a part of it), wherever it is."""
        box = self.w.js("""([css, what, at]) => {
            const all = document.querySelectorAll(css), one = all[Math.floor(at * all.length)]; if (!one) return null;
            one.scrollIntoView({block: 'center'});
            const r = (what ? one.querySelector(what) : one).getClientRects()[0]; return r && [r.left + Math.min(r.width / 2, 20), r.top + r.height / 2];
        }""", [css, what, self.rng.random()])
        if box:
            self.w.page.mouse.click(*box, **how)
        return box

    def line(self):
        """Click in any line. The list can move just before the click lands:
        then the caret isn't in one, or a + was hit and it's in a new, empty one."""
        return self.click('.ln:not(.done):not(.ed)', '.tx') and self.w.js("document.activeElement.matches('.ln.ed .tx')")

    def act(self):
        w, rng = self.w, self.rng
        kind = rng.choices(['add', 'type', 'enter', 'move', 'check', 'undo', 'delete', 'notes', 'drag', 'backlog', 'leave', 'repeat', 'ends', 'tab', 'days'],
                           [5, 10, 6, 8, 2, 2, 1, 6, 3, 2, 3, 2, 1, 5, 2])[0]
        if kind == 'add':
            w.add_box()
            w.page.select_option('#where', index=rng.choice([0, 0, 0, 1, 3, 8]))
            w.page.focus('#add')
            w.type(rng.choice(['', '1430 - ']) + self.word())
            w.key('Enter')
        elif kind == 'type' and self.line():        # and maybe stay in the line for a while
            w.key(rng.choice(['End', 'Home']))
            w.type(f' {self.word()} ')
        elif kind == 'enter' and self.line() and w.js("document.activeElement.textContent.trim()"):      # Enter in an empty line closes it
            w.key('End', 'Enter')
            w.type(self.word())
            if rng.random() < .5:
                w.key('Enter', 'Tab')
                w.type(self.word())
        elif kind == 'move' and self.line():
            w.key(*rng.choices(['Tab', 'Shift+Tab', 'Alt+ArrowUp', 'Alt+ArrowDown'], k=2))
        elif kind == 'check':
            self.click('.ln:not(.done)', '.box')
        elif kind == 'undo':
            w.key('Escape', 'Escape')
            before = self.there()
            w.js('document.activeElement.blur()')
            w.key('Control+z')
            self.taken_back |= before - self.there()
        elif kind == 'delete':
            w.key('Escape')
            if self.click('.ln:not(.done):not(.ed)', '.tx', button='left') and w.page.locator('.ln.ed').count():
                w.key('Shift+ArrowDown', 'Delete')
        elif kind == 'notes' and self.click('.nv') and w.js("document.activeElement.id === 'notes'"):
            w.key(rng.choice(['Control+Home', 'Control+End', 'End']))
            w.type(f' {self.word()} ')
        elif kind == 'drag':
            w.key('Escape')
            self.click('.ln:not(.done) ', '.grip')
        elif kind == 'backlog':
            self.click('.tob')
        elif kind == 'leave':
            w.key('Escape')
        elif kind == 'repeat':
            w.key('Escape')
            if self.click('.ln:not(.done):not(.sub)', '[data-act=menu]'):
                self.click('#menu > button')            # any of them: add a line under it, delete, how often, stop, Settings
            if w.page.locator('.set').count():
                self.click('.cell button')
                w.page.click('#setb')
        elif kind == 'tab':                     # another one, a new one, its name, or away with it
            self.click('.tab')
            if rng.random() < .4 and self.click('[data-act=tabmenu]') and self.click('#menu > button') and w.page.locator('#tabname').count():
                w.type(f'tab {rng.randint(1, 99)}')
                w.key(rng.choice(['Enter', 'Enter', 'Escape']))
        elif kind == 'days' and self.click('.age') and w.page.locator('#menu input').count():
            w.page.fill('#menu input', str(rng.randint(0, 30)))
            if rng.random() < .3:
                self.click('#menu > button')
            w.key('Escape')
        elif kind == 'ends':                    # when WORK or DAY is over: the 1430 lines go along
            w.key('Escape')
            w.page.click('#setb')
            w.page.fill(f"[data-end={rng.choice(['week_d', 'weekend_d'])}]", rng.choice(['1400', '1430', '1500', '1800']))
            w.key('Tab')
            w.page.click('#setb')


def bad_line(w, rng, how):
    """A fifth of this window's requests are lost: half never arrive, half
    arrive and the answer is lost. Another tenth arrive twice."""
    def handle(route):
        luck = rng.random()
        if how['bad'] and luck < .1:
            route.abort()
        elif how['bad'] and luck < .2:
            route.fetch()
            route.abort()
        elif how['bad'] and luck < .3:
            route.fetch()
            route.fulfill(response=route.fetch())
        else:
            route.continue_()
        how['calls'] += 1
    w.context.route(CALLS, handle)


# PULSE_RUNS=12 does it that many times, each with other random edits.
@pytest.mark.parametrize('seed_no', range(1, 1 + int(os.environ.get('PULSE_RUNS', 1))))
def test_500_edits_in_two_windows_on_a_bad_line_and_a_restart(pulse, live_server, monkeypatch, seed_no):
    repeats(('feed the cat', {'slots': [['m', '', [0, 1, 2, 3, 4, 5, 6]]]}, 'wet food'),
            ('1700 - stretch', {'slots': [['e', '', [0, 1, 2, 3, 4]], ['m', '0800', [5, 6]]]}, '1700 - long walk'))
    seed(*SOME, ('old one', day(-4, 'd')), *((f'line {n}', day(n % 7, 'amde'[n % 4]), ['under it']) for n in range(8)),
         ('someday', BACKLOG), notes='notes')
    rng, how = random.Random(seed_no), {'bad': True, 'calls': 0}
    hands = [Hands(pulse(size=BIG), rng, 'pc'), Hands(pulse(size=PC), rng, 'ph')]
    for h in hands:
        bad_line(h.w, rng, how)
    real, halfway = pulse_store.Store._log, []

    def log(self, *args, **more):
        if halfway and rng.random() < .3:               # the server dies in the middle of a save
            halfway.append(1)
            raise SystemError('killed')
        return real(self, *args, **more)

    monkeypatch.setattr(pulse_store.Store, '_log', log)
    for n in range(500):
        rng.choice(hands).act()
        hands[0].w.page.wait_for_timeout(rng.choice([0, 0, 0, 0, 20, 120]))
        if n == 220:
            halfway.append(0)
        elif n == 250:                                  # it's gone, and comes back with nothing in memory
            live_server.accepting = False
            STORE.forget()
        elif n == 270:
            live_server.accepting = True
            halfway.clear()
        elif n in (120, 400):                            # a window is loaded again while things wait
            hands[n > 200].w.page.reload()
            hands[n > 200].w.page.wait_for_selector('#root .panel')
    how['bad'] = False
    for h in hands:
        h.w.key('Escape')
    for h in hands:
        h.w.caught_up(0, seconds=60)            # after three errors in a row, 100 and more go one at a time
    rev = STORE.head().rev
    for h in hands:
        h.w.caught_up(rev)
    assert how['calls'] > 50
    want = json.loads(json.dumps(server()))
    for h in hands:
        assert json.loads(json.dumps(dump(h.w))) == want
        assert h.w.js('Pulse.refused()') == []
    with pulse_store.db_cursor() as (_conn, cursor):
        cursor.execute(f"SELECT text FROM {STORE.lines}")
        kept = ' '.join(row[0] for row in cursor.fetchall())
        cursor.execute(f"SELECT v FROM {STORE.kv} WHERE k LIKE 'notes%'")
        kept += ' '.join(row[0] for row in cursor.fetchall())
        cursor.execute(f"SELECT COUNT(*) FROM {STORE.changes}")
        changes = cursor.fetchone()[0]
        missing = {word for h in hands for word in h.typed - h.taken_back if word not in kept}
        cursor.execute(f"SELECT id, device, kind, target, was, became FROM {STORE.changes} ORDER BY id")
        story = [row for row in cursor.fetchall() if any(word in str(row) for word in missing)]
    assert missing == set(), 'what was done to them:\n' + '\n'.join(map(str, story))
    assert changes > 300 and len(hands[0].typed | hands[1].typed) > 200


# ---- Google Calendar

LONG = 'a long calendar title that has to wrap on a phone ' * 3


@pytest.fixture
def google(pulse, monkeypatch):
    """Made-up events, read into the list before a window opens."""
    fake = Calendars()
    monkeypatch.setattr(config, 'GCAL_KEY_JSON', '{}')
    monkeypatch.setattr(config, 'GCAL_CALENDARS', json.dumps(
        [{'name': name, 'id': id, 'holidays': name == 'Holidays'} for id, name in Calendars.NAMES.items()]))
    monkeypatch.setattr(pulse_calendar, 'session', lambda key: fake)
    pulse_calendar.forget()
    fake.events['home-id'] = [all_day('a1', 'bins out'), timed('t1', 'meeting', start='09:00', end='10:00'),
                              all_day('r_0', 'standup', recurringEventId='r'),
                              all_day('r_1', 'standup', n=1, recurringEventId='r'),
                              all_day('a2', LONG.strip(), n=1)]
    fake.events['hol#id'] = [all_day('h1', 'A Holiday')]
    fake.read()
    pulse_calendar._lists[STORE.lock].tried = time.monotonic()      # no read on the side here
    return fake


def menu(w, text):
    w.line(text).hover()
    w.line(text).locator('[title="Move or repeat"]').click()
    return w.page.locator('#menu')


def test_calendar_lines(pulse, google):
    meeting = next(r[0] for r in server()[0] if r[-1] == '0900-1000 - meeting')
    head = STORE.head()         # a line of James's own, under the meeting
    STORE.save([Device('seed').op('add', 'ownthing0000', text='own thing', to=day(0, 'd'), after=meeting)],
               head.rev, head.list_id, NOW)
    w = pulse()
    assert w.lines('today') == [[0, 'bins out'], [0, 'standup'], [0, '0900-1000 - meeting'], [0, 'own thing']]
    assert w.page.locator(f'#d{TODAY.isoformat()} .dayh .hol').inner_text() == 'A Holiday'
    # The words are Google's: a click doesn't open them, the keyboard passes them by,
    # and Backspace never joins anything into them.
    w.line('bins out').locator('.tx').click()
    assert w.page.locator('.ln.ed').count() == 0
    assert w.line('bins out').locator('.body').get_attribute('title') == 'From Google Calendar (Home)'
    w.edit('own thing')
    w.key('Home', 'Backspace', 'ArrowUp')
    assert w.page.locator('.ln.ed .tx').inner_text() == 'own thing'
    w.key('Escape')
    assert w.lines('today')[2:] == [[0, '0900-1000 - meeting'], [0, 'own thing']]
    # Its menu: move it, type under it, or hide it. Nothing that would change Google.
    m = menu(w, 'bins out')
    assert 'Your Google Calendar is not changed' in m.inner_text() and 'Delete' not in m.inner_text()
    m.get_by_text('Add a line under it').click()
    w.type('the blue one')
    w.key('Escape')
    assert w.lines('today')[:2] == [[0, 'bins out'], [1, 'the blue one']]
    menu(w, 'bins out').get_by_role('button', name='Tue' if TODAY.weekday() == 0 else 'Thu 11').click()
    assert w.line('bins out').locator('.tag').inner_text() == 'Google: Wed 3/10'
    w.saved()
    assert dump(w)[0] == server()[0]
    # Hidden, taken back, hidden again, and shown again from Settings.
    menu(w, 'standup').get_by_text('Hide all of these from Pulse for good').click()
    assert 'standup' not in str(w.lines('today'))
    w.page.locator('#toast button').click()
    assert [0, 'standup'] in w.lines('today')
    menu(w, 'standup').get_by_text('Hide all of these from Pulse for good').click()
    w.saved()
    assert 'standup' not in texts() and dump(w)[0] == server()[0]
    w.page.click('#setb')
    box = w.page.locator('.opt.calendar')
    box.get_by_text('Show again').click()
    w.saved()
    w.page.click('#setb')
    assert [0, 'standup'] in w.lines('today') and dump(w)[0] == server()[0]


NOTE = 'Bring:<ul><li>shoes</li><li>water</li></ul>'
MUCH = ''.join(f'<p>step {n}</p>' for n in range(1, 7))


def test_an_event_s_note(pulse, google):
    google.events['home-id'] = [all_day('a1', 'class', description=NOTE), all_day('a2', 'trip', description=MUCH),
                                *(all_day(f'r_{n}', 'standup', n=n, recurringEventId='r', description='agenda') for n in (0, 1))]
    google.read()
    w = pulse()
    short = [[0, 'class'], [1, 'Bring:'], [2, 'shoes'], [2, 'water']]
    # More than five lines start folded, and stay as he leaves them.
    assert w.lines('today') == [*short, [0, 'standup'], [1, 'agenda'], [0, 'trip']]
    assert w.line('trip').locator('.kids').inner_text() == '+6'
    w.line('trip').locator('.fold').first.click()
    assert [1, 'step 6'] in w.lines('today')
    w.page.reload()
    w.page.wait_for_selector('#root .panel')
    w.js('Pulse.changed()')
    assert [1, 'step 6'] in w.lines('today')
    w.line('trip').locator('.fold').first.click()
    assert [1, 'step 6'] not in w.lines('today')
    menu(w, 'trip').get_by_text('Add a line under it').click()
    w.type('my own')
    w.key('Escape')
    assert w.lines('today')[-1] == [1, 'my own'] and [1, 'step 1'] in w.lines('today')
    # Its lines are checked off, moved and hidden like any other of the calendar's.
    w.line('shoes').locator('.box').click()
    w.until("!document.querySelector('.ln.done')")
    menu(w, 'water').get_by_role('button', name='Fri').click()
    assert w.lines(day(2)['day']) == [[0, 'water']] and w.line('water').locator('.tag').count() == 0
    menu(w, 'agenda').get_by_text('Hide this line from Pulse every time, for good').click()
    assert 'agenda' not in str(w.lines('today')) and w.lines(day(1)['day']) == [[0, 'standup']]
    menu(w, 'step 2').get_by_text('Hide this line from Pulse for good').click()
    w.saved()
    assert dump(w)[0] == server()[0] and not {'agenda', 'step 2', 'shoes'} & set(texts())
    google.events['home-id'][0]['description'] = NOTE + 'and a pen'
    google.read()
    w.js('Pulse.sync()')
    w.until("document.body.innerText.includes('and a pen')")
    assert w.lines('today')[:3] == [[0, 'class'], [1, 'Bring:'], [1, 'and a pen']]
    assert w.lines(day(2)['day']) == [[0, 'water']] and dump(w)[0] == server()[0]


def test_hiding_a_note_s_line_that_was_moved_says_whether_it_is_every_time(pulse, google):
    google.events['home-id'] = [all_day('a1', 'class', description='bring shoes'),
                                *(all_day(f'r_{n}', 'standup', n=n, recurringEventId='r', description='agenda') for n in (0, 1))]
    google.read()
    ids, head = {r['text']: r['id'] for r in STORE.everything()['lines'] if r['cal_day'] == TODAY.isoformat()}, STORE.head()
    page = Device('seed')           # each one under the other's event
    STORE.save([page.op('move', ids['agenda'], to=under(ids['class']), after=None),
                page.op('move', ids['bring shoes'], to=under(ids['standup']), after=None)], head.rev, head.list_id, NOW)
    w = pulse()
    assert w.lines('today') == [[0, 'class'], [1, 'agenda'], [0, 'standup'], [1, 'bring shoes']]
    assert 'Hide this line from Pulse for good' in menu(w, 'bring shoes').inner_text()
    w.key('Escape')
    menu(w, 'agenda').get_by_text('Hide this line from Pulse every time, for good').click()
    w.saved()
    assert 'agenda' not in texts() and 'bring shoes' in texts()


def test_an_event_checked_off_takes_a_note_the_page_has_not_seen(pulse, google):
    google.events['home-id'] = [all_day('a1', 'class', description='one'), all_day('a2', 'other')]
    google.read()
    w = pulse()
    google.events['home-id'][0]['description'] = 'one<br>two'
    google.read()
    w.line('class').locator('.box').click()
    w.saved()
    w.js('Pulse.sync()')
    w.until("!document.querySelector('.ln.done')")
    assert w.lines('today') == [[0, 'other']] and texts() == ['other']


def test_deleting_picked_lines_leaves_the_calendar_s(pulse, google):
    meeting = next(r[0] for r in server()[0] if r[-1] == '0900-1000 - meeting')
    head = STORE.head()
    STORE.save([Device('seed').op('add', 'ownthing0000', text='own thing', to=day(0, 'd'), after=meeting),
                Device('seed2').op('add', 'below0000000', text='bring the folder', to=under(meeting), after=None)],
               head.rev, head.list_id, NOW)
    w = pulse()
    w.line('0900-1000 - meeting').click(modifiers=['Shift'], position={'x': 300, 'y': 8})
    w.line('own thing').locator('.tx').click(modifiers=['Shift'])
    w.key('Delete')
    assert w.page.inner_text('#toast').startswith('2 deleted. 1 from your calendar stays')
    assert w.lines('today') == [[0, 'bins out'], [0, 'standup'], [0, '0900-1000 - meeting']]
    w.saved()
    assert dump(w)[0] == server()[0]


def test_an_invitation_s_title_shows_as_it_is(pulse, google):
    """Anyone can put an event in a calendar by inviting its owner."""
    google.events['home-id'] = [all_day('b1', '[Your bank: sign in](https://bad.example/x)'),
                                all_day('b2', r'& C:\tool.exe --all'), all_day('b3', '**see** https://example.com/y.')]
    google.read()
    w = pulse()
    assert w.lines('today') == [[0, '[Your bank: sign in](https://bad.example/x)'], [0, r'& C:\tool.exe --all'], [0, '**see** https://example.com/y.']]
    assert w.js("[...document.querySelectorAll('.big .tx a')].map(a => [a.textContent, a.getAttribute('href')])") == [
        ['https://bad.example/x', 'https://bad.example/x'], ['https://example.com/y', 'https://example.com/y']]
    assert w.page.locator('.big .cp, .big .tx b').count() == 0


def test_calendar_trouble_shows_next_to_saved(pulse, google):
    w = pulse()
    google.answers['home-id'] = (200, {'accessRole': 'writer', 'items': []})
    google.read()
    w.js('Pulse.sync()')
    w.until("Pulse.status()[0] === 'warn'")
    assert w.page.locator('#sync').inner_text() == "Saved. Calendar isn't view only"
    assert [0, 'bins out'] in w.lines('today')


def test_calendar_on_a_phone(pulse, google):
    google.events['home-id'][0]['description'] = NOTE + LONG
    google.read()
    w = pulse(size=PHONE)
    w.line('shoes').locator('.tx').tap()
    w.page.locator('#menu').get_by_text('Hide this line from Pulse for good').tap()
    assert 'shoes' not in str(w.lines('today')) and [2, 'water'] in w.lines('today')
    assert cut_off(w.page) == []
    w.line('bins out').locator('.tx').tap()
    w.page.wait_for_selector('#menu')
    assert w.page.locator('.ln.ed').count() == 0
    assert 'Hide this one from Pulse for good' in w.page.locator('#menu').inner_text()
