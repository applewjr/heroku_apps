"""Pulse's repeats: the lines they put in the days.

A repeat is a line in Settings with others under it (place 'rule' in
functions/pulse_ops.py) and a rule for when it's due (pulse_days.slots_on()).
Its copies are ordinary lines, made for today and the 13 days after it, so a
phone that was offline for a week still has its days.

What James did to a copy stays: one that was checked off or removed is never
made again, and one with words typed in, or put on another day by hand, is
never taken away.
"""

from collections import defaultdict
from datetime import timedelta

from functions.pulse_days import at_time, first_pos, in_time, late, slots_on, time_of
from functions.pulse_ops import LIVE, new_id

DAYS_AHEAD = 14         # with today

# A sub line's slot is its copy's with this in front, so the two of a repeat
# that's due twice a day aren't mixed up.
SUB = '-'


def refill(book, repeats=None):
    """Make the days what the repeats say. `repeats`: the ids of the ones that
    were changed. None is for a new day: it makes what isn't there yet and
    touches nothing else."""
    book.load_copies()
    _Refill(book, repeats).run()


class _Refill:
    def __init__(self, book, repeats):
        self.book, self.new_day = book, repeats is None
        self.repeats = [row['id'] for row in book.kids(None) if row['place'] == 'rule']       # in the order of Settings
        self.todo = self.repeats if self.new_day else sorted(repeats)
        self.days = [book.today + timedelta(n) for n in range(DAYS_AHEAD)]
        self.copies, self.subs = defaultdict(list), {}
        for row in book.rows.values():
            if not row['slot'] or row['series_day'] < book.today:
                continue
            key = (row['series'], row['series_day'])
            if not row['slot'].startswith(SUB):
                self.copies[key].append(row)
            elif (*key, row['slot'][1:]) not in self.subs or row['state'] != 'off':
                self.subs[(*key, row['slot'][1:])] = row
        self.place = defaultdict(list)      # (day, part) -> the copies that still have to get their place there

    def run(self):
        for id in self.todo:
            repeat, rule = self.book.get(id), self.book.rules.get(id)
            on = repeat is not None and repeat['state'] == 'open' and repeat['place'] == 'rule'
            for day in self.days:
                if on:
                    self._fill(repeat, rule, day)
                elif day > self.book.today or not (rule and slots_on(rule, day)):
                    # It was stopped. What's on today's list already stays
                    # there, but not when Undo took the whole repeat back.
                    for copy in self.copies[id, day]:
                        self._let_go(copy)
        there = defaultdict(list)
        for row in self.book.kids(None) if self.place else ():
            if row['place'] == 'day':
                there[self.book.shown_on(row['day']), row['part']].append(row)
        for (day, part), rows in self.place.items():
            self._put_in_order(day, part, rows, [r for r in there[day, part] if r not in rows])

    def _fill(self, repeat, rule, day):
        """One repeat on one day: which of its copies to keep, make or let go."""
        want = {slot: (part, time) for slot, part, time in slots_on(rule, day)} if rule else {}
        have = self.copies[repeat['id'], day]
        got, others = {}, []
        for copy in have:
            if copy['state'] != 'off' and copy['slot'] in want and copy['slot'] not in got:
                got[copy['slot']] = copy
            elif copy['state'] != 'off':
                others.append(copy)
        free = [slot for slot in want if slot not in got]
        # Changed from morning to evening: the same copy, elsewhere. The one that
        # was checked off already counts too.
        for copy in sorted(others, key=lambda r: (r['state'] != 'open', r['slot'])):
            if free and not self.new_day:
                slot = free.pop(0)
                got[slot] = copy
                self._change_slot(copy, slot, want[slot][0])
            elif free:
                free.pop(0)
            elif not self.new_day:
                self._let_go(copy)
        for slot in free:
            off = [r for r in have if r['state'] == 'off' and r not in got.values()]
            got[slot] = self._make(repeat, rule, day, slot, *want[slot], next((r for r in off if r['slot'] == slot), off[0] if off else None))
        if not self.new_day:
            for slot, copy in got.items():
                if copy['state'] in LIVE and not copy['own']:
                    self._match(copy, repeat, rule, *want[slot])

    @staticmethod
    def _by_hand(copy):
        """Was it put somewhere else by hand?"""
        return copy['place'] != 'day' or copy['day'] != copy['series_day'] or copy['part'] != copy['slot'][0]

    def _change_slot(self, copy, slot, part):
        by_hand, was = self._by_hand(copy), copy['slot']
        for key, sub in [(k, r) for k, r in self.subs.items() if k[1:] == (copy['series_day'], was) and self._is_under(r, copy)]:
            self.book.set(sub, slot=SUB + slot)
            self.subs[(*key[:2], slot)] = self.subs.pop(key)
        self.book.set(copy, slot=slot)
        if copy['state'] in LIVE and not copy['own'] and not by_hand:
            self.book.set(copy, part=part)
            self._needs_place(copy)

    def _is_under(self, row, top):
        while row is not None and row['parent']:
            if row['parent'] == top['id']:
                return True
            row = self.book.get(row['parent'])
        return False

    def _let_go(self, copy):
        if copy['state'] in LIVE and not self.book.typed(copy) and not self._by_hand(copy):
            for row in [copy] + self._all_under(copy):
                self.book.set(row, state='off')

    def _make(self, repeat, rule, day, slot, part, time, off):
        fields = {'place': 'day', 'day': day, 'part': part, 'parent': None, 'slot': slot, 'state': 'open',
                  'once': int(rule['if_missed'] == 'drop')}
        text = self._words(repeat, repeat, time)
        if off is not None:
            if off['slot'] != slot:
                self._change_slot(off, slot, part)
            self.book.set(off, words=True, text=text, **fields)
            copy = off
        else:
            copy = self.book.new(new_id(), text, own=0, series=repeat['id'], series_day=day, **fields)
            self.copies[repeat['id'], day].append(copy)
        self._needs_place(copy)
        self._match_subs(copy, repeat, repeat, time, slot)
        return copy

    @staticmethod
    def _words(row, repeat, time):
        """A line of the repeat, as it is in a slot with a time of its own. A
        sub line that starts when the repeat does moves along with it."""
        was = time_of(repeat['text'])
        if time and not was:
            return f"{time} - {row['text']}" if row is repeat else row['text']
        return at_time(row['text'], was, time)

    def _match(self, copy, repeat, rule, part, time):
        """An untouched copy follows the repeat it's from."""
        text, once = self._words(repeat, repeat, time), int(rule['if_missed'] == 'drop')
        if copy['text'] != text:
            if time_of(copy['text']) != time_of(text) and not self._by_hand(copy):
                self._needs_place(copy)
            self.book.set(copy, words=True, text=text)
        if copy['once'] != once:
            self.book.set(copy, once=once)
        if repeat['id'] in self.book.moved and copy['day'] > self.book.today and not self._by_hand(copy):
            self._needs_place(copy)
        kept = {row['id'] for row in self._all_under(repeat)}
        self._match_subs(copy, repeat, repeat, time, copy['slot'])
        for row in self._all_under(copy):
            if row['series'] and row['series'] not in kept and not self.book.typed(row):
                self.book.set(row, state='off')

    def _all_under(self, row):
        """The open lines under it, at any depth. Not the missed copies folded there."""
        kids = self.book.kids(row['id'])
        return kids + [r for kid in kids for r in self._all_under(kid)]

    def _match_subs(self, into, like, repeat, time, slot):
        """The lines under a copy, in the order the repeat has them."""
        before, day = None, into['series_day']
        for sub in self.book.kids(like['id']):
            text = self._words(sub, repeat, time)
            row = self.subs.get((sub['id'], day, slot))
            if row is not None and row['state'] != 'off' and (row['own'] or row['state'] != 'open'):
                if row['state'] == 'open' and row['parent'] == into['id']:
                    before = row
                continue                    # James's words, or checked off
            if row is None:
                row = self.subs[sub['id'], day, slot] = self.book.new(
                    new_id(), text, own=0, place='sub', parent=into['id'], series=sub['id'], series_day=day, slot=SUB + slot,
                    pos=self._after(before, into))
            elif row['state'] == 'off' or row['parent'] != into['id'] or sub['id'] in self.book.moved:
                self.book.set(row, words=row['text'] != text, state='open', text=text, parent=into['id'], pos=self._after(before, into, row))
            elif row['text'] != text:
                self.book.set(row, words=True, text=text)
            before = row
            self._match_subs(row, sub, repeat, time, slot)

    def _after(self, before, into, but=None):
        there = [r for r in self.book.kids(into['id']) if r is not but]
        return self.book.room(there, there.index(before) + 1 if before is not None else 0, 0)

    # ---- the order within a day

    def _needs_place(self, copy):
        rows = self.place[copy['series_day'], copy['slot'][0]]
        if copy not in rows:
            rows.append(copy)

    def _put_in_order(self, day, part, rows, there):
        """The copies of a day come in the order of Settings, except that the
        ones with a time trade places until their times go up. Each of `rows`
        goes next to the one before it in that order, but one with a time never
        on the wrong side of an appointment. The other lines `there` stay where
        they are."""
        book, order = self.book, []
        for id in self.repeats:
            rule = book.rules.get(id)
            slots = [slot for slot, at, _time in slots_on(rule, day) if at == part] if rule else []
            order += sorted((r for r in self.copies[id, day] if r['slot'] in slots and r['state'] == 'open'),
                            key=lambda r: slots.index(r['slot']))
        def time(row):
            return time_of(row['text'])

        # The timed ones that are there trade places with a new one too, unless
        # that day was put in another order by hand.
        if day > book.today and any(map(time, rows)) and [r for r in there if r in order] == in_time([r for r in order if r in there], time):
            rows = rows + [r for r in there if r in order and time(r)]
            there = [r for r in there if r not in rows]
        order = in_time(order, time)
        # Those with a time first: the others go next to them.
        for n, row in sorted(enumerate(order), key=lambda x: not time(x[1])):
            if row not in rows:
                continue
            before = next((r for r in reversed(order[:n]) if r in there), None)
            behind = next((r for r in order[n + 1:] if r in there), None)
            at = there.index(before) + 1 if before else there.index(behind) if behind else len(there)
            if time(row):           # after the last of James's and the calendar's that's earlier, before the next one
                others = [(i, late(time(r)) <= late(time(row))) for i, r in enumerate(there) if time(r) and r not in order]
                at = max([at, *(i + 1 for i, earlier in others if earlier)])
                at = min([at, *(i for i, earlier in others if not earlier and all(j < i for j, e in others if e))])
            book.set(row, pos=book.room(there, at, first_pos(day)))
            there.insert(at, row)
