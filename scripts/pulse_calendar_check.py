"""
Pulse's calendar check: does the robot account see the calendars, and only see them?

    env\\Scripts\\python scripts\\pulse_calendar_check.py KEYFILE ID [ID ...]

KEYFILE is the robot account's JSON key, kept outside the repo. An ID is a
calendar's id: the email address for an account's main calendar, otherwise the
one under "Integrate calendar" in its settings. Quote an ID that has a # in it.

For each calendar it prints what Google says the robot account may do ("reader"
is view only) and how many events it sees on each of the next 14 days, to hold
against Google Calendar. It counts what Pulse would show, so not the ones you
declined or "working from" marks. Counts only: no titles, no ids, never the key.
It reads and does nothing else: no database, no changes.
"""

import argparse
import json
import os
import sys
from datetime import datetime, time, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from functions import pulse_calendar, pulse_days  # noqa: E402
from helpers import PACIFIC  # noqa: E402

DAYS = 14


def read(client, calendar_id, first):
    """One calendar's column: what Google says, a count per day, and how many
    events came without their words. Or why it couldn't be read."""
    start, end = (PACIFIC.localize(datetime.combine(day, time()))
                  for day in (first, first + timedelta(days=DAYS)))
    try:
        role, found = pulse_calendar.events(client, calendar_id, start, end)
    except pulse_calendar.Refused as error:
        return {'role': 'failed', 'why': str(error)}
    except Exception as error:   # others can quote the address, which holds the id
        why = type(error).__name__
        if why == 'RefreshError':   # Google turned the key itself down
            why += f': {error.args[0]}'
        return {'role': 'failed', 'why': why}
    found = [event for event in found if pulse_calendar.shown(event)]
    per_day = [0] * DAYS
    for event in found:
        begins, ends = pulse_calendar.days_of(event)
        for n in range(max(0, (begins - first).days), min(DAYS, (ends - first).days + 1)):
            per_day[n] += 1
    wordless = sum(1 for e in found
                   if not e.get('summary') or e.get('visibility') in ('private', 'confidential'))
    return {'role': role, 'per_day': per_day, 'events': len(found), 'wordless': wordless}


def report(columns, first):
    def row(name, cells):
        print(f'{name:<13}' + ''.join(f'{cell:>16}' for cell in cells))

    row('', [f'calendar {n}' for n in range(1, len(columns) + 1)])
    row('Google says', [c['role'] for c in columns])
    for n in range(DAYS):
        day = first + timedelta(days=n)
        row(f'{day:%a} {day.month}/{day.day}',
            [c['per_day'][n] if 'per_day' in c else '-' for c in columns])
    row('events', [c.get('events', '-') for c in columns])
    row('without words', [c.get('wordless', '-') for c in columns])
    print('\nCalendars are numbered in the order you gave their ids. An event over '
          'several days counts on each of them.')


def problems(columns):
    for n, c in enumerate(columns, 1):
        if c['role'] == 'failed':
            yield f"calendar {n} couldn't be read. {c['why']}"
            if c['why'].startswith('404'):
                yield '  Either the id is wrong, or it isn\'t shared with the robot account.'
        elif c['role'] != 'reader':
            yield (f"calendar {n}: Google says \"{c['role']}\", not \"reader\". Share it as "
                   '"See event details", nothing more or less.')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('keyfile')
    parser.add_argument('ids', nargs='+', metavar='ID')
    args = parser.parse_args(argv)

    full = os.path.normcase(os.path.abspath(args.keyfile))
    if os.path.isfile(full) and full.startswith(os.path.normcase(ROOT + os.sep)):
        print('WARNING: that key file is inside the repo, which is public. Move it out.\n')
    try:
        with open(args.keyfile, encoding='utf-8') as file:
            client = pulse_calendar.session(json.load(file))
    except FileNotFoundError:
        # Only a path is printed back: something else typed here could be the key.
        if args.keyfile.lower().endswith('.json'):
            print(f'There is no file at {os.path.abspath(args.keyfile)}')
        else:
            print('The first thing after the script has to be the path of the .json key file.')
        print('In File Explorer, right-click the file, "Copy as path", and paste that.')
        return 1
    except Exception as error:   # its words could quote the file
        print(f"Couldn't use the key file ({type(error).__name__}). It should be the .json "
              'file Google downloaded.')
        return 1

    first = pulse_days.today_at(datetime.now(timezone.utc))
    columns = [read(client, calendar_id, first) for calendar_id in args.ids]
    report(columns, first)

    wrong = list(problems(columns))
    if any(c.get('wordless') for c in columns):
        print('\n"Without words" are events Pulse would have nothing to show for. Google hides '
              "the details of Private events from a view-only sharer, so that's the usual "
              'reason.')
    if wrong:
        print('\nNot ready:\n' + '\n'.join(wrong))
        return 1
    print(f'\nGood: the robot account can see all {len(columns)}, view only. Now hold the '
          'counts against Google Calendar. Google Tasks (the round check marks) are not '
          'events and are not counted.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
