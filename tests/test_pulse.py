"""Pulse, James's own task list (routes/pulse.py): what must never go wrong is
losing something James typed. So: every kind of change, two devices at once, an
answer that got lost, an error halfway, a restore; and that nobody gets in
without its sign-in. Made-up lines only, the repo is public.

tests/browser/test_pulse_page.py covers the page.
"""

import base64
import io
import json
import random
import re
import threading
from datetime import date, datetime, timedelta, timezone

import pytest
from PIL import Image

import config
import extensions
from functions import pulse_code, pulse_days, pulse_ops, pulse_store
from routes import pulse
from pulse_fakes import BACKLOG, ENDS, NOW, PARTS_BY_ENDS, PARTS_OF, RULE_PLACE, TODAY, Device, Lite, MySQL, day, random_op, under, waiting
from support import _admin_headers


# ---- days

@pytest.mark.parametrize('utc, day', [
    ('2027-01-05T10:59', '2027-01-04'),     # 0259 in winter: still yesterday
    ('2027-01-05T11:00', '2027-01-05'),
    ('2027-07-05T09:59', '2027-07-04'),     # 0259 in summer
    ('2027-07-05T10:00', '2027-07-05'),
    ('2027-03-14T09:59', '2027-03-13'),     # the clocks go from 0159 to 0300
    ('2027-03-14T10:00', '2027-03-14'),
    ('2027-11-07T10:59', '2027-11-06'),     # and from 0159 back to 0100
    ('2027-11-07T11:00', '2027-11-07'),
    ('2027-01-01T10:30', '2026-12-31'),
])
def test_a_new_day_starts_at_0300_pacific(utc, day):
    assert pulse_days.today_at(datetime.fromisoformat(utc + '+00:00')).isoformat() == day


@pytest.mark.parametrize('d, time, part', PARTS_OF)
def test_the_part_of_the_day_a_time_is_in(d, time, part):
    assert pulse_days.part_at(date(2027, 1, d), time) == part


@pytest.mark.parametrize('d, time, part', PARTS_BY_ENDS)
def test_the_part_of_the_day_by_the_times_james_set(d, time, part):
    assert pulse_days.part_at(date(2027, 1, d), time, ENDS) == part


# ---- the list, with no database

class Paper:
    """A Book on its own: do() is one change, shape() the list as nested words."""

    def __init__(self, today=TODAY):
        self.book, self.rev, self.pc, self.phone = pulse_ops.Book([], today), 0, Device('pc'), Device('phone')

    def do(self, op, at=NOW):
        at = at.replace(tzinfo=None)
        _, _, became = self.book.apply(op, at)
        self.rev += 1
        self.book.finish(op, self.rev, at, became)
        return op

    def add(self, line, to=None, after=None, text=None):
        return self.do(self.pc.op('add', line, text=text or line, to=to or day(), after=after))

    def shape(self, to=None):
        return shape(self.book.rows.values(), to or day())


def shape(rows, to, today=TODAY):
    def here(r):
        if r['place'] != to['place'] or r['state'] != 'open':
            return False
        if to['place'] == 'day':
            shown = max(r['day'] if isinstance(r['day'], date) else date.fromisoformat(r['day']), today)
            return r['part'] == to['part'] and shown == max(date.fromisoformat(to['day']), today)
        return r['parent'] == to.get('parent')
    out = []
    for r in sorted((r for r in rows if here(r)), key=lambda r: (r['pos'], r['id'])):
        kids = shape(rows, under(r['id']), today)
        out.append([r['text'], kids] if kids else r['text'])
    return out


A, B, C, D = 'aaaaaaaa', 'bbbbbbbb', 'cccccccc', 'dddddddd'


@pytest.fixture
def abc():
    p = Paper()
    for line, after in ((A, None), (B, A), (C, B)):
        p.add(line, after=after, text=line[0])
    return p


def test_new_lines_go_where_they_were_put(abc):
    abc.add(D, after=A, text='d')
    abc.add('eeeeeeee', to=under(B), text='e')
    abc.add('ffffffff', to=under(B), text='f')
    assert abc.shape() == ['a', 'd', ['b', ['f', 'e']], 'c']


def test_a_line_from_an_earlier_day_shows_today_and_comes_first():
    p = Paper()
    p.add(A, text='today')
    p.add(B, to=day(-2), text='monday')
    p.add(C, to=day(1), text='tomorrow')
    assert p.shape() == ['monday', 'today']
    # Only its order changes: it's still the line from Monday.
    p.do(p.pc.op('move', B, to=day(), after=A))
    assert p.shape() == ['today', 'monday']
    assert p.book.rows[B]['day'] == TODAY - timedelta(2)
    # Another day is another matter: the count starts again there.
    p.do(p.pc.op('move', B, to=day(1), after=None))
    assert p.shape(day(1)) == ['monday', 'tomorrow'] and p.book.rows[B]['day'] == TODAY + timedelta(1)


def test_there_is_always_room_between_two_lines(abc):
    for n in range(60):         # far more than halving a gap of 1,024 allows
        abc.add(f'mid{n:05}', after=A, text=str(n))
    assert abc.shape() == ['a', *[str(n) for n in reversed(range(60))], 'b', 'c']
    assert len({r['pos'] for r in abc.book.rows.values()}) == 63


def test_a_place_marked_by_a_line_that_is_gone(abc):
    abc.do(abc.phone.op('check', B))
    abc.add(D, after=B, text='d')
    assert abc.shape() == ['a', 'd', 'c']               # where b was
    abc.do(abc.phone.op('move', C, to=BACKLOG, after=None))
    abc.add('eeeeeeee', after=C, text='e')
    assert abc.shape() == ['e', 'a', 'd']               # c left for another place: on top


def test_moving_a_line_takes_what_is_under_it(abc):
    abc.add(D, to=under(B), text='d')
    abc.do(abc.pc.op('move', B, to=under(A), after=None))
    assert abc.shape() == [['a', [['b', ['d']]]], 'c']
    abc.do(abc.pc.op('move', A, to=BACKLOG, after=None))
    assert abc.shape() == ['c'] and abc.shape(BACKLOG) == [['a', [['b', ['d']]]]]


@pytest.mark.parametrize('to', [B, D])
def test_a_line_never_goes_under_itself(abc, to):
    abc.add(D, to=under(B), text='d')
    with pytest.raises(pulse_ops.Refused):
        abc.do(abc.pc.op('move', B, to=under(to), after=None))
    assert abc.shape() == ['a', ['b', ['d']], 'c']


def test_undo_opens_exactly_what_the_check_closed(abc):
    abc.add(D, to=under(B), text='d')
    abc.add('eeeeeeee', to=under(B), text='e')
    abc.do(abc.pc.op('check', D))
    checked = abc.do(abc.pc.op('check', B))
    assert abc.shape() == ['a', 'c']
    abc.do(abc.pc.op('uncheck', undoes=checked['id']))
    assert abc.shape() == ['a', ['b', ['e']], 'c']      # d had been checked off before
    gone = abc.do(abc.pc.op('remove', B))
    abc.do(abc.pc.op('restore', undoes=gone['id']))
    assert abc.shape() == ['a', ['b', ['e']], 'c']
    with pytest.raises(pulse_ops.Refused):
        abc.do(abc.pc.op('uncheck', undoes=gone['id']))


@pytest.mark.parametrize('kind, undo', [('check', 'uncheck'), ('remove', 'restore')])
def test_what_was_put_under_a_line_elsewhere_and_not_seen_yet_stays(abc, kind, undo):
    """The phone, without signal, checks off b with what it shows: b and d."""
    abc.add(D, to=under(B), text='d')
    abc.do(abc.pc.op('add', 'eeeeeeee', text='e', to=under(D), after=None))
    abc.do(abc.pc.op('add', 'ffffffff', text='f', to=under(D), after=None))
    done = abc.do(abc.phone.op(kind, B, seen=[B, D, 'ffffffff']))
    assert abc.shape() == ['a', ['b', [['d', ['e']]]], 'c']          # with what it's under
    abc.do(abc.phone.op(undo, undoes=done['id']))
    assert abc.shape() == ['a', ['b', [['d', ['f', 'e']]]], 'c']
    abc.do(abc.phone.op(kind, B, seen=[B, D, 'eeeeeeee', 'ffffffff']))
    assert abc.shape() == ['a', 'c']


def test_a_stopped_repeat_stops_whatever_was_put_under_it_elsewhere(abc):
    abc.add(D, to=RULE_PLACE, text='d')
    abc.add('eeeeeeee', to=under(D), text='e')
    abc.do(abc.phone.op('remove', D, seen=[D]))
    assert abc.shape(RULE_PLACE) == []


def test_typing_in_or_under_a_line_that_was_checked_off_elsewhere_brings_it_back(abc):
    abc.add(D, to=under(B), text='d')
    abc.do(abc.phone.op('check', B))
    abc.do(abc.pc.op('add', 'eeeeeeee', text='e', to=under(D), after=None))
    assert abc.shape() == ['a', ['b', [['d', ['e']]]], 'c']
    abc.do(abc.phone.op('remove', A))
    abc.do(abc.pc.op('text', A, text='a and more', over=1))
    assert abc.shape() == ['a and more', ['b', [['d', ['e']]]], 'c']


# ---- two devices in the same words

LATER, EARLIER = NOW + timedelta(minutes=5), NOW - timedelta(minutes=5)


@pytest.mark.parametrize('typed_at, kept, other', [(LATER, 'mine', 'theirs'), (EARLIER, 'theirs', 'mine')])
def test_both_versions_are_kept_the_newer_in_the_line(abc, typed_at, kept, other):
    seen = abc.book.rows[A]['text_rev']
    abc.do(abc.phone.op('text', A, text='theirs', over=seen))
    abc.do(abc.pc.op('text', A, text='mine', over=seen), at=typed_at)
    assert abc.shape()[0] == [kept, [pulse_ops.OTHER + other]]


def test_typing_on_after_losing_goes_on_in_the_same_sub_line(abc):
    seen = abc.book.rows[A]['text_rev']
    abc.do(abc.phone.op('text', A, text='theirs', over=seen))
    first = abc.do(abc.pc.op('text', A, text='mi', over=seen), at=EARLIER)
    second = abc.do(abc.pc.op('text', A, text='mine', over=seen, on=first['id']), at=EARLIER)
    abc.do(abc.pc.op('text', A, text='mine too', over=seen, on=second['id']), at=EARLIER)
    assert abc.shape()[0] == ['theirs', [pulse_ops.OTHER + 'mine too']]


def test_typing_on_after_theirs_had_all_of_mine_keeps_theirs(abc):
    """The older words were all in theirs, so nothing was put aside. This
    device still doesn't show theirs when the typing goes on."""
    seen = abc.book.rows[A]['text_rev']
    first = abc.do(abc.pc.op('text', A, text='milk', over=seen), at=EARLIER)
    abc.do(abc.phone.op('text', A, text='theirs milk', over=abc.book.rows[A]['text_rev']))
    second = abc.do(abc.pc.op('text', A, text='milk', over=seen, on=first['id']), at=EARLIER)
    abc.do(abc.pc.op('text', A, text='milk and eggs', over=seen, on=second['id']), at=LATER)
    assert abc.shape()[0] == ['milk and eggs', [pulse_ops.OTHER + 'theirs milk']]


@pytest.mark.parametrize('mine, theirs, kept', [
    ('no', 'not sure, ask Sam', True), ('mil', 'theirs milk', True), ('milk', 'theirs milk', False),
    ('call (today)', 'call (today), at 5', False), ('5 eggs', '15 eggs', True)])
def test_only_whole_words_count_as_said_already(abc, mine, theirs, kept):
    seen = abc.book.rows[A]['text_rev']
    abc.do(abc.phone.op('text', A, text=mine, over=seen))
    abc.do(abc.pc.op('text', A, text=theirs, over=seen), at=LATER)
    assert abc.shape()[0] == ([theirs, [pulse_ops.OTHER + mine]] if kept else theirs)


def test_typing_on_is_no_conflict_with_oneself(abc):
    seen = abc.book.rows[A]['text_rev']
    first = abc.do(abc.pc.op('text', A, text='m', over=seen))
    abc.do(abc.pc.op('text', A, text='mine', over=seen, on=first['id']))
    assert abc.shape()[0] == 'mine'


def notes_after(*steps):
    p, last = Paper(), {}
    for who, text, at in steps:
        device = getattr(p, who)
        op = p.do(device.op('notes', text=text, over=0, **({'on': last[who]} if who in last else {})), at=at)
        last[who] = op['id']
    return p.book.notes[0]


def test_notes_typed_on_both_devices_keep_both():
    S = pulse_ops.NOTES_OTHER
    assert notes_after(('pc', 'milk', NOW), ('pc', 'milk, eggs', NOW)) == 'milk, eggs'
    assert notes_after(('phone', 'theirs', NOW), ('pc', 'mine', LATER)) == 'mine' + S + 'theirs'
    assert notes_after(('phone', 'theirs', NOW), ('pc', 'mine', EARLIER)) == 'theirs' + S + 'mine'
    # Typing on, in a box that doesn't show the other version yet, keeps it.
    assert notes_after(('phone', 'theirs', NOW), ('pc', 'mine', LATER), ('pc', 'mine 2', LATER)) == 'mine 2' + S + 'theirs'
    assert notes_after(('phone', 'theirs', NOW), ('pc', 'mi', EARLIER), ('pc', 'mine', EARLIER)) == 'theirs' + S + 'mine'
    assert notes_after(('phone', 'both', NOW), ('pc', 'both', EARLIER)) == 'both'
    # The same letters inside another word aren't the same words.
    assert notes_after(('phone', 'no', NOW), ('pc', 'not sure', LATER)) == 'not sure' + S + 'no'
    assert notes_after(('phone', 'not sure', NOW), ('pc', 'no', EARLIER)) == 'not sure' + S + 'no'
    # What both have is there once.
    assert notes_after(('phone', 'a\nb\ntheirs', NOW), ('pc', 'mine\na\n\nb', LATER)) == 'mine\na\n\nb' + S + 'theirs'
    assert notes_after(('phone', 'a\nb\ntheirs', NOW), ('pc', 'mine\na\nb', EARLIER)) == 'a\nb\ntheirs' + S + 'mine'


def test_backlog_knows_since_when_a_line_waits(abc):
    def since(line):
        return abc.book.rows[line]['day']
    abc.do(abc.pc.op('move', A, to=BACKLOG, after=None))
    abc.do(abc.pc.op('move', B, to=waiting(10), after=None))
    assert (since(A), since(B)) == (TODAY, TODAY - timedelta(10)) and abc.shape(BACKLOG) == ['b', 'a']
    abc.do(abc.pc.op('move', B, to=BACKLOG, after=A))                    # only its order changes
    assert since(B) == TODAY - timedelta(10) and abc.shape(BACKLOG) == ['a', 'b']
    abc.do(abc.pc.op('move', B, to={**BACKLOG, 'day': None}, after=A))   # not counted
    abc.do(abc.pc.op('move', B, to=BACKLOG, after=None))
    assert since(B) is None
    abc.do(abc.pc.op('move', B, to=day(), after=None))                   # back on a day, and there again: from today
    abc.do(abc.pc.op('move', B, to=BACKLOG, after=None))
    assert since(B) == TODAY
    for wrong in ('soon', 5, ['2027-01-01']):
        with pytest.raises(pulse_ops.Refused):
            abc.do(abc.pc.op('move', B, to={**BACKLOG, 'day': wrong}))


IDEAS, LINKS = 'tabideas', 'tablinks'


def test_tabs_and_the_notes_on_them():
    p = Paper()

    def names():
        return [(tab['id'], tab['name']) for tab in p.book.tabs if not tab.get('gone')]

    p.do(p.pc.op('notes', text='the first', over=0))
    p.do(p.pc.op('tab', tab=IDEAS, name='  Pulse \n ideas '))
    p.do(p.pc.op('tab', tab=LINKS, name='Links'))
    p.do(p.pc.op('tab', name='Here'))                                   # the first one, named
    assert names() == [('', 'Here'), (IDEAS, 'Pulse ideas'), (LINKS, 'Links')]
    # Each tab's notes are its own, also when both devices type.
    p.do(p.phone.op('notes', tab=IDEAS, text='theirs', over=0))
    p.do(p.pc.op('notes', tab=IDEAS, text='mine', over=0), at=LATER)
    assert p.book.pads[IDEAS][0] == 'mine' + pulse_ops.NOTES_OTHER + 'theirs' and p.book.notes[0] == 'the first'
    # Off and back again, with its notes. Typing there on a device that didn't know brings it back too.
    p.do(p.pc.op('tab_gone', tab=IDEAS))
    assert names() == [('', 'Here'), (LINKS, 'Links')]
    p.do(p.pc.op('tab_back', tab=IDEAS))
    assert names()[1] == (IDEAS, 'Pulse ideas') and p.book.pads[IDEAS][0].startswith('mine')
    p.do(p.pc.op('tab_gone', tab=IDEAS))
    p.do(p.phone.op('notes', tab=IDEAS, text='more', over=p.book.pads[IDEAS][1]), at=LATER)
    assert names()[1] == (IDEAS, 'Pulse ideas') and p.book.pads[IDEAS][0] == 'more'


def test_a_tab_that_cannot_be_changes_nothing():
    p = Paper()
    p.do(p.pc.op('tab', tab=IDEAS, name='Ideas'))
    for n in range(pulse_ops.TABS_MAX - 1):
        p.do(p.pc.op('tab', tab=f'tabnumber{n}', name='x' * pulse_ops.TAB_MAX))
    before = json.dumps(p.book.tabs)
    for op in [p.pc.op('tab', tab=LINKS, name='one too many'), p.pc.op('tab', tab=IDEAS, name=' '), p.pc.op('tab', tab=IDEAS),
               p.pc.op('tab', tab=IDEAS, name='x' * 41), p.pc.op('tab', tab='no id', name='x'), p.pc.op('tab_gone'), p.pc.op('tab_gone', tab=LINKS),
               p.pc.op('tab_back', tab=LINKS), p.pc.op('notes', tab=LINKS, text='x', over=0), p.pc.op('notes', tab=5, text='x', over=0)]:
        with pytest.raises(pulse_ops.Refused):
            p.do(op)
        assert json.dumps(p.book.tabs) == before and not p.book._tabs_new, op
    p.do(p.pc.op('tab', name='The first can still get a name'))


def test_what_cannot_be_done_changes_nothing(abc):
    before = json.dumps(abc.book.rows, default=str, sort_keys=True)
    pc = abc.pc
    for op in [pc.op('text', A, text='x' * 5000), pc.op('text', 'zzzzzzzz', text='x'), pc.op('text', A),
               pc.op('add', D, text='d', to={'place': 'day', 'day': 'soon', 'part': 'e'}), pc.op('add', D, text='d'),
               pc.op('add', D, text='d', to=under('zzzzzzzz')), pc.op('add', A, text='again', to=day()),
               pc.op('move', A, to=under('zzzzzzzz')), pc.op('move', A, to={'place': 'day', 'day': None, 'part': 'q'}),
               pc.op('dance', A), pc.op('check'), pc.op('notes', text='x' * 70000), pc.op('uncheck', undoes='zzzzzzzz')]:
        with pytest.raises(pulse_ops.Refused):
            abc.do(op)
        assert json.dumps(abc.book.rows, default=str, sort_keys=True) == before, op


def test_whatever_happens_an_open_line_can_be_reached():
    for seed in range(12):
        rng, p, lines, known, typed = random.Random(seed), Paper(), [A], {}, set()
        p.add(A)
        for _ in range(400):
            op = random_op(rng, rng.choice([p.pc, p.phone]), lines, known)
            try:
                p.do(op, at=NOW + timedelta(seconds=rng.randint(-600, 600)))
            except pulse_ops.Refused:
                continue
            if op['kind'] in ('add', 'text'):
                typed.add(op['text'])
            if rng.random() < .3:
                known = {id: r['text_rev'] for id, r in p.book.rows.items()}
        rows = p.book.rows
        for row in rows.values():
            seen = set()
            while row['state'] == 'open' and row['parent']:
                assert row['id'] not in seen, seed
                seen.add(row['id'])
                row = rows[row['parent']]
            assert not seen or row['state'] == 'open', seed


# ---- saving

@pytest.fixture(params=['lite', 'mysql'])
def db(request, tmp_path, monkeypatch):
    if request.param == 'mysql' and not MySQL.running():
        pytest.skip('no throwaway MySQL on 127.0.0.1:33999')
    base = Lite(tmp_path) if request.param == 'lite' else MySQL()
    monkeypatch.setattr(pulse_store, 'db_cursor', base.cursor)
    yield base
    base.drop()


@pytest.fixture
def lite(tmp_path, monkeypatch):
    base = Lite(tmp_path)
    monkeypatch.setattr(pulse_store, 'db_cursor', base.cursor)
    return base


REAL, TRY = pulse_store.REAL, pulse_store.PRACTICE


def save(ops, since=0, list_id='', store=TRY):
    return store.save(ops, since, list_id, NOW)


def whole(store=TRY):
    # A list nobody has written to has nothing new for anyone.
    return store.state(0, '', NOW) or {'lines': [], 'notes': {'text': '', 'rev': 0}}


def test_the_same_change_twice_is_done_once(db):
    pc = Device('pc')
    ops = [pc.op('add', A, text='é 🧊 "quoted"', to=day(), after=None), pc.op('text', A, text='changed', over=0)]
    ops[1]['on'] = ops[0]['id']
    first = save(ops)
    again = save(ops + [pc.op('add', B, text='b', to=day(), after=A)], since=first['rev'])
    assert [r['ok'] for r in again['results']] == [True] * 3
    assert shape(whole()['lines'], day()) == ['changed', 'b']
    assert [line['id'] for line in again['lines']] == [B]       # only what's new since then
    assert TRY.state(again['rev'], '', NOW) is None


def test_words_come_back_as_they_were_typed(db):
    text = 'é 🧊 "quoted" \\ % %s \' -- ; ' + 'x' * 3900
    save([Device('pc').op('add', A, text=text, to=day(), after=None), Device('phone').op('notes', text='a\n\t• b', over=0)])
    assert whole()['lines'][0]['text'] == text and whole()['notes']['text'] == 'a\n\t• b'


def test_sql_typed_or_pasted_anywhere_is_only_words(db):
    pc, sql = Device('pc'), "'); DROP TABLE pulse_try_lines; -- \" OR 1=1 /*"
    name = sql[:pulse_ops.TAB_MAX].strip()
    save([pc.op('add', A, text=sql, to=day(), after=None), pc.op('notes', text=sql, over=0),
          pc.op('tab', tab=IDEAS, name=name), pc.op('notes', tab=IDEAS, text=sql, over=0)])
    TRY.restore(json.loads(json.dumps(TRY.everything())), NOW)
    file = TRY.everything()
    assert [line['text'] for line in file['lines']] == [sql] and file['notes'] == sql
    assert {'id': IDEAS, 'name': name, 'notes': sql} in file['tabs']
    # As a line's id it's refused, and as the list's id it's one nobody has: the whole list is the answer.
    assert not save([pc.op('add', sql, text='b', to=day(), after=None)], list_id=whole()['list'])['results'][0]['ok']
    assert [line['text'] for line in TRY.state(0, sql, NOW)['lines']] == [sql]


def test_a_refused_change_does_not_hold_up_the_others(db):
    pc = Device('pc')
    answer = save([pc.op('add', A, text='a', to=day(), after=None), pc.op('text', A, text='x' * 5000, over=0),
                   pc.op('add', B, text='b', to=day(), after=A)])
    assert [r['ok'] for r in answer['results']] == [True, False, True]
    assert '4,000' in answer['results'][1]['why'] or '4,016' in answer['results'][1]['why']
    assert shape(whole()['lines'], day()) == ['a', 'b']


def test_an_error_halfway_saves_nothing_and_can_be_sent_again(db, monkeypatch):
    pc = Device('pc')
    ops = [pc.op('add', id, text=id[0], to=day(), after=None) for id in (A, B, C)]
    real, calls = pulse_store.Store._log, []

    def fail(self, *args, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise ConnectionError('gone')
        return real(self, *args, **kwargs)

    monkeypatch.setattr(pulse_store.Store, '_log', fail)
    with pytest.raises(ConnectionError):
        save(ops)
    assert whole()['lines'] == []
    assert shape(save(ops)['lines'], day()) == ['c', 'b', 'a']


def test_two_devices_writing_at_once(db):
    answers = []

    def write(name):
        device, since = Device(name), 0
        for n in range(15):
            answer = save([device.op('add', f'{name}line{n:04}', text=f'{name} {n}', to=day(), after=None)], since)
            since = answer['rev']
            answers.append((since, answer))

    threads = [threading.Thread(target=write, args=(name,)) for name in ('pc00', 'phon')]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({rev for rev, _ in answers}) == 30       # every change got a number of its own
    assert len(whole()['lines']) == 30


def test_a_device_catches_up_on_what_the_other_did(db):
    pc, phone = Device('pc'), Device('phone')
    rev = save([pc.op('add', A, text='a', to=day(), after=None), pc.op('add', B, text='b', to=under(A), after=None)])['rev']
    save([phone.op('check', A), phone.op('notes', text='n', over=0)], since=rev)
    news = TRY.state(rev, '', NOW)
    assert {line['id']: line['state'] for line in news['lines']} == {A: 'done', B: 'done'}
    assert news['notes']['text'] == 'n' and 'whole' not in news


def test_a_change_from_another_process_is_seen_within_a_minute(db, monkeypatch):
    rev = save([Device('pc').op('add', A, text='a', to=day(), after=None)])['rev']
    other = pulse_store.Store('pulse_try_', 'jj:pulse_try')     # the old dyno during a deploy
    other.save([Device('phone').op('add', B, text='b', to=day(), after=None)], rev, '', NOW)
    assert TRY.state(rev, '', NOW) is None
    clock = pulse_store.time.monotonic
    monkeypatch.setattr(pulse_store.time, 'monotonic', lambda: clock() + 61)
    assert [line['id'] for line in TRY.state(rev, '', NOW)['lines']] == [B]
    # And a device ahead of what this process remembers is not told it's behind.
    assert 'behind' not in (pulse_store.Store('pulse_try_', 'x').state(rev + 1, '', NOW) or {})


def test_a_database_that_went_back_in_time_is_noticed(db):
    save([Device('pc').op('add', A, text='a', to=day(), after=None)])
    TRY.forget()
    answer = TRY.state(500, '', NOW)
    assert answer['behind'] and answer['open'] == 1
    late = save([Device('pc').op('add', B, text='b', to=day(), after=None)], since=500)
    assert late['behind'] and late['results'] == [] and len(whole()['lines']) == 1


def test_a_download_can_be_put_back(db):
    pc = Device('pc')
    save([pc.op('add', A, text='a', to=day(), after=None), pc.op('add', B, text='b', to=under(A), after=None),
          pc.op('add', C, text='c', to=BACKLOG, after=None), pc.op('notes', text='keep', over=0)])
    file = json.loads(json.dumps(TRY.everything()))
    rev = save([pc.op('remove', A), pc.op('text', C, text='spoiled', over=99), pc.op('notes', text='spoiled', over=99),
                pc.op('add', D, text='d', to=day(), after=None)])['rev']
    answer = TRY.restore(file, NOW)
    for got in (answer, whole()):
        assert shape(got['lines'], day()) == [['a', ['b']]] and shape(got['lines'], BACKLOG) == ['c']
        assert got['notes']['text'] == 'keep'
    # Every device takes the list whole, and what it still had waiting is done after that.
    waiting = [pc.op('add', 'eeeeeeee', text='e', to=day(), after=A)]
    first = save(waiting, since=rev)
    assert first['whole'] and first['results'] == []
    assert save(waiting, since=first['rev'], list_id=first['list'])['results'][0]['ok']
    assert shape(whole()['lines'], day()) == [['a', ['b']], 'e']


def test_earlier_notes_can_be_read_again(db):
    pc, n = Device('pc'), 0

    def write(text, minutes):
        nonlocal n
        n += minutes
        return save([pc.op('notes', text=text, over=10 ** 6, at=NOW - timedelta(days=1) + timedelta(minutes=n))])['rev']

    write('a', 0)
    write('a list', 1)                      # the same stretch of typing
    write('a list\nand more', 60)
    write('', 1)                            # wiped by mistake, right after
    write('new', 60)
    file = {**json.loads(json.dumps(TRY.everything())), 'notes': 'from the file'}
    TRY.restore(file, NOW)
    found = TRY.earlier_notes()
    assert [(v['lines'], v['at'][11:16]) for v in found] == [(1, '22:02'), (2, '21:01'), (1, '20:01')]
    assert [TRY.notes_before(v['rev']) for v in found] == ['new', 'a list\nand more', 'a list']
    assert TRY.notes_before(10 ** 6) == ''


def test_tabs_are_kept_sent_and_put_back(db):
    pc = Device('pc')
    save([pc.op('notes', text='first', over=0), pc.op('tab', tab=IDEAS, name='Ideas'), pc.op('notes', tab=IDEAS, text='é an idea', over=0)])
    rev = whole()['rev']
    assert whole()['tabs'] == [{'id': IDEAS, 'name': 'Ideas'}] and {k: v['text'] for k, v in whole()['pads'].items()} == {IDEAS: 'é an idea'}
    # Only what's new goes to a device that has the rest.
    news = save([pc.op('tab', tab=LINKS, name='Links'), pc.op('notes', tab=LINKS, text='a link', over=0)], since=rev, list_id=whole()['list'])
    assert list(news['pads']) == [LINKS] and len(news['tabs']) == 2 and 'notes' not in news
    file = json.loads(json.dumps(TRY.everything()))
    assert file['tabs'] == [{'id': IDEAS, 'name': 'Ideas', 'notes': 'é an idea'}, {'id': LINKS, 'name': 'Links', 'notes': 'a link'}]

    def texts():
        got = whole()
        return {tab['name']: got['pads'][tab['id']]['text'] for tab in got['tabs'] if not tab.get('gone')}

    save([pc.op('tab_gone', tab=LINKS), pc.op('tab', tab='tabother', name='Other'), pc.op('notes', tab='tabother', text='since then', over=0)])
    assert texts() == {'Ideas': 'é an idea', 'Other': 'since then'} and 'Links' not in json.dumps(TRY.everything())
    # A file from before there were tabs leaves them alone. One with tabs takes their place, and nothing is lost.
    TRY.restore({name: value for name, value in file.items() if name != 'tabs'}, NOW)
    assert texts() == {'Ideas': 'é an idea', 'Other': 'since then'}
    TRY.restore(file, NOW)
    assert texts() == {'Ideas': 'é an idea', 'Links': 'a link'}
    found = [(v['tab'], TRY.notes_before(v['rev'])) for v in TRY.earlier_notes()]
    assert sorted(found) == [('', 'first'), ('', 'first'), ('Links', 'a link'), ('Other', 'since then')]      # Ideas is as it was
    TRY.restore({**file, 'tabs': []}, NOW)
    assert texts() == {}


def test_a_restore_only_counts_as_a_change_for_the_tabs_it_changed(db, monkeypatch):
    pc, clock = Device('pc'), [NOW]
    monkeypatch.setattr(pulse_store, 'utc_now', lambda: clock[0].astimezone(timezone.utc).replace(tzinfo=None))

    def at(hours):
        clock[0] = NOW + timedelta(hours=hours)
        return clock[0]

    def write(hours, **texts):
        now, head = at(hours), TRY.head()
        ops = [pc.op('notes', tab=tab, text=text, over=10 ** 6, at=now) for tab, text in texts.items()]
        assert all(r['ok'] for r in TRY.save(ops, head.rev, head.list_id, now)['results'])

    save([pc.op('tab', tab=IDEAS, name='Ideas'), pc.op('tab', tab=LINKS, name='Links')])
    write(0, **{IDEAS: 'ideas', LINKS: 'links in the file'})
    file = json.loads(json.dumps(TRY.everything()))
    write(1, **{LINKS: 'links later'})
    TRY.restore({name: value for name, value in file.items() if name != 'tabs'}, at(2))        # changes neither
    TRY.restore(file, at(3))                                                                # changes Links
    write(4, **{IDEAS: 'x', LINKS: 'y'})
    found = [(v['tab'], TRY.notes_before(v['rev']), v['at']) for v in TRY.earlier_notes() if v['tab']]
    since = lambda hours: (NOW + timedelta(hours=hours)).astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    assert sorted(found) == [('Ideas', 'ideas', since(0)), ('Links', 'links in the file', since(0)),
                             ('Links', 'links in the file', since(3)), ('Links', 'links later', since(1))]


def test_a_download_with_more_tabs_than_can_be_added_can_be_put_back(db):
    pc = Device('pc')
    save([pc.op('tab', tab='', name='First')] + [pc.op('tab', tab=f'tabnumber{n:02}', name=f'T{n}') for n in range(pulse_ops.TABS_MAX)])
    save([pc.op('tab_gone', tab='tabnumber00'), pc.op('tab', tab=LINKS, name='Links'),
          pc.op('notes', tab='tabnumber00', text='typed where it was gone', over=0)])
    answer = save([pc.op('tab', tab=IDEAS, name='one too many')])
    assert not answer['results'][0]['ok']
    before = whole()
    assert len(before['tabs']) == pulse_ops.TABS_MAX + 2
    TRY.restore(json.loads(json.dumps(TRY.everything())), NOW)
    assert (whole()['tabs'], {k: v['text'] for k, v in whole()['pads'].items()}) == (before['tabs'], {k: v['text'] for k, v in before['pads'].items()})


def test_a_tab_taken_off_is_cleared_after_90_days(db):
    pc = Device('pc')
    old = NOW - timedelta(100)
    TRY.save([pc.op('tab', tab=IDEAS, name='Ideas', at=old), pc.op('tab', tab=LINKS, name='Links', at=old),
              pc.op('notes', tab=LINKS, text='kept', over=0, at=old), pc.op('notes', tab=IDEAS, text='gone', over=0, at=old),
              pc.op('tab_gone', tab=IDEAS, at=old)], 0, '', old)
    TRY.forget_old(NOW - timedelta(50))
    assert set(whole()['pads']) == {IDEAS, LINKS}
    save([pc.op('notes', text='x', over=0)])
    TRY.forget_old(NOW)
    assert whole()['tabs'] == [{'id': LINKS, 'name': 'Links'}] and set(whole()['pads']) == {LINKS}


def test_a_saved_change_whose_answer_was_lost_is_not_lost_in_a_restore(db):
    # The device still has all of these waiting: it can't know they were saved.
    pc = Device('pc')
    save([pc.op('add', A, text='a', to=day(), after=None), pc.op('add', B, text='b', to=day(), after=A)])
    file = json.loads(json.dumps(TRY.everything()))
    waiting = [pc.op('add', C, text='c', to=day(), after=B), pc.op('add', D, text='d', to=under(C), after=None),
               pc.op('text', A, text='a, changed', over=1), pc.op('check', B)]
    waiting.append(pc.op('text', D, text='d, typed on', over=0, on=waiting[1]['id']))
    save(waiting)
    answer = TRY.restore(file, NOW)
    assert shape(answer['lines'], day()) == ['a', 'b']
    late = save(waiting, since=answer['rev'], list_id=answer['list'])
    assert all(r['ok'] for r in late['results'])
    for _ in range(2):      # sent once more, they do nothing
        assert shape(whole()['lines'], day()) == ['a, changed', ['c', ['d, typed on']]]
        assert save(waiting, since=late['rev'], list_id=answer['list'])['rev'] == late['rev']
    check = waiting[3]
    assert [(x['op'], x['closed']) for x in TRY.closed_lately()] == [(check['id'], [B])]
    save([pc.op('uncheck', undoes=check['id'])], since=late['rev'], list_id=answer['list'])
    assert shape(whole()['lines'], day()) == ['a, changed', 'b', ['c', ['d, typed on']]]


def test_a_restored_list_that_has_the_change_already_keeps_it_as_it_is(db):
    pc = Device('pc')
    waiting = [pc.op('add', A, text='a', to=day(), after=None), pc.op('add', B, text='b', to=day(), after=A),
               pc.op('check', B)]
    save(waiting)
    save([Device('phone').op('text', A, text='a, newer', over=1)])
    answer = TRY.restore(json.loads(json.dumps(TRY.everything())), NOW)
    results = save(waiting, since=answer['rev'], list_id=answer['list'])['results']
    assert [r['ok'] for r in results] == [True] * 3 and shape(whole()['lines'], day()) == ['a, newer']
    checked = TRY.closed_lately()[0]
    save([pc.op('uncheck', undoes=checked['op'])], since=answer['rev'], list_id=answer['list'])
    assert shape(whole()['lines'], day()) == ['a, newer', 'b']
    # A line that's there under the same id, from another change, is still refused.
    again = save([pc.op('add', A, text='x', to=day(), after=None)], since=answer['rev'], list_id=answer['list'])
    assert not again['results'][0]['ok']


def test_an_answer_that_gets_to_memory_late_does_not_replace_a_newer_one(lite, monkeypatch):
    # Two requests at once: the first to save can be the last to remember it.
    pc, late, real = Device('pc'), [], TRY._remember
    monkeypatch.setattr(TRY, '_remember', lambda head, writes=None: late.append(head) if writes is None else real(head, writes))
    save([pc.op('add', A, text='a', to=day(), after=None)])
    monkeypatch.setattr(TRY, '_remember', real)
    TRY.sign_out_everywhere()
    rev = save([pc.op('add', B, text='b', to=day(), after=A)])['rev']
    for head in late:
        TRY._remember(head)
    assert (TRY.head().rev, TRY.head().out) == (rev, 1) and TRY.state(rev, '', NOW) is None


def test_clearing_away_stops_at_the_first_change_that_is_not_old(db):
    # Made on a phone that was offline for months, or whose clock was wrong.
    pc, old = Device('pc'), NOW - timedelta(200)
    save([pc.op('add', A, text='a', at=old, to=day(), after=None), pc.op('check', A, at=old)])
    kept = [pc.op('add', id, text=id[0], to=day(), after=None) for id in (B, C)] + [pc.op('check', B)]
    rev = save(kept)['rev']
    save([pc.op('text', C, text='c, typed long ago', over=rev, at=old), pc.op('add', D, text='d', to=day(), after=C)])
    assert TRY.forget_old(NOW) == 1
    assert [x['text'] for x in TRY.closed_lately()] == ['b']
    assert 'whole' not in TRY.state(rev, '', NOW)       # it can still be told what's new since
    assert save(kept)['rev'] == rev + 2                 # and what was sent twice is still known


def test_when_the_parts_of_a_day_end_is_saved_and_in_the_download(db):
    pc = Device('pc')
    first = save([pc.op('add', A, text='a', to=day(), after=None), pc.op('ends', set={'week_d': '1430'})])
    set_once = {**pulse_days.ENDS, 'week_d': '1430'}
    assert whole()['ends'] == set_once
    # One that can't be changes nothing: too early, before the one it follows, no time, no such part.
    bad = [{'week_m': '0300'}, {'week_d': '0600'}, {'weekend_m': '2500'}, {'night': '2300'}, {'week_d': 1500},
           {'week_d': '143\u0660'}, None]       # and a digit of another alphabet
    assert not any(r['ok'] for r in save([pc.op('ends', set=ends) for ends in bad])['results'])
    assert whole()['ends'] == set_once and 'ends' not in save([], since=first['rev'], list_id=first['list'])
    file = json.loads(json.dumps(TRY.everything()))
    save([pc.op('ends', set={'week_m': '0700'})])
    old = {name: value for name, value in file.items() if name != 'ends'}       # from before they could be set
    assert TRY.restore(old, NOW)['ends'] == {**set_once, 'week_m': '0700'}
    assert TRY.restore(file, NOW)['ends'] == set_once


def test_a_file_that_makes_no_sense_changes_nothing(lite):
    save([Device('pc').op('add', A, text='a', to=day(), after=None)])
    line = {'id': B, 'place': 'day', 'day': '2027-03-10', 'part': 'e', 'pos': 1, 'text': 'b'}
    for file in [None, {}, {'lines': 'x'}, {'lines': [1]}, {'lines': [{**line, 'day': None}]}, {'lines': [line, line]},
                 {'lines': [{**line, 'place': 'sub', 'parent': C}]}, {'lines': [{**line, 'pos': '1'}]},
                 {'lines': [line], 'notes': 5}, {'lines': [{**line, 'state': 'gone'}]}, {'lines': [line], 'ends': {'week_d': '0500'}},
                 {'lines': [line], 'tabs': 5}, {'lines': [line], 'tabs': {}}, {'lines': [line], 'tabs': ''}, {'lines': [line], 'tabs': [{'id': IDEAS, 'name': ''}]}, {'lines': [line], 'tabs': [{'id': IDEAS, 'name': 'x'}]}]:
        with pytest.raises(pulse_ops.Refused):
            TRY.restore(file, NOW)
    assert shape(whole()['lines'], day()) == ['a']


def test_the_real_list_and_the_practice_list_never_mix(lite, flask_app):
    save([Device('pc').op('add', A, text='practice', to=day(), after=None)])
    assert whole(REAL)['lines'] == []
    for host, store in [('www.jamesapplewhite.com', REAL), ('localhost', TRY), ('apple-apps-staging.herokuapp.com', TRY)]:
        with flask_app.test_request_context(base_url=f'https://{host}/'):
            assert pulse_store.store() is store


# ---- signing in

@pytest.fixture
def signed(client, lite, monkeypatch):
    """Signs in: signed(mine=True) -> the test client."""
    _admin_headers(monkeypatch)

    def go(mine=True, using=client):
        answer = post(using, '/pulse/signin', username=config.ADMIN_USERNAME, password=config.ADMIN_PASSWORD, mine=mine)
        assert answer.status_code == 200
        return using
    return go


def post(client, path, headers=None, **body):
    return client.post(path, json=body, base_url='https://localhost', headers={'X-Pulse': '1', **(headers or {})})


def get(client, path, **more):
    return client.get(path, base_url='https://localhost', **more)


def is_in(client):
    code = get(client, '/pulse/state').status_code
    assert code in (204, 401)       # the list is empty in these tests
    return code == 204


def test_nothing_opens_without_the_sign_in(client, lite, monkeypatch):
    admin = _admin_headers(monkeypatch)
    page = get(client, '/pulse', headers=admin)         # the admin login alone doesn't open it either
    assert page.status_code == 200 and 'id="signin"' in page.get_data(as_text=True)
    assert 'view.js' not in page.get_data(as_text=True)
    for path in ('/pulse/state', '/pulse/download', '/pulse/checked', '/pulse/calendar', '/pulse/notes'):
        assert get(client, path, headers=admin).status_code == 401
    for path in ('/pulse/ops', '/pulse/restore', '/pulse/signout'):
        assert post(client, path, headers=admin, ops=[], since=0, list='').status_code == 401
    assert post(client, '/pulse/signin', username=config.ADMIN_USERNAME, password='wrong').status_code == 401
    assert post(client, '/pulse/signin', username=['x'], password={'a': 1}).status_code == 401


def test_signed_in_the_list_works_and_nothing_may_keep_or_frame_it(signed):
    client = signed()
    page = get(client, '/pulse')
    assert 'view.js' in page.get_data(as_text=True) and 'practice list' in page.get_data(as_text=True)
    op = Device('pc').op('add', A, text='a', to=day(), after=None)
    saved = post(client, '/pulse/ops', ops=[op], since=0, list='')
    assert saved.get_json()['results'] == [{'id': op['id'], 'ok': True}]
    state = get(client, '/pulse/state?since=0')
    assert state.get_json()['lines'][0]['text'] == 'a'
    # No calendar set up: nothing to say beside Saved, and Settings has no box for it.
    assert state.headers['X-Pulse-Cal'] == '' and get(client, '/pulse/calendar').get_json() == {'set_up': False}
    assert get(client, f"/pulse/state?since={state.get_json()['rev']}").status_code == 204
    assert get(client, '/pulse/download').headers['Content-Disposition'].startswith('attachment; filename="pulse-practice')
    for answer in (page, saved, state):
        assert answer.headers['Cache-Control'] == 'private, no-store'
        assert answer.headers['X-Frame-Options'] == 'DENY' and 'noindex' in answer.headers['X-Robots-Tag']
        assert "script-src 'self';" in answer.headers['Content-Security-Policy']
        assert answer.headers['X-Pulse-Version'] and answer.headers['X-Pulse-Now']


def test_the_cookie_is_only_for_pulse(signed):
    client = signed()
    cookie = client.get_cookie('pulse_in', path='/pulse')
    assert cookie.http_only and cookie.secure and cookie.same_site == 'Lax' and cookie.max_age == 60 * 24 * 3600
    assert get(client, '/jj_admin').status_code == 401


def test_a_device_that_is_not_his_is_let_go_after_a_day(signed, monkeypatch):
    client = signed(mine=False)
    assert client.get_cookie('pulse_in', path='/pulse').max_age is None
    assert is_in(client)
    import routes.pulse as rt
    monkeypatch.setattr(rt, 'GUEST_SECONDS', -1)
    assert not is_in(client)


def test_a_sign_in_is_renewed_once_a_day(signed, monkeypatch):
    client = signed()
    assert 'Set-Cookie' not in get(client, '/pulse/state').headers
    import routes.pulse as rt
    monkeypatch.setattr(rt, 'RENEW_SECONDS', -1)

    def renews(answer):
        return any(cookie.startswith('pulse_in=') for cookie in answer.headers.getlist('Set-Cookie'))
    # Answers that can land after a sign-out mustn't renew: a page load, what a
    # closing page sends, anything else not asked for under the page's lock.
    assert not renews(get(client, '/pulse')) and not renews(get(client, '/pulse/download'))
    assert not renews(post(client, '/pulse/ops', headers={'X-Pulse-Leaving': '1'}, ops=[], since=0, list=''))
    assert renews(post(client, '/pulse/ops', ops=[], since=0, list='')) and renews(get(client, '/pulse/state'))


def test_sign_out_everywhere_ends_the_other_devices_too(signed, flask_app):
    here, phone = signed(), signed(using=flask_app.test_client())
    assert is_in(phone)
    assert post(here, '/pulse/signout', everywhere=True).get_json() == {'out': 1}
    for client in (here, phone):
        refused = get(client, '/pulse/state')
        # The count tells the device to forget its copy of the list.
        assert refused.status_code == 401 and refused.get_json()['out'] == 1
    assert get(signed(), '/pulse/state').status_code == 200     # by now it has one change, the signing out


def test_a_copy_of_the_cookie_stops_working_when_that_device_signs_out(signed, flask_app, monkeypatch):
    here, other, thief = signed(), signed(using=flask_app.test_client()), flask_app.test_client()
    thief.set_cookie('pulse_in', here.get_cookie('pulse_in', path='/pulse').value, path='/pulse', domain='localhost', secure=True)
    assert is_in(thief)
    post(here, '/pulse/signout')
    import routes.pulse as rt
    monkeypatch.setattr(rt, 'RENEW_SECONDS', -1)
    assert not is_in(thief) and 'id="signin"' in get(thief, '/pulse').get_data(as_text=True)
    assert is_in(other)                     # and nobody else is signed out
    TRY.forget()                            # a restart remembers it
    assert not is_in(thief) and is_in(other)


def test_a_sign_in_from_before_they_had_numbers_stays_and_gets_one(signed, client, flask_app, monkeypatch):
    signed()
    import routes.pulse as rt
    with flask_app.test_request_context(base_url='https://localhost'):
        old = rt._serializer().dumps({'login': rt.login_mark(), 'mine': True, 'out': 0})
    client.set_cookie('pulse_in', old, path='/pulse', domain='localhost', secure=True)
    assert is_in(client)
    with monkeypatch.context() as later:
        later.setattr(rt, 'RENEW_SECONDS', -1)
        assert is_in(client) and client.get_cookie('pulse_in', path='/pulse').value != old
    renewed = client.get_cookie('pulse_in', path='/pulse').value
    first, second, other = flask_app.test_client(), flask_app.test_client(), signed(using=flask_app.test_client())
    for thief, copy in ((first, old), (second, renewed)):
        thief.set_cookie('pulse_in', copy, path='/pulse', domain='localhost', secure=True)
    old_too = flask_app.test_client()       # another device from before
    with flask_app.test_request_context(base_url='https://localhost'):
        old_too.set_cookie('pulse_in', rt._serializer().dumps({'login': rt.login_mark(), 'mine': False, 'out': 0}),
                           path='/pulse', domain='localhost', secure=True)
    assert all(is_in(device) for device in (first, second, other, old_too))
    post(client, '/pulse/signout')
    for _ in range(2):
        assert not is_in(client) and not is_in(first) and not is_in(second)
        assert is_in(other) and is_in(old_too)
        TRY.forget()                        # and after a restart
    # The same signature can be spelled in four ways: that's no way around it.
    letters = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_'
    at = letters.index(old[-1])
    for n in range(at - at % 4, at - at % 4 + 4):
        first.set_cookie('pulse_in', old[:-1] + letters[n], path='/pulse', domain='localhost', secure=True)
        assert not is_in(first)
    # One that was never renewed can be signed out as well.
    copy = old_too.get_cookie('pulse_in', path='/pulse').value
    post(old_too, '/pulse/signout')
    old_too.set_cookie('pulse_in', copy, path='/pulse', domain='localhost', secure=True)
    assert not is_in(old_too) and is_in(other)


def test_a_sign_in_right_after_signing_out_everywhere_counts(db, monkeypatch):
    """Another device can sign in as soon as the new count is saved."""
    TRY.forget()
    old, new, real = TRY.sign_in(100), [], TRY._remember

    def right_after(head, writes=None):
        real(head, writes)
        if head.out and not new:
            new.append(TRY.sign_in(100))
    monkeypatch.setattr(TRY, '_remember', right_after)
    TRY.sign_out_everywhere()
    for _ in range(2):
        assert new[0] in TRY.sign_ins() and old not in TRY.sign_ins()
        TRY.forget()


def test_a_big_backup_can_still_be_put_back(signed):
    client = signed()
    lines = [{'id': f'line{n:08}', 'place': 'backlog', 'pos': n * 1024, 'text': f'{n} ' + 'é' * 3900} for n in range(900)]
    file = {'pulse': 2, 'notes': '', 'rules': [], 'lines': lines}
    assert len(json.dumps(file, ensure_ascii=False).encode()) > 6 * 1024 * 1024
    answer = client.post('/pulse/restore', data=json.dumps(file, ensure_ascii=False).encode(), content_type='application/json',
                         base_url='https://localhost', headers={'X-Pulse': '1'})
    assert answer.status_code == 200 and len(answer.get_json()['lines']) == 900


def test_a_sign_in_that_is_used_stays_and_one_that_is_not_is_forgotten(lite, monkeypatch):
    used, idle = TRY.sign_in(100), TRY.sign_in(100)
    late = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=60)
    monkeypatch.setattr(pulse_store, 'utc_now', lambda: late)
    assert TRY.sign_in(100, used) == used
    monkeypatch.setattr(pulse_store, 'utc_now', lambda: late + timedelta(seconds=60))
    TRY.sign_in(100)
    assert used in TRY.sign_ins() and idle not in TRY.sign_ins()
    TRY.sign_out(used, 100)
    assert TRY.sign_in(100, used) is None and used not in TRY.sign_ins()        # renewing doesn't bring it back


def test_calls_without_a_sign_in_are_limited(client, lite, monkeypatch):
    monkeypatch.setattr(extensions.limiter, 'enabled', True)
    extensions.limiter.reset()
    try:
        codes = [get(client, path).status_code for path in ['/pulse/state', '/pulse/checked'] * 20]
        assert codes[:30] == [401] * 30 and codes[30:] == [429] * 10
    finally:
        extensions.limiter.reset()


def test_a_new_password_ends_every_sign_in(signed, monkeypatch):
    client = signed()
    monkeypatch.setattr(config, 'ADMIN_PASSWORD', 'another one')
    assert not is_in(client)


def test_wrong_logins_count_with_the_admin_ones(signed, client, monkeypatch):
    monkeypatch.setattr(extensions.limiter, 'enabled', True)
    monkeypatch.setattr(extensions, '_login_locked', lambda key: True)
    assert post(client, '/pulse/signin', username=config.ADMIN_USERNAME, password=config.ADMIN_PASSWORD).status_code == 401


KEY = base64.b32encode(b'12345678901234567890').decode()     # the one in the standard's own examples


@pytest.mark.parametrize('seconds, code', [
    (1111111109, '081804'), (1111111111, '050471'), (1234567890, '005924'), (20000000000, '353130')])
def test_the_code_is_the_one_every_authenticator_app_shows(seconds, code):
    key, step = pulse_code.read_key(KEY), seconds // 30
    assert pulse_code.step_of(key, code, seconds) == step
    assert pulse_code.step_of(key, f'{code[:3]} {code[3:]}', seconds) == step       # as an app shows it
    assert pulse_code.step_of(key, code, seconds - 30) == step == pulse_code.step_of(key, code, seconds + 30)
    assert pulse_code.step_of(key, code, seconds + 90) is None
    assert [pulse_code.step_of(key, wrong, seconds) for wrong in ('', None, code[:5], code + '0', '\u0661' * 6)] == [None] * 5


@pytest.mark.parametrize('text, good', [
    (KEY, True), (f' {KEY[:4]} {KEY[4:].lower()} ', True), (base64.b32encode(b'x' * 17).decode().rstrip('='), True),
    (None, False), ('', False), ('ABCDEFGH', False), ('not a key, 0189', False), ('\u00e9' * 32, False)])
def test_what_is_a_key(text, good):
    assert (pulse_code.read_key(text) is not None) == good


@pytest.fixture
def live(client, lite, monkeypatch):
    """The live site's sign-in, on a clock that stands still until .at is changed:
    live(code) -> the status. .said: what was sent as an alert."""
    _admin_headers(monkeypatch)
    monkeypatch.setattr(config, 'PULSE_CODE_KEY', KEY)
    monkeypatch.setattr(pulse, 'real_site', lambda: True)
    monkeypatch.setattr(pulse_store, 'real_site', lambda: True)
    monkeypatch.setattr(pulse, 'time', type('Clock', (), {'time': staticmethod(lambda: go.at)}))
    monkeypatch.setattr(pulse.alerts, 'alert_throttled', lambda check, **more: check == 'pulse_code' and go.said.append(more['why']))

    def go(*code, password=None, using=client):
        more = {'code': code[0]} if code else {}
        return post(using, '/pulse/signin', username=config.ADMIN_USERNAME, password=password or config.ADMIN_PASSWORD,
                    mine=True, **more).status_code
    go.at, go.said = 1234567890, []
    go.code = lambda: pulse_code.code_for(pulse_code.read_key(KEY), int(go.at) // 30)
    return go


def test_the_real_list_asks_for_a_code_that_works_once(live, client, flask_app):
    assert 'data-code="1"' in get(client, '/pulse').get_data(as_text=True)
    for wrong in ((), ('123456',), (None,), (5924,), ('',)):
        assert live(*wrong) == 401 and not is_in(client)
    assert live(live.code(), password='wrong') == 401           # and that didn't use the code up
    assert live(live.code()) == 200 and is_in(client)
    assert 'data-code="1"' in get(client, '/pulse').get_data(as_text=True)         # for when it runs out
    other = flask_app.test_client()
    assert live(live.code(), using=other) == 401 and not is_in(other)
    live.at += 30
    assert live(live.code(), using=other) == 200 and is_in(other) and is_in(client)
    # An alert for each right password with a wrong code, none for a wrong password.
    assert live.said == ['the right password with a wrong code'] * 5 + ['the right password with a code that was used before']


def test_without_a_key_nobody_new_gets_in_and_who_is_in_stays(live, client, flask_app, monkeypatch):
    counted = []
    monkeypatch.setattr(pulse, 'count_wrong_login', lambda: counted.append(1))
    assert live(live.code()) == 200
    for key in (None, '', 'ABCDEFGH'):
        monkeypatch.setattr(config, 'PULSE_CODE_KEY', key)
        assert live('', using=flask_app.test_client()) == 401 and is_in(client)
    assert len(live.said) == 3 and 'PULSE_CODE_KEY' in live.said[0] and counted == []


def test_wrong_codes_count_like_wrong_passwords(live, client, monkeypatch):
    monkeypatch.setattr(extensions.limiter, 'enabled', True)
    extensions.limiter.reset()
    admin = _admin_headers(monkeypatch)
    try:
        assert [live('123456') for _ in range(9)] == [401] * 9
        assert get(client, '/jj_admin', headers=admin).status_code == 200
        client.delete_cookie('jj_admin')
        assert live('123456') == 401
        assert get(client, '/jj_admin', headers=admin).status_code == 401       # one budget for all of them
    finally:
        extensions.limiter.enabled = False
        extensions.limiter.reset()


def test_a_sign_in_to_the_practice_list_does_not_open_the_real_one(signed, monkeypatch):
    client = signed()                                           # staging asks for no code
    assert is_in(client) and 'data-code="0"' in get(client, '/pulse').get_data(as_text=True)
    monkeypatch.setattr(pulse, 'real_site', lambda: True)
    monkeypatch.setattr(pulse_store, 'real_site', lambda: True)
    assert not is_in(client)


def test_another_site_can_not_write(signed):
    client = signed()
    for headers in ({'Sec-Fetch-Site': 'cross-site'}, {'Origin': 'https://example.com'}):
        for path in ('/pulse/ops', '/pulse/restore', '/pulse/signout', '/pulse/signin'):
            assert post(client, path, headers=headers).status_code == 403
    assert client.post('/pulse/ops', json={'ops': []}, base_url='https://localhost').status_code == 403     # no X-Pulse


@pytest.mark.parametrize('body', [
    None, [], {}, {'ops': 'x', 'since': 0, 'list': ''}, {'ops': [1], 'since': 0, 'list': ''},
    {'ops': [], 'since': '0', 'list': ''}, {'ops': [{'id': 'x', 'by': 'y', 'kind': 'add'}], 'since': 0, 'list': ''},
    {'ops': [{}] * 201, 'since': 0, 'list': ''}])
def test_a_batch_that_is_not_one_is_refused(signed, body):
    client = signed()
    assert client.post('/pulse/ops', json=body, base_url='https://localhost', headers={'X-Pulse': '1'}).status_code == 400


def test_notes_may_be_bigger_than_the_sites_limit(signed):
    client = signed()
    answer = post(client, '/pulse/ops', ops=[Device('pc').op('notes', text='é' * 60000, over=0)], since=0, list='')
    assert answer.get_json()['notes']['text'] == 'é' * 60000
    assert post(client, '/pulse/ops', junk='x' * 1_100_000).status_code == 413


def test_a_failure_says_try_again_and_never_logs_the_words(signed, monkeypatch, capsys):
    client = signed()

    def broken(*args):
        raise RuntimeError('secret words near line 1')

    monkeypatch.setattr(pulse_store.PRACTICE, 'save', broken)
    monkeypatch.setattr(pulse_store.alerts, '_last_emit', {})           # it's sent once in a while only
    answer = post(client, '/pulse/ops', ops=[Device('pc').op('add', A, text='secret words')], since=0, list='')
    assert answer.status_code == 503
    logged = capsys.readouterr().out
    assert 'check=pulse_failed' in logged and 'exc=RuntimeError' in logged and 'secret' not in logged


def test_the_service_worker_may_cover_pulse_and_names_every_file_the_page_loads(client, signed):
    # Open to anyone: it holds file names only, and a signed-out device has to
    # be able to get the version that takes it away.
    worker = get(client, '/pulse/sw.js')
    assert worker.status_code == 200 and worker.mimetype == 'text/javascript'
    assert worker.headers['Service-Worker-Allowed'] == '/pulse' and 'Set-Cookie' not in worker.headers
    page = get(signed(), '/pulse').get_data(as_text=True)
    loaded = set(re.findall(r'"(/static/pulse/[^"]+)"', page))
    kept = set(json.loads(re.search(r'FILES = (\[.*?\]);', worker.get_data(as_text=True))[1]))
    assert loaded and loaded <= kept
    version = page.split('data-version="')[1].split('"')[0]
    for address in kept:
        answer = get(client, address)
        assert answer.status_code == 200 and answer.headers['X-Pulse-Version'] == version, address
    # Asked for as another version's, during a deploy: nothing may keep it under that name.
    other = get(client, '/static/pulse/view.js?v=another')
    assert other.headers['X-Pulse-Version'] == version and other.headers['Cache-Control'] == 'no-store'


def test_the_iphone_s_icon_has_a_background_and_the_pc_s_is_clear(client, signed):
    # iOS fills a clear one with black, and Chrome shows the PC's as it is.
    def picture(address):
        return Image.open(io.BytesIO(get(client, address).data))

    page = get(signed(), '/pulse').get_data(as_text=True)
    phone = picture(re.search(r'rel="apple-touch-icon" href="([^"]+)"', page)[1])
    assert phone.size == (180, 180) and phone.convert('RGBA').getchannel('A').getextrema() == (255, 255)
    for icon in json.loads(get(client, '/static/pulse/manifest.webmanifest').data)['icons']:
        pc = picture(icon['src'])
        assert icon['sizes'] == f'{pc.width}x{pc.height}' and pc.convert('RGBA').getpixel((0, 0))[3] == 0


def test_only_his_own_device_s_page_is_marked_to_be_kept(client, signed, flask_app):
    assert 'X-Pulse-Page' not in get(client, '/pulse').headers                      # the sign-in form
    assert get(signed(), '/pulse').headers['X-Pulse-Page'] == '1'
    assert 'X-Pulse-Page' not in get(signed(mine=False, using=flask_app.test_client()), '/pulse').headers


def test_the_page_still_opens_while_the_database_is_down(signed, monkeypatch):
    client = signed()

    def down():
        raise ConnectionError('no database')

    pulse_store.PRACTICE.forget()
    monkeypatch.setattr(pulse_store, 'db_cursor', down)
    assert 'view.js' in get(client, '/pulse').get_data(as_text=True)
    assert get(client, '/pulse/state').status_code == 503
