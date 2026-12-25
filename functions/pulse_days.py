"""Pulse's days: which day it is, and where a day's lines start in the order.
No database and no clock of its own, so tests can hand it any moment.

static/pulse/list.js works out the same day on the device, for when it's
offline."""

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


def first_pos(day):
    """Where the first line of a day goes in the order. Every day has a
    million numbers of its own, so a line left over from an earlier day
    comes before today's without being moved. None (Backlog, sub lines) is 0."""
    return 0 if day is None else (day - _EPOCH).days * 1_000_000 + 500_000
