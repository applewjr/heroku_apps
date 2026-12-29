"""Pulse's morning email (scheduled_tasks_pulse/pulse_email.py), run whole
through monitoring/run_job.py with a fake mail server and database: its files
hold the list, one of them puts the list back, and a failure is loud without a word of
it. Made-up lines only, the repo is public.
"""

import io
import json
import os
import smtplib
import sys
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
import yaml

import config
from functions import pulse_calendar, pulse_days, pulse_store
from monitoring import run_job
from pulse_fakes import RULE_PLACE, Device, Lite, MySQL, under

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE = pulse_store.REAL


class Mail:
    """The mail server: what it was sent, or `refuses` as Gmail would."""

    def __init__(self, refuses=None):
        self.sent, self.refuses, self.secure = [], refuses, False

    def __call__(self, host, port, timeout):
        assert host == 'smtp.gmail.com' and timeout
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def starttls(self, context):
        self.secure = context.check_hostname

    def login(self, user, password):
        assert self.secure and (user, password) == ('from@example.com', 'pass')

    def send_message(self, mail):
        if self.refuses:
            raise self.refuses
        self.sent.append(mail)


@pytest.fixture(params=['lite', 'mysql'])
def db(request, tmp_path, monkeypatch):
    if request.param == 'mysql' and not MySQL.running():
        pytest.skip('no throwaway MySQL on 127.0.0.1:33999')
    base = Lite(tmp_path) if request.param == 'lite' else MySQL()
    monkeypatch.setattr(pulse_store, 'db_cursor', base.cursor)
    STORE.forget()
    yield base
    STORE.forget()
    base.drop()


@pytest.fixture
def run(monkeypatch, capsys):
    for name, value in (('SENDER_EMAIL', 'from@example.com'), ('RECEIVER_EMAIL', 'to@example.com'), ('PASS', 'pass')):
        monkeypatch.setattr(config, 'GMAIL_' + name, value)
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.setattr(sys, 'argv', list(sys.argv))

    def go(mail):
        monkeypatch.setattr(smtplib, 'SMTP', mail)
        code = run_job.run(os.path.join(ROOT, 'scheduled_tasks_pulse', 'pulse_email.py'))
        said = capsys.readouterr()
        return code, said.out + said.err
    return go


def fill(days_ago=0):
    """A list with some of everything, put in `days_ago`."""
    now = datetime.now(timezone.utc) - timedelta(days_ago)
    today, pc, ops, last = pulse_days.today_at(now), Device('pc'), [], {}

    def add(text, to):
        ops.append(pc.op('add', f'line{len(ops):06}', at=now, text=text, to=to, after=last.get(str(to))))
        last[str(to)] = ops[-1]['line']
        return ops[-1]['line']

    def on(n, part):
        return {'place': 'day', 'day': (today + timedelta(n)).isoformat(), 'part': part}

    first = add('0900 - call **the** office', on(0, 'd'))
    add('ask about [the form](https://example.com/form)', under(add('and the fee', under(first))))
    done = add('done already', on(0, 'd'))
    add('far away', on(12, 'e'))
    add('someday', {'place': 'backlog'})
    cat = add('feed the cat', RULE_PLACE)
    add('wet food', under(cat))
    ops += [pc.op('rule', cat, at=now, set={'slots': [['m', '', [0, 1, 2, 3, 4, 5, 6]]]}), pc.op('check', done, at=now),
            pc.op('notes', at=now, text='a note\n\tand more é', over=0),
            pc.op('tab', tab='tablinks', at=now, name='Links'), pc.op('notes', tab='tablinks', at=now, text='a link', over=0)]
    head = STORE.head()
    assert all(r['ok'] for r in STORE.save(ops, head.rev, head.list_id, now)['results'])


def words(mail):
    """The list to read, from the first of the email's two files."""
    file = next(mail.iter_attachments())
    assert file.get_content_type() == 'text/plain' and file.get_filename().endswith('.txt')
    return file.get_content().removeprefix('\ufeff')


def test_the_email_is_short_with_the_list_and_a_backup_attached(db, run):
    fill(days_ago=1)
    mail = Mail()
    code, out = run(mail)
    assert code == 0 and 'JJ_PULSE source=job:pulse_email' in out and 'JJ_ALERT' not in out, out
    assert not any(word in out for word in ('office', 'cat', 'note', 'example'))
    [mail] = mail.sent
    today = pulse_days.today_at(datetime.now(timezone.utc))
    assert mail['To'] == 'to@example.com' and mail['Subject'] == f'Pulse: {today:%a} {today.month}/{today.day}, 2 open'
    body = mail.get_body().get_content()
    assert body.startswith('https://www.jamesapplewhite.com/pulse\n\n2 open today, 1 in Backlog.\n')
    assert not any(word in body for word in ('office', 'cat', 'someday', 'a note'))
    text = words(mail)
    title = 'WORK' if today.weekday() < 5 else 'DAY'
    assert text.startswith(f"""{today:%a} {today.month}/{today.day}, today
MORN
- feed the cat
    - wet food
""")
    assert f"""{title}
- 0900 - call the office
    - and the fee
        - ask about the form https://example.com/form
""" in text
    assert text.count('- feed the cat\n') == 8 and 'done already' not in text        # as many days as the page shows
    late = today + timedelta(11)
    assert f'Later\n{late:%a} {late.month}/{late.day}: - far away\n\nBacklog\n- someday\n\nNotes\na note\n\tand more é\n\nLinks\na link\n' in text

    # The file, put back into a list that lost it all.
    [_words, file] = mail.iter_attachments()
    assert file.get_filename() == f'pulse-{today.isoformat()}.zip'
    with zipfile.ZipFile(io.BytesIO(file.get_content())) as zipped:
        [inside] = zipped.namelist()
        found, before = json.loads(zipped.read(inside)), STORE.everything()
    now = datetime.now(timezone.utc)
    head, phone = STORE.head(), Device('phone')
    STORE.save([phone.op('remove', line['id']) for line in found['lines'] if not line['parent']] +
               [phone.op('notes', text='gone', over=10 ** 6)], head.rev, head.list_id, now)
    assert not [line for line in STORE.everything()['lines'] if line['state'] == 'open']
    STORE.restore(found, now)
    after = STORE.everything()

    def same(what):
        return ([{k: v for k, v in line.items() if k not in ('rev', 'text_rev')} for line in what['lines']], what['notes'],
                [{k: v for k, v in rule.items() if k != 'rev'} for rule in what['rules']])

    assert same(after) == same(before)


def test_old_lines_are_cleared_from_the_practice_list_too(db, run):
    old, pc = datetime.now(timezone.utc) - timedelta(100), Device('pc')
    for store in (STORE, pulse_store.PRACTICE):
        store.forget()
        store.save([pc.op('add', 'aaaaaaaa', at=old, text='old', to={'place': 'backlog'}, after=None), pc.op('check', 'aaaaaaaa', at=old)], 0, '', old)
        store.save([pc.op('add', 'bbbbbbbb', text='open', to={'place': 'backlog'}, after=None, at=old + timedelta(99))], 0, store.head().list_id, old + timedelta(99))
        assert [line['text'] for line in store.everything()['lines']].count('old') == 1
    assert run(Mail())[0] == 0
    for store in (STORE, pulse_store.PRACTICE):
        assert [line['text'] for line in store.everything()['lines']] == ['open']


def test_the_check_is_quiet_until_the_first_email_and_then_counts_hours(db, run):
    with open(os.path.join(ROOT, 'datasets', 'health_checks.yaml'), encoding='utf-8') as file:
        check = yaml.safe_load(file)['pulse_email']
    assert "k = 'emailed'" in check['sql'] and check['compare'] == '<='

    def hours():
        with db.cursor() as (_conn, cursor):
            cursor.execute(check['sql'].rstrip().rstrip(';'))
            return cursor.fetchone()[0]

    if isinstance(db, MySQL):               # SQLite has no TIMESTAMPDIFF
        assert hours() == 0
    fill()
    assert run(Mail())[0] == 0
    if isinstance(db, MySQL):
        assert hours() == 0
        STORE.emailed(datetime.now(timezone.utc) - timedelta(hours=26, minutes=5))
        assert hours() == 26 > check['threshold']


@pytest.mark.parametrize('refuses', [smtplib.SMTPRecipientsRefused({'to@example.com': (550, b'secret office')}), OSError('call the office')])
def test_a_failure_is_loud_and_holds_no_words(tmp_path, monkeypatch, run, refuses):
    monkeypatch.setattr(pulse_store, 'db_cursor', Lite(tmp_path).cursor)
    STORE.forget()
    fill()
    code, out = run(Mail(refuses))
    assert code == 1 and 'JJ_ALERT check=job:pulse_email sev=crit' in out and type(refuses).__name__ in out
    assert 'office' not in out and 'example.com' not in out
    with pulse_store.db_cursor() as (_conn, cursor):
        cursor.execute("SELECT v FROM pulse_kv WHERE k = 'emailed'")
        assert cursor.fetchone() is None                     # so the check notices too
    monkeypatch.setattr(config, 'GMAIL_PASS', None)
    code, out = run(Mail())
    assert code == 1 and 'RuntimeError' in out
    STORE.forget()


@pytest.mark.parametrize('answers', [True, False])
def test_the_calendar_is_read_first_and_never_stops_the_email(db, run, monkeypatch, answers):
    today = pulse_days.today_at(datetime.now(timezone.utc))
    day = {n: (today + timedelta(n)).isoformat() for n in range(3)}

    def get(url, params, timeout):
        if not answers:
            raise ConnectionError(url)
        name, title = ('hol', 'A Holiday') if 'hol' in url else ('home', 'secret errand')
        items = [{'id': name, 'summary': title, 'start': {'date': day[0]}, 'end': {'date': day[1]}}]
        return type('Response', (), {'status_code': 200,
                                     'json': lambda self: {'accessRole': 'reader', 'items': items}})()

    monkeypatch.setattr(config, 'GCAL_KEY_JSON', '{}')
    monkeypatch.setattr(config, 'GCAL_CALENDARS', json.dumps(
        [{'name': 'Home', 'id': 'home-id'}, {'name': 'Holidays', 'id': 'hol-id', 'holidays': True}]))
    monkeypatch.setattr(pulse_calendar, 'session', lambda key: type('Session', (), {'get': staticmethod(get)})())
    pulse_calendar.forget()
    fill()
    mail = Mail()
    code, out = run(mail)
    assert code == 0 and len(mail.sent) == 1 and 'secret' not in out and 'home-id' not in out, out
    text = words(mail.sent[0])
    assert ('- secret errand\n' in text) is answers
    assert (f'{today:%a} {today.month}/{today.day}, today (A Holiday)\n' in text) is answers
