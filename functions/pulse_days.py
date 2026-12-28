"""Pulse's days: which day it is, where a day's lines start in the order, and
on which days a repeat is due. No database and no clock of its own, so tests
can hand it any moment.

static/pulse/list.js works out the same on the device, for when it's offline
and for the "Next" column in Settings."""

import calendar
import re
from datetime import date, timedelta

from helpers import PACIFIC

# A new day starts at 0300 Pacific, not midnight: a late evening still
# belongs to the day it started in.
NEW_DAY_HOUR = 3

# Top of the day (no heading), morning, day, evening.
PARTS = ('a', 'm', 'd', 'e')

_EPOCH = date(1970, 1, 1)


def today_at(now):
    """The day it is in Pulse at `now` (an aware datetime). Counted on the
    wall clock, so the two nights a year the clocks change work out too."""
    wall = now.astimezone(PACIFIC).replace(tzinfo=None)
    return (wall - timedelta(hours=NEW_DAY_HOUR)).date()


def late(hhmm):
    """A time as Pulse's day counts it (P.late() in list.js). 0030 is 2430, the
    end of the evening: the new day only starts at 0300. '' stays ''."""
    return f'{int(hhmm[:2]) + 24}{hhmm[2:]}' if hhmm and int(hhmm[:2]) < NEW_DAY_HOUR else hhmm


# When the morning and the day end, until James sets it in Settings. The evening
# goes on until the new day. P.ENDS in list.js.
ENDS = {'week_m': '0600', 'week_d': '1500', 'weekend_m': '1000', 'weekend_d': '1800'}


def part_at(day, hhmm, ends=ENDS):
    """The part of the day a time falls in (P.partAt() in list.js)."""
    which = 'week' if day.weekday() < 5 else 'weekend'
    return 'm' if late(hhmm) < late(ends[which + '_m']) else 'd' if late(hhmm) < late(ends[which + '_d']) else 'e'


def first_pos(day):
    """Where the first line of a day goes in the order. Every day has a
    million numbers of its own, so a line left over from an earlier day
    comes before today's without being moved. None (Backlog, sub lines) is 0."""
    return 0 if day is None else (day - _EPOCH).days * 1_000_000 + 500_000


##### a line's time #####

# "0815 - bake" or "0900-1100 - choir", in bold or not.
_TIME = re.compile(r'\**((?:[01]\d|2[0-3])[0-5]\d)(?:-\d{4})? ?- ')


def time_of(text):
    """The time a line starts with, or ''."""
    found = _TIME.match(text)
    return found[1] if found else ''


def without_time(text):
    found = _TIME.match(text)
    return text[found.end():] if found else text


def at_time(text, was, now):
    """A line that starts at `was`, moved to `now`. Any other line stays as it is."""
    found = _TIME.match(text)
    if not (now and found and found[1] == was):
        return text
    return text[:found.start(1)] + now + text[found.end(1):]


##### repeats #####

# How often a repeat is due: every week, every other week, or once a month on
# day N, on the Nth weekday or on the last day.
WEEKLY, MONTHLY = ('week', 'week2'), ('day', 'nth', 'last')


def _in_month(rule, day):
    last = calendar.monthrange(day.year, day.month)[1]
    if rule['how'] == 'last':
        return day.day == last
    if rule['how'] == 'day':            # the 31st of a shorter month is its last day
        return day.day == min(rule['month_day'], last)
    if day.weekday() != rule['month_wd']:
        return False
    return day.day + 7 > last if rule['month_nth'] == -1 else (day.day + 6) // 7 == rule['month_nth']


def _first_week(rule):
    """Every other week: the Monday of the first time it's due, on or after
    the start date. That week counts, the next one doesn't, and so on."""
    due = {weekday for _part, _time, weekdays in rule['slots'] for weekday in weekdays}
    days = [rule['starts'] + timedelta(n) for n in range(7)]
    first = next((d for d in days if d.weekday() in due), days[0])
    return first - timedelta(first.weekday())


def slots_on(rule, day):
    """Where a repeat lands on this day: [(slot, part, time), ...], empty on
    most days. A slot's name is its part, and 'e2' for a second one there."""
    if rule['ends'] and day > rule['ends']:
        return []
    if rule['how'] in MONTHLY:
        return [(rule['month_part'], rule['month_part'], '')] if _in_month(rule, day) else []
    if rule['how'] == 'week2' and (day < rule['starts'] or (day - _first_week(rule)).days // 7 % 2):
        return []
    found, seen = [], {}
    for part, time, weekdays in rule['slots']:
        seen[part] = seen.get(part, 0) + 1
        if day.weekday() in weekdays:
            found.append((part if seen[part] == 1 else f'{part}{seen[part]}', part, time))
    return found


def in_time(items, time):
    """The items in their own order, except that the ones with a time trade
    places until their times go up."""
    timed = iter(sorted((x for x in items if time(x)), key=lambda x: late(time(x))))
    return [next(timed) if time(x) else x for x in items]
