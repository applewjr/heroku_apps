"""Pulse's repeats (functions/pulse_repeats.py and tidy() in pulse_ops.py): on
which days a line is due, what a missed one does the next day, and above all
that nothing James typed goes missing in any of it. Made-up lines only.

tests/browser/test_pulse_page.py checks that the page works them out the same.
"""

import json
import random
from datetime import date, datetime, timedelta, timezone

import pytest

from functions import pulse_days, pulse_ops, pulse_repeats, pulse_store
from pulse_fakes import (BACKLOG, DUE, NOW, RULE_PLACE, TODAY, Device, Lite, MySQL, day, random_op, random_rule, under)

STORE = pulse_store.PRACTICE
ALL, WEEKDAYS = [0, 1, 2, 3, 4, 5, 6], [0, 1, 2, 3, 4]


# ---- when it's due

@pytest.mark.parametrize('fields, start, days, expected', DUE)
def test_the_days_a_repeat_is_due(fields, start, days, expected):
    rule = pulse_ops.read_rule(fields)
    start = date.fromisoformat(start)
    found = [f"{d.month}/{d.day}" + ''.join(' ' + slot for slot, _, _ in slots if len(slots) > 1 or slot != 'e')
             for d in (start + timedelta(n) for n in range(days)) if (slots := pulse_days.slots_on(rule, d))]
    assert found == expected.split(', ')


@pytest.mark.parametrize('fields', [
    {'how': 'yearly'}, {'how': 'week2'}, {'how': 'day', 'month_part': 'e'}, {'how': 'day', 'month_part': 'e', 'month_day': 0},
    {'how': 'day', 'month_part': 'e', 'month_day': 32}, {'how': 'day', 'month_day': 3}, {'how': 'last'},
    {'how': 'nth', 'month_part': 'e', 'month_nth': 5, 'month_wd': 1}, {'how': 'nth', 'month_part': 'e', 'month_nth': 1},
    {'slots': [['a', '', [1]]]}, {'slots': [['e', '25', [1]]]}, {'slots': [['e', '', [7]]]}, {'slots': [['e', '', ['1']]]},
    {'slots': 'x'}, {'slots': [[]]}, {'slots': [['e', '', []]] * 13}, {'if_missed': 'x'}, {'starts': 'soon', 'how': 'week2'},
    {'ends': 5}, {'how': ['week']}, {'month_day': True}, {'slots': [[['e'], '', [1]]]}, {'month_nth': True}, {'month_nth': 0},
    {'how': 'nth', 'month_part': 'e', 'month_nth': True, 'month_wd': 1},
    {'how': 'nth', 'month_part': 'e', 'month_nth': 1.0, 'month_wd': 1}])
def test_what_is_no_way_to_repeat_is_refused(fields):
    with pytest.raises(pulse_ops.Refused):
        pulse_ops.read_rule(fields)


# ---- the lines it makes

class List:
    """The practice list on a fake database, with a clock: new() is a line or a
    repeat, go(n) the first look n days later, day() what one day shows."""

    def __init__(self):
        self.now, self.device, self.n, self.rev = NOW, Device('pc'), 0, 0

    @property
    def today(self):
        return pulse_days.today_at(self.now)

    def save(self, *ops):
        head = STORE.head()
        answer = STORE.save(list(ops), head.rev, head.list_id, self.now)
        assert all(r['ok'] for r in answer['results']), answer['results']
        return ops[-1]

    def do(self, kind, line=None, **more):
        return self.save(self.device.op(kind, line, at=self.now, **more))

    def new(self, text, to, subs=(), after=None, **rule):
        """A line, or with `slots` or `how` a repeat."""
        ops, ids = [], []

        def add(text, to, subs, after):
            self.n += 1
            ids.append(f'line{self.n:06}')
            ops.append(self.device.op('add', ids[-1], at=self.now, text=text, to=to, after=after))
            me, last = ids[-1], None
            for sub in subs:
                words, below = (sub, ()) if isinstance(sub, str) else sub
                last = add(words, under(me), below, last)
            return me

        me = add(text, to, subs, after)
        if rule:
            ops.append(self.device.op('rule', me, at=self.now, set=rule))
        self.save(*ops)
        return me

    def repeat(self, text, slots=None, subs=(), after=None, **rule):
        return self.new(text, RULE_PLACE, subs, after, slots=slots or [['e', '', ALL]], **rule)

    def go(self, days, hour=12):
        self.now += timedelta(days)
        STORE.state(0, '', self.now)
        return self

    def rows(self):
        return {r['id']: r for r in STORE.everything()['lines']}

    def tree(self, n=0, part=None):
        """What a day shows (n days from today), as nested words. '+2' after a
        line: two missed ones are folded under it."""
        rows, today = self.rows().values(), self.today
        want = (today + timedelta(n)).isoformat()

        def words(row):
            kids = [words(k) for k in ordered(r for r in rows if r['parent'] == row['id'] and r['state'] == 'open')]
            missed = len(self.missed(row, rows))
            text = row['text'] + (f' +{missed}' if missed else '')
            return [text, kids] if kids else text

        def ordered(some):
            return sorted(some, key=lambda r: ('amde'.index(r['part'] or 'a'), r['pos'], r['id']))

        return [words(r) for r in ordered(r for r in rows if r['place'] == 'day' and r['state'] == 'open' and part in (None, r['part'])
                                          and max(r['day'], today.isoformat()) == want)]

    def missed(self, row, rows):
        found = set()
        for r in rows:
            if r['state'] == 'miss' and r['parent'] == row['id']:
                found |= {r['series_day']} | self.missed(r, rows)
        return found

    def find(self, text, n=0):
        """The id of the open line with these words, on a day."""
        want = (self.today + timedelta(n)).isoformat()
        rows = self.rows()
        found = []
        for r in rows.values():
            top = r
            while top['place'] == 'sub' and top['parent'] in rows:
                top = rows[top['parent']]
            if (r['state'] == 'open' and r['text'] == text and top['place'] == 'day' and top['state'] == 'open'
                    and max(top['day'], self.today.isoformat()) == want):
                found.append(r['id'])
        assert len(found) == 1, (text, found)
        return found[0]


@pytest.fixture(params=['lite', 'mysql'])
def db(request, tmp_path, monkeypatch):
    if request.param == 'mysql' and not MySQL.running():
        pytest.skip('no throwaway MySQL on 127.0.0.1:33999')
    base = Lite(tmp_path) if request.param == 'lite' else MySQL()
    monkeypatch.setattr(pulse_store, 'db_cursor', base.cursor)
    STORE.forget()

    def quiet(check, e):
        raise e         # what the list can do without must still work in a test

    monkeypatch.setattr(pulse_store, 'alert', quiet)
    yield base
    STORE.forget()
    base.drop()


@pytest.fixture
def todo(tmp_path, monkeypatch):
    base = Lite(tmp_path)
    monkeypatch.setattr(pulse_store, 'db_cursor', base.cursor)
    monkeypatch.setattr(pulse_store, 'alert', lambda check, e: (_ for _ in ()).throw(e))
    STORE.forget()
    yield List()
    STORE.forget()


def test_a_repeat_fills_two_weeks(db):
    todo = List()
    todo.repeat('sweep', [['m', '', [2, 4]]], ['the hall', ['the stairs', ['both']]])
    line = ['sweep', ['the hall', ['the stairs', ['both']]]]
    assert [n for n in range(-1, 20) if todo.tree(n) == [line]] == [0, 2, 7, 9]      # TODAY is a Wednesday
    assert all(r['part'] == 'm' for r in todo.rows().values() if r['place'] == 'day')
    # One more day each day, and none twice.
    todo.go(1)
    todo.go(6)
    assert [n for n in range(20) if todo.tree(n, 'm') and n] == [2, 7, 9]
    assert STORE.state(STORE.head().rev, '', todo.now) is None


def test_the_order_of_settings_is_the_order_of_the_day(todo):
    a = todo.repeat('a')
    b = todo.repeat('1800 - b', after=a)
    c = todo.repeat('c', after=b)
    d = todo.repeat('1700 - d', after=c)
    assert todo.tree(1) == ['a', '1700 - d', 'c', '1800 - b']          # the timed ones trade places
    # A new one goes in where it belongs, on days that are filled already too.
    todo.repeat('e', after=c)
    assert todo.tree(1) == todo.tree(13) == ['a', '1700 - d', 'c', 'e', '1800 - b']
    todo.do('move', a, to=RULE_PLACE, after=d)
    assert todo.tree(1) == ['1700 - d', 'c', 'e', '1800 - b', 'a']
    assert todo.tree(0)[0] == 'a'                                      # today is never re-sorted
    # What was put on a day by hand stays where it was put, and so does the order it was given.
    todo.new('mine', day(2), after=todo.find('e', 2))
    todo.do('move', todo.find('c', 2), to=day(2), after=None)
    todo.repeat('f', after=d)
    assert todo.tree(2) == ['c', '1700 - d', 'e', 'mine', '1800 - b', 'f', 'a']


def test_a_timed_repeat_goes_between_the_appointments_put_there_before_it(todo):
    gym = todo.repeat('1700 - gym')
    todo.repeat('read', after=gym)
    dinner = todo.new('1900 - dinner', day(20))
    todo.new('1600 - dentist', day(20), after=None)
    todo.new('no time', day(20), after=dinner)
    todo.go(10)                                                        # now that day gets its repeats
    assert todo.tree(10) == ['1600 - dentist', '1700 - gym', 'read', '1900 - dinner', 'no time']
    todo.repeat('2000 - tea', after=gym)                               # and one made later
    assert todo.tree(10) == ['1600 - dentist', '1700 - gym', 'read', '1900 - dinner', '2000 - tea', 'no time']


def test_twice_a_day_each_at_its_own_time(todo):
    todo.repeat('1700 - stretch', [['m', '0800', [5, 6]], ['e', '', WEEKDAYS], ['d', '', [5, 6]]], ['1700 - squats', 'slowly', '0900 - rest'])
    evening = ['1700 - stretch', ['1700 - squats', 'slowly', '0900 - rest']]
    assert todo.tree(0) == [evening]
    assert todo.tree(3) == [['0800 - stretch', ['0800 - squats', 'slowly', '0900 - rest']], evening]
    todo.repeat('vitamins', [['m', '0700', ALL], ['e', '2100', ALL]])
    assert '0700 - vitamins' in todo.tree(1) and '2100 - vitamins' in todo.tree(1)


def test_changing_a_repeat_changes_the_days_ahead(todo):
    it = todo.repeat('sweep', [['e', '', ALL]], ['hall', 'stairs'])
    todo.do('check', todo.find('sweep', 1))
    todo.do('remove', todo.find('sweep', 2))
    note = todo.new('ask first', under(todo.find('sweep', 3)))
    todo.do('text', todo.find('sweep', 4), text='sweep twice', over=0)
    todo.do('move', todo.find('sweep', 5), to=day(6, 'd'), after=None)
    # Other words, and another sub line: in every copy left alone or only written under.
    todo.do('text', it, text='mop', over=99)
    todo.do('remove', next(r['id'] for r in todo.rows().values() if r['text'] == 'stairs' and r['parent'] == it))
    todo.new('kitchen', under(it))
    assert todo.tree(0) == todo.tree(7) == [['mop', ['kitchen', 'hall']]]
    assert [todo.tree(1), todo.tree(2)] == [[], []]                         # done, and removed
    assert todo.tree(3)[0][0] == 'mop' and 'ask first' in todo.tree(3)[0][1]
    assert todo.tree(4) == [['sweep twice', ['hall', 'stairs']]]            # typed by hand now
    # Only on Saturdays, in the morning.
    todo.do('rule', it, set={'slots': [['m', '', [5]]]})
    assert [n for n in range(14) if todo.tree(n)] == [3, 4, 6, 10]          # the note, the hand-typed words, the one that was moved, and next Saturday
    assert todo.tree(10, 'm') and todo.tree(3, 'm') and todo.rows()[note]['state'] == 'open'
    # Back to every evening: none twice, and the checked and removed ones stay away.
    todo.do('rule', it, set={'slots': [['e', '', ALL]]})
    assert [n for n in range(14) if not todo.tree(n)] == [1, 2, 5]
    assert all(len(todo.tree(n)) <= 1 for n in range(14) if n != 6) and len(todo.tree(6)) == 2


def test_many_times_a_day_keep_the_order_of_settings(todo):
    todo.repeat('drink', [['e', '', ALL] for _ in range(11)])
    added = [r for r in todo.rows().values() if r['place'] == 'day' and r['day'] == (todo.today + timedelta(1)).isoformat()]
    assert [r['slot'] for r in sorted(added, key=lambda r: r['pos'])] == ['e'] + [f'e{n}' for n in range(2, 12)]


def test_a_new_sub_line_goes_after_the_one_with_words_typed_in(todo):
    it = todo.repeat('sweep', subs=['hall', 'stairs'])
    todo.do('text', todo.find('stairs', 2), text='stairs, both', over=0)
    todo.do('check', todo.find('stairs', 3))
    todo.do('text', todo.find('stairs', 4), text='stairs, later', over=0)
    todo.do('move', todo.find('stairs, later', 4), to=BACKLOG, after=None)
    stairs = next(r['id'] for r in todo.rows().values() if r['text'] == 'stairs' and r['parent'] == it)
    todo.new('attic', under(it), after=stairs)
    assert todo.tree(1) == [['sweep', ['hall', 'stairs', 'attic']]]
    assert todo.tree(2) == [['sweep', ['hall', 'stairs, both', 'attic']]]
    assert todo.tree(3) == todo.tree(4) == [['sweep', ['hall', 'attic']]]


def test_a_stopped_repeat_leaves_today_alone(todo):
    it = todo.repeat('sweep', subs=['hall'])
    todo.new('note', under(todo.find('sweep', 2)))
    gone = todo.do('remove', it)
    assert [n for n in range(14) if todo.tree(n)] == [0, 2]
    todo.do('restore', undoes=gone['id'])
    assert [len(todo.tree(n)) for n in range(14)] == [1] * 14
    assert todo.tree(1) == [['sweep', ['hall']]]
    # From the menu of a line: that line stays, as an ordinary one.
    friday = todo.find('sweep', 5)
    todo.save(todo.device.op('rule', it, apart=[friday, todo.rows()[friday] and next(
        r['id'] for r in todo.rows().values() if r['parent'] == friday)]), todo.device.op('remove', it))
    assert [n for n in range(14) if todo.tree(n)] == [0, 2, 5] and todo.rows()[friday]['own'] == 1
    todo.go(6)
    assert ['sweep', ['hall']] in todo.tree(0) and len(todo.tree(0)) == 2       # that one, and today's from then with its note


def test_an_ordinary_line_becomes_the_first_of_a_repeat(todo):
    line = todo.new('1700 - call', day(2), ['number', 'reason'])
    subs = sorted((r for r in todo.rows().values() if r['parent'] == line), key=lambda r: r['pos'])
    ops = [todo.device.op('add', 'templat1', text='1700 - call', to=RULE_PLACE, after=None)]
    ops += [todo.device.op('add', f'templat{n + 2}', text=r['text'], to=under('templat1'), after=f'templat{n + 1}' if n else None)
            for n, r in enumerate(subs)]
    ops.append(todo.device.op('rule', 'templat1', set={'slots': [['e', '', [4]]]}, first=line,
                              subs={r['id']: f'templat{n + 2}' for n, r in enumerate(subs)}))
    todo.save(*ops)
    assert [n for n in range(14) if todo.tree(n)] == [2, 9] and todo.tree(2) == todo.tree(9) == [['1700 - call', ['number', 'reason']]]
    assert todo.find('1700 - call', 2) == line
    todo.do('text', 'templat3', text='the reason', over=99)
    assert todo.tree(2) == todo.tree(9) == [['1700 - call', ['number', 'the reason']]]
    # Undone, it's an ordinary line again and the others are gone.
    todo.save(todo.device.op('rule', 'templat1', apart=[line, *(r['id'] for r in subs)]), todo.device.op('remove', 'templat1'))
    assert [n for n in range(14) if todo.tree(n)] == [2]


@pytest.mark.parametrize('part', ['a', 'm', 'd', 'e'])
def test_a_line_made_to_repeat_on_days_that_are_not_today_stays(todo, part):
    todo.go(3)                                                              # a Saturday
    line = todo.new('call', {**day(3, part)}, ['number'])
    sub = next(r['id'] for r in todo.rows().values() if r['parent'] == line)
    todo.save(todo.device.op('add', 'templat1', at=todo.now, text='call', to=RULE_PLACE, after=None),
              todo.device.op('add', 'templat2', at=todo.now, text='number', to=under('templat1'), after=None),
              todo.device.op('rule', 'templat1', at=todo.now, set={'slots': [['m', '', WEEKDAYS]]}, first=line, subs={sub: 'templat2'}))
    assert [n for n in range(9) if todo.tree(n)] == [0, 2, 3, 4, 5, 6] and todo.tree() == [['call', ['number']]]
    assert todo.find('call') == line and todo.rows()[line]['own'] == 1
    todo.save(todo.device.op('rule', 'templat1', at=todo.now, apart=[line, sub]), todo.device.op('remove', 'templat1', at=todo.now))
    assert [n for n in range(14) if todo.tree(n)] == [0]


def test_undo_opens_a_copy_that_was_taken_off(todo):
    it = todo.repeat('sweep', subs=['hall'])
    copy = todo.find('sweep', 2)
    sub = next(r['id'] for r in todo.rows().values() if r['parent'] == copy)
    todo.do('rule', it, set={'slots': [['e', '', []]]})
    assert todo.tree(2) == []
    todo.do('rule', it, apart=[copy, sub])
    assert todo.tree(2) == [['sweep', ['hall']]] and todo.find('sweep', 2) == copy and todo.rows()[copy]['series'] is None


# ---- the next day

def test_a_missed_one_folds_into_the_next(db):
    todo = List()
    todo.repeat('sweep', subs=['hall'])
    first = todo.find('sweep')
    todo.go(1)
    assert todo.tree() == [['sweep +1', ['hall']]]
    todo.go(2)
    assert todo.tree() == [['sweep +3', ['hall']]] and todo.rows()[first]['state'] == 'miss'
    # Checking it off is done with all of them. Undo brings the count back.
    checked = todo.do('check', todo.find('sweep'))
    assert todo.tree() == []
    todo.do('uncheck', undoes=checked['id'])
    assert todo.tree() == [['sweep +3', ['hall']]]
    todo.do('check', todo.find('sweep'))
    todo.go(1)
    assert todo.tree() == [['sweep', ['hall']]]


def test_a_weekly_one_is_carried_until_its_next_day(todo):
    todo.repeat('sweep', [['e', '', [2]]])
    for _ in range(6):
        todo.go(1)
        assert todo.tree() == ['sweep']
    todo.go(1)
    assert todo.tree() == ['sweep +1']


def test_one_set_to_be_let_go_is_gone_the_next_day(todo):
    it = todo.repeat('sweep', if_missed='drop')
    todo.go(1)
    assert todo.tree() == ['sweep']
    todo.new('still to do', under(todo.find('sweep')))
    todo.go(1)
    assert todo.tree() == [['sweep +1', ['still to do']]]       # something was written under it, so it stays
    todo.do('rule', it, set={'slots': [['e', '', [5]]]})        # today is a Friday
    todo.go(1)
    todo.go(1)
    assert todo.tree() == [['sweep +2', ['still to do']]]


def test_what_was_typed_stays_in_view_as_the_days_go_by(todo):
    """A note under every kind of line, and changed words, after 1, 7 and 14 days."""
    todo.repeat('daily', subs=[['pack', ['towel']], 'leave'])
    todo.repeat('dropped', if_missed='drop')
    todo.repeat('weekly', [['e', '', [2]]])
    ended = todo.repeat('ended')
    todo.new('once', day())
    for text in ('daily', 'dropped', 'weekly', 'ended', 'once'):
        todo.new(f'note on {text}', under(todo.find(text)))
    todo.new('note on pack', under(todo.find('pack')))
    todo.do('text', todo.find('leave'), text='leave early', over=0)
    todo.do('remove', ended)
    changed = todo.repeat('changed')
    todo.do('text', todo.find('changed'), text='changed by hand', over=0)
    todo.do('check', todo.find('towel'))
    notes = ['note on daily', 'note on dropped', 'note on weekly', 'note on ended', 'note on once', 'note on pack', 'leave early', 'changed by hand']
    for days in (1, 6, 7):
        todo.go(days)
        shown = json.dumps(todo.tree())
        assert [shown.count(json.dumps(n)) for n in notes] == [1] * len(notes), shown
    tree = {t[0] if isinstance(t, list) else t: t[1] if isinstance(t, list) else [] for t in todo.tree()}
    assert next(v for k, v in tree.items() if k.startswith('daily')) == [['pack', ['towel', 'note on pack']], 'leave', 'note on daily', 'leave early']
    assert 'changed by hand' in tree and any(k.startswith('changed +') or k == 'changed' for k in tree), changed


def test_a_note_in_a_sub_line_that_is_gone_brings_the_sub_line_along(todo):
    todo.repeat('swim', subs=[['pack', ['towel']]])
    todo.new('and goggles', under(todo.find('pack')))
    todo.do('check', todo.find('pack', 1))
    todo.go(1)
    assert todo.tree() == [['swim +1', [['pack', ['and goggles', 'towel']]]]]


def test_one_moved_to_another_day_moves_alone(todo):
    it = todo.repeat('trash', [['e', '', [3]]])
    todo.do('move', todo.find('trash', 1), to=day(2), after=None)
    assert [n for n in range(14) if todo.tree(n)] == [2, 8]
    todo.do('rule', it, set={'slots': [['m', '', [3]]]})
    assert [n for n in range(14) if todo.tree(n)] == [2, 8]             # put there by hand, so it stays
    todo.go(2)
    assert todo.tree() == ['trash']
    # Put off with older ones folded in it, it takes them along.
    todo.repeat('sweep')
    todo.go(1)
    todo.do('move', todo.find('sweep'), to={'place': 'day', 'day': (todo.today + timedelta(3)).isoformat(), 'part': 'e'}, after=None)
    assert 'sweep' not in str(todo.tree()) and 'sweep +1' in todo.tree(3)


def test_a_copy_put_elsewhere_is_his(todo):
    it = todo.repeat('sweep', subs=['hall'])
    list_ = todo.new('house', day(1))
    todo.do('move', todo.find('sweep', 1), to=under(list_), after=None)
    todo.do('move', todo.find('sweep', 2), to=BACKLOG, after=None)
    todo.do('move', todo.find('hall', 3), to=day(3), after=None)
    todo.do('text', it, text='mop', over=99)
    todo.do('rule', it, set={'slots': [['e', '', [0]]]})
    assert todo.tree(1) == [['house', [['sweep', ['hall']]]]]
    assert [r['text'] for r in todo.rows().values() if r['place'] == 'backlog'] == ['sweep']
    assert todo.tree(3) == ['hall']


def test_done_or_moved_offline_before_the_day_turned(todo):
    """The phone's changes from last night arrive after the server's new day."""
    todo.repeat('sweep', subs=['hall'])
    monday = todo.find('sweep')
    todo.go(1)
    todo.do('check', monday)
    assert todo.tree() == [['sweep', ['hall']]]                         # today's, with nothing missed
    todo.go(1)
    yesterday = next(r['id'] for r in todo.rows().values() if r['state'] == 'miss')
    todo.new('typed last night', under(yesterday))
    assert todo.tree() == [['sweep +1', ['hall', 'typed last night']]]
    todo.do('text', yesterday, text='sweep the yard', over=0)
    assert sorted(map(str, todo.tree())) == sorted(map(str, [['sweep', ['hall', 'typed last night']], ['sweep the yard', ['hall']]]))
    todo.go(1)
    late = next(r['id'] for r in todo.rows().values() if r['state'] == 'miss')
    todo.do('move', late, to=day(9), after=None)
    assert '+' not in str(todo.tree())


def test_a_device_that_is_behind_brings_back_what_it_changes(todo):
    """The repeat was changed on the PC while the phone still showed its lines."""
    it = todo.repeat('sweep', subs=['hall'])
    moved, typed, below = todo.find('sweep', 1), todo.find('sweep', 2), todo.find('hall', 3)
    todo.do('rule', it, set={'slots': []})
    todo.do('move', moved, to=BACKLOG, after=None)
    todo.do('text', typed, text='sweep twice', over=0)
    todo.new('note', under(below))
    assert [todo.tree(n) for n in range(1, 5)] == [[], [['sweep twice', ['hall']]], [['sweep', [['hall', ['note']]]]], []]
    assert [r['state'] for r in todo.rows().values() if r['parent'] == moved] == ['open']


def test_undo_makes_a_copy_untouched_again(todo):
    it = todo.repeat('sweep')
    line = todo.find('sweep', 1)
    todo.do('text', line, text='sweep!', over=0)
    todo.do('text', line, text='sweep', over=99, own=0)
    todo.do('move', line, to=BACKLOG, after=None)
    todo.do('move', line, to=day(1), after=None, own=0)
    todo.do('rule', it, set={'slots': [['e', '', [6]]]})
    assert todo.tree(1) == []


@pytest.mark.parametrize('away', [1, 5, 13, 14, 30])
def test_after_days_away_every_repeat_is_there_once(todo, away):
    for n, slots in enumerate([[['e', '', ALL]], [['m', '', [0, 3]]], [['d', '', [6]], ['m', '', [6]]]]):
        todo.repeat(f'r{n}', slots)
    todo.new('mine', day())
    todo.go(away)
    shown = [t.split(' +')[0] for t in todo.tree()]
    assert 'mine' in shown and shown.count('r0') == 1 and shown.count('r1') <= 1 and shown.count('r2') <= 2
    assert [t for n in range(1, 14) for t in todo.tree(n)].count('r0') == 13


@pytest.mark.parametrize('start', ['2027-03-12T20:00', '2027-11-05T20:00', '2026-12-30T20:00', '2028-02-27T20:00'])
def test_clock_changes_new_year_and_leap_day(todo, start):
    todo.now = datetime.fromisoformat(start + '+00:00')
    todo.repeat('daily')
    todo.repeat('last', how='last', month_part='m')
    for n in range(5):
        shown = todo.tree()
        assert shown.count('daily') == 1, n
        last = (todo.today + timedelta(1)).day == 1
        assert ('last' in str(shown)) == last
        todo.do('check', todo.find('daily'))
        if last:
            todo.do('check', todo.find('last'))
        todo.now += timedelta(1)
        STORE.state(0, '', todo.now)


def test_the_list_works_when_the_repeats_do_not(todo, monkeypatch):
    """A fault in filling the days must not cost a word James types."""
    told = []
    monkeypatch.setattr(pulse_store, 'alert', lambda check, e: told.append((check, type(e).__name__)))
    it = todo.repeat('sweep')
    monkeypatch.setattr(pulse_repeats, 'refill', lambda *args: 1 / 0)
    todo.new('typed', day())
    todo.do('text', it, text='mop', over=99)
    assert told == [('pulse_repeats_failed', 'ZeroDivisionError')]
    todo.go(1)
    assert told[-1] == ('pulse_new_day_failed', 'ZeroDivisionError')
    todo.new('typed too', day(1))
    assert {'typed', 'typed too'} <= set(todo.tree())
    monkeypatch.undo()


# ---- whatever happens

@pytest.mark.parametrize('seed', range(10))
def test_random_changes_and_days_lose_nothing(todo, seed, monkeypatch):
    """Two devices change lines and repeats at random while days go by."""
    ids = random.Random(seed)       # the server's own, so a seed always does the same
    monkeypatch.setattr(pulse_ops.secrets, 'token_hex', lambda n: f'{ids.getrandbits(n * 8):0{n * 2}x}')
    rng, pc, phone = random.Random(seed), Device('desk'), Device('phone')
    lines, repeats = [todo.new('start', day())], []
    for n in range(4):
        repeats.append(todo.repeat(f'repeat {n}', subs=[f'sub {n}']))
    for _ in range(60):
        rows = todo.rows()
        lines += [id for id in rows if id not in lines]
        ops = []
        for _ in range(rng.randint(1, 5)):
            device = rng.choice([pc, phone])
            op = random_rule(rng, device, repeats, lines) if rng.random() < .2 else random_op(
                rng, device, lines, {id: r['text_rev'] for id, r in rows.items()}, todo.today)
            ops.append(op)
            if op['kind'] == 'add' and op['to'] == RULE_PLACE:
                repeats.append(op['line'])
        head, before = STORE.head(), every_line()
        done = [op for op, result in zip(ops, STORE.save(ops, head.rev, head.list_id, todo.now)['results']) if result['ok']]
        after = every_line()
        for op in {op.get('line'): op for op in done if op['kind'] in ('add', 'text')}.values():
            assert any(op['text'] in r['text'] for r in after.values()), (seed, op)
        his_stay(before, after, done)
        if rng.random() < .3:
            todo.now += timedelta(rng.choice([1, 1, 2, 8]))
            STORE.state(0, '', todo.now)
            his_stay(after, every_line(), [])
        check_sound(todo, seed)


def every_line():
    with pulse_store.db_cursor() as (_conn, cursor):
        cursor.execute(f"SELECT {', '.join(pulse_store.COLUMNS)} FROM {STORE.lines}")
        return {row[0]: dict(zip(pulse_store.COLUMNS, row)) for row in cursor.fetchall()}


def his_stay(before, after, ops):
    """A line James wrote changes, and closes, only by hand."""
    kinds, touched = {op['kind'] for op in ops}, {op.get('line') for op in ops}
    for id, old in before.items():
        if not old['own']:
            continue
        assert after[id]['text'] == old['text'] or id in touched, old
        if old['state'] == 'open':
            assert after[id]['state'] == 'open' or kinds & {'check', 'remove'}, old


def check_sound(todo, seed):
    rows, today = todo.rows(), todo.today.isoformat()
    shown = {}
    for row in rows.values():
        up, steps = row, 0
        while row['state'] in pulse_ops.LIVE and up['parent']:
            up, steps = rows[up['parent']], steps + 1
            assert up['state'] in pulse_ops.LIVE and steps < 500, (seed, row)
        if row['state'] == 'miss':
            assert row['place'] == 'day' and row['parent'], (seed, row)
        # What was typed is never under something folded away.
        if row['state'] == 'open' and row['own']:
            up = row
            while up['parent']:
                up = rows[up['parent']]
                assert up['state'] == 'open', (seed, row)
        if row['state'] == 'open' and row['place'] == 'day' and row['series'] and not row['own'] and row['day'] <= today >= row['series_day']:
            shown.setdefault((row['series'], row['slot']), []).append(row)
    assert all(len({r['series_day'] for r in some}) == 1 for some in shown.values()), seed


# ---- putting a list back

def test_a_file_gives_back_the_same_list_repeats_and_all(db):
    todo = List()
    it = todo.repeat('sweep', [['e', '', ALL]], ['hall'])
    todo.repeat('drop it', [['m', '0700', [3, 5]]], if_missed='drop')
    todo.new('mine', day(), ['with a note'])
    todo.new('later', day(20))
    todo.go(2)
    todo.do('check', todo.find('0700 - drop it', 1))
    todo.do('remove', todo.find('sweep', 3))
    todo.do('text', todo.find('sweep', 4), text='sweep twice', over=0)
    todo.new('note', under(todo.find('hall', 5)))
    file, before = json.loads(json.dumps(STORE.everything())), [todo.tree(n) for n in range(21)]
    todo.do('rule', it, set={'how': 'last', 'month_part': 'm'})
    todo.do('remove', todo.find('mine'))
    todo.do('check', todo.find('sweep twice', 4))
    todo.repeat('not in the file')
    STORE.restore(file, todo.now)
    assert [todo.tree(n) for n in range(21)] == before
    again = STORE.everything()
    keep = ('id', 'parent', 'place', 'day', 'part', 'pos', 'text', 'state', 'own', 'series', 'series_day', 'slot', 'once')
    assert [[r[k] for k in keep] for r in again['lines']] == [[r[k] for k in keep] for r in file['lines']]
    assert again['rules'] == file['rules']
    # Put back a week later, it fills in what's missing and folds what wasn't done.
    todo.now += timedelta(7)
    STORE.restore(file, todo.now)
    assert todo.tree(12) and str(todo.tree()).count('sweep +') == 1
    todo.do('rule', it, set={'slots': []})
    assert todo.tree(12) == []


def test_a_done_line_whose_parent_was_removed_does_not_spoil_the_file(todo):
    top = todo.new('trip', day(), ['tickets'])
    todo.do('check', todo.find('tickets'))
    todo.do('remove', top)
    todo.new('other', day())
    STORE.restore(json.loads(json.dumps(STORE.everything())), todo.now)
    assert todo.tree() == ['other']


def test_only_the_file_says_when_its_repeats_are_due(db):
    todo = List()
    todo.repeat('sweep')
    file = json.loads(json.dumps(STORE.everything())) | {'rules': []}
    gone = todo.do('remove', todo.repeat('mop'))
    answer = STORE.restore(file, todo.now)
    assert [r['id'] for r in answer['rules']] == [gone['line']] and STORE.everything()['rules'] == []
    assert todo.go(1).tree(13) == [] != todo.tree(12)       # what the file has in the days stays, and no more is made
    # Undo of a repeat that was removed before still brings its days along.
    todo.do('restore', undoes=gone['id'])
    assert todo.tree(13) == ['mop']


def test_a_file_from_before_there_were_repeats(todo):
    line = {'id': 'aaaaaaaa', 'place': 'day', 'day': TODAY.isoformat(), 'part': 'e', 'pos': 1, 'text': 'old', 'state': 'open', 'parent': None}
    STORE.restore({'pulse': 1, 'lines': [line], 'notes': 'n'}, todo.now)
    assert todo.tree() == ['old']


def test_a_file_with_a_repeat_that_makes_no_sense_changes_nothing(todo):
    todo.new('mine', day())
    line = {'id': 'aaaaaaaa', 'place': 'rule', 'pos': 1, 'text': 'x'}
    for rules in ([{'id': 'bbbbbbbb', 'how': 'week'}], [{'id': 'aaaaaaaa', 'how': 'x'}], ['x'], 5):
        with pytest.raises(pulse_ops.Refused):
            STORE.restore({'lines': [line], 'rules': rules}, todo.now)
    assert todo.tree() == ['mine']


# ---- checked off lately, and clearing away

def test_checked_off_lately_has_what_it_takes_to_put_one_back(db):
    todo = List()
    first, second = todo.new('first', day(), ['below']), todo.new('second', day())
    undone = todo.do('check', second)
    todo.do('uncheck', undoes=undone['id'])
    todo.do('check', todo.find('below'))
    todo.do('check', first)
    todo.do('check', second)
    found = STORE.closed_lately()
    assert [(x['text'], x['under']) for x in found] == [('second', None), ('first', None), ('below', 'first')]
    todo.do('uncheck', undoes=found[1]['op'])
    assert todo.tree() == ['first'] and [x['text'] for x in STORE.closed_lately()] == ['second', 'below']
    # Deleted lines are there too, but not one that was empty.
    it = todo.repeat('sweep')
    todo.do('remove', first)
    todo.do('remove', it)
    todo.do('remove', todo.new(' ', day()))
    found = STORE.closed_lately()
    assert [(x['text'], x['kind'], x['repeat']) for x in found] == [
        ('sweep', 'remove', True), ('first', 'remove', False), ('second', 'check', False), ('below', 'check', False)]
    for x in found[:2]:
        todo.do('restore', undoes=x['op'])
    assert sorted(todo.tree()) == ['first', 'sweep'] and todo.tree(3) == ['sweep']


def test_many_checked_off_lines_do_not_push_out_the_deleted_ones(todo):
    todo.do('remove', todo.new('deleted', day()))
    for n in range(5):
        todo.do('check', todo.new(f'done {n}', day()))
    assert [x['text'] for x in STORE.closed_lately(most=3)] == ['done 4', 'done 3', 'done 2', 'deleted']


def test_the_times_of_a_day_after_midnight_come_last(todo):
    todo.repeat('0030 - lights out', [['e', '', ALL]])
    todo.repeat('2200 - tea', [['e', '', ALL]])
    todo.repeat('1900 - supper', [['e', '', ALL]])
    assert todo.tree(1) == ['1900 - supper', '2200 - tea', '0030 - lights out']


def test_only_what_is_long_closed_is_cleared_away(db):
    todo = List()
    todo.repeat('sweep')
    old = todo.new('old', day(), ['below'])
    todo.do('check', old)
    todo.do('remove', todo.find('sweep', 1))
    rev = STORE.head().rev - 1
    todo.now += timedelta(80)
    kept, recent = todo.new('open', day()), todo.new('recent', day())
    todo.do('check', recent)
    todo.do('remove', todo.find('sweep', 1))
    todo.now += timedelta(11)
    before = [todo.tree(n) for n in range(14)]
    assert STORE.forget_old(todo.now) > 2 and STORE.forget_old(todo.now) == 0
    rows = todo.rows()
    assert old not in rows and {kept, recent} <= set(rows) and [x['text'] for x in STORE.closed_lately()] == ['sweep', 'recent']
    assert [todo.tree(n) for n in range(14)] == before
    # A device that last looked before that gets the list whole: it can't be told what closed.
    assert STORE.state(rev, '', todo.now)['whole']
    todo.now += timedelta(200)
    STORE.forget_old(todo.now)
    todo.go(0)
    head = STORE.head().rev
    assert head and STORE.state(head, '', todo.now) is None
