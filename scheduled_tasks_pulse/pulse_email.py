"""Pulse's morning email: how much is open, and two files. The .txt is the
list to read: today, the coming week, Backlog and every tab of Notes. The .zip
is everything, and Settings in Pulse can put the whole list back from it ("Put a
list back"), so each email is a backup too.

The words stay out of the email itself, so they don't show in the inbox or a
notification. The zip has no password: the mail is James's own, and a backup
that needs a password is lost along with it.

It also fills in the new day's repeats when nobody opened Pulse since 0300,
reads Google Calendar, and clears away what was closed or changed more than 90
days ago.

Anything that goes wrong raises, which run_job turns into an alert, so run it
through monitoring.run_job (monitoring/README.md has the Scheduler command).
When the job never runs, the pulse_email check in datasets/health_checks.yaml
alerts. Neither the log nor an alert may hold a line's words, so what's raised
here says only what kind of error it was and where.
"""

import io
import json
import re
import smtplib
import ssl
import traceback
import zipfile
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage

import config
from functions import pulse_calendar, pulse_days, pulse_store

PAGE = 'https://www.jamesapplewhite.com/pulse'
STORE = pulse_store.REAL
SHOWN = 8               # days, like the page: today and the seven after it
DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']


def name(day):
    return f'{DAYS[day.weekday()]} {day.month}/{day.day}'


def plain(text):
    """Without the marks for bold and links."""
    text = re.sub(r'\[([^\]]+)\]\((https?:[^)\s]+)\)', r'\1 \2', text)
    return re.sub(r'\*\*(.+?)\*\*(?!\*)', r'\1', text)


def as_text(found, today):
    """The list as the page shows it, from pulse_store's everything().
    Returns the words, and how many lines are open today and in Backlog."""
    under, days, backlog = defaultdict(list), defaultdict(lambda: defaultdict(list)), []
    for line in sorted(found['lines'], key=lambda line: (line['pos'], line['id'])):
        if line['state'] != 'open':
            continue
        if line['place'] == 'sub':
            under[line['parent']].append(line)
        elif line['place'] == 'backlog':
            backlog.append(line)
        elif line['place'] == 'day':
            days[max(date.fromisoformat(line['day']), today)][line['part']].append(line)

    def tree(lines, depth=0):
        for line in lines:
            yield '    ' * depth + '- ' + plain(line['text'])
            yield from tree(under[line['id']], depth + 1)

    def touched(line):          # not just a repeat that is filled in ahead
        filled = line['series'] or line.get('cal')
        return line['own'] or not filled or any(map(touched, under[line['id']]))

    out = []
    holidays = found.get('holidays', {})
    for n in range(SHOWN):
        day = today + timedelta(n)
        holiday = holidays.get(day.isoformat())
        out.append(name(day) + (', today' if not n else '') + (f' ({holiday})' if holiday else ''))
        for part, title in (('a', ''), ('m', 'MORN'), ('d', 'WORK' if day.weekday() < 5 else 'DAY'), ('e', 'EVE')):
            if days[day][part]:
                out += ([title] if title else []) + list(tree(days[day][part]))
        out.append('')
    later = [(day, line) for day in sorted(days) if day >= today + timedelta(SHOWN)
             for part in 'amde' for line in days[day][part] if touched(line)]
    if later:
        out += ['Later'] + [f'{name(day)}: {text}' if text.startswith('- ') else text
                            for day, line in later for text in tree([line])] + ['']
    out += ['Backlog', *tree(backlog), '', 'Notes', found['notes'], '']
    for tab in found.get('tabs', ()):
        if tab['id']:
            out += [tab['name'], tab['notes'], '']
    return '\n'.join(out), sum(map(len, days[today].values())), len(backlog)


def message(found, today):
    text, count, backlog = as_text(found, today)
    file, inside = f'pulse-{today.isoformat()}', io.BytesIO()
    mail = EmailMessage()
    mail['Subject'] = f'Pulse: {name(today)}, {count} open'
    mail['From'], mail['To'] = config.GMAIL_SENDER_EMAIL, config.GMAIL_RECEIVER_EMAIL
    mail.set_content(f"""{PAGE}

{count} open today, {backlog} in Backlog.

{file}.txt is the list to read.
{file}.zip is the backup. To put it back: Pulse, Settings, "Put a list back".
""")
    mail.add_attachment('\ufeff' + text, filename=f'{file}.txt')     # the mark at the start says UTF-8, or an é can come out wrong
    with zipfile.ZipFile(inside, 'w', zipfile.ZIP_DEFLATED) as zipped:      # settings.js reads it back
        zipped.writestr(f'{file}.json', json.dumps(found, ensure_ascii=False))
    mail.add_attachment(inside.getvalue(), maintype='application', subtype='zip', filename=f'{file}.zip')
    return mail


def send(mail):
    if not (config.GMAIL_SENDER_EMAIL and config.GMAIL_RECEIVER_EMAIL and config.GMAIL_PASS):
        raise RuntimeError('the GMAIL_ settings are missing')
    with smtplib.SMTP('smtp.gmail.com', 587, timeout=30) as server:
        server.starttls(context=ssl.create_default_context())
        server.login(config.GMAIL_SENDER_EMAIL, config.GMAIL_PASS)
        server.send_message(mail)


def main():
    now = datetime.now(timezone.utc)
    STORE.new_day(now)
    pulse_calendar.refresh(STORE, now)      # never raises: the email goes out either way
    found = STORE.everything()
    send(message(found, pulse_days.today_at(now)))
    STORE.emailed(now)
    cleared = STORE.forget_old(now)
    pulse_store.PRACTICE.forget_old(now)    # staging's list has no email of its own
    print(f"pulse_email: sent, {len(found['lines'])} lines in the file, {cleared} old ones cleared")


if __name__ == '__main__':
    failed = None
    try:
        main()
    except Exception as e:      # its message can quote a line, or the address
        at = ' < '.join(f'{f.name}:{f.lineno}' for f in reversed(traceback.extract_tb(e.__traceback__)[-4:]))
        failed = f'{type(e).__name__} at {at}'
    if failed:
        raise RuntimeError(failed)
