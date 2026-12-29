"""Pulse's Google Calendar (functions/pulse_calendar.py): it can only read, it
never takes half an answer for a whole one, and nothing James typed is lost to
what Google says. A fake Google and made-up events, the repo is public.
"""

import json
import threading
from datetime import date, datetime, timedelta, timezone
from urllib.parse import unquote

import pytest

import config
from functions import pulse_calendar, pulse_event_note, pulse_ops, pulse_store
from helpers import PACIFIC
from pulse_fakes import BACKLOG, NOW, TODAY, Device, Lite, MySQL, day, under

STORE = pulse_store.PRACTICE


class Google:
    """A session that can only GET: anything else it is asked for isn't there.
    Each call gets the next of `answers`, a (status, body) pair."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def get(self, url, params, timeout):
        self.asked.append((url, dict(params), timeout))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, body = answer
        return type('Response', (), {'status_code': status, 'json': lambda self: body})()


class Calendars:
    """James's calendars in Google, as far as Pulse can tell: two of his own
    and the holidays. Change .events, then read()."""

    NAMES = {'home-id': 'Home', 'shared-id': 'Shared', 'hol#id': 'Holidays'}

    def __init__(self):
        self.events = {id: [] for id in self.NAMES}
        self.answers = {}           # id -> what it answers instead
        self.asked = []

    def get(self, url, params, timeout):
        calendar = unquote(url.split('/')[-2])
        self.asked.append((calendar, params['timeMin'][:13], params['timeMax'][:13]))
        status, body = self.answers.get(calendar) or (200, {'accessRole': 'reader', 'items': self.events[calendar]})
        if isinstance(body, Exception):
            raise body
        return type('Response', (), {'status_code': status, 'json': lambda self: body})()

    def read(self, days=0, hour=12, store=STORE):
        now = NOW + timedelta(days, hours=hour - 12)
        pulse_calendar.refresh(store, now)
        return pulse_calendar.trouble(store)


def all_day(id, title, n=0, days=1, **more):
    return {'id': id, 'summary': title, 'start': {'date': (TODAY + timedelta(n)).isoformat()},
            'end': {'date': (TODAY + timedelta(n + days)).isoformat()}, **more}


def timed(id, title, n=0, start='18:15', end='19:30', **more):
    def at(clock):
        wall = datetime.fromisoformat(f'{(TODAY + timedelta(n)).isoformat()}T{clock}')
        return {'dateTime': PACIFIC.localize(wall).isoformat()}
    return {'id': id, 'summary': title, 'start': at(start), 'end': at(end), **more}


@pytest.fixture(params=['lite', 'mysql'])
def db(request, tmp_path, monkeypatch):
    if request.param == 'mysql' and not MySQL.running():
        pytest.skip('no throwaway MySQL on 127.0.0.1:33999')
    base = Lite(tmp_path) if request.param == 'lite' else MySQL()
    monkeypatch.setattr(pulse_store, 'db_cursor', base.cursor)
    STORE.forget()
    yield base
    base.drop()


@pytest.fixture
def google(db, monkeypatch):
    fake = Calendars()
    monkeypatch.setattr(config, 'GCAL_KEY_JSON', '{}')
    monkeypatch.setattr(config, 'GCAL_CALENDARS', json.dumps(
        [{'name': name, 'id': id, 'holidays': name == 'Holidays'} for id, name in Calendars.NAMES.items()]))
    monkeypatch.setattr(pulse_calendar, 'session', lambda key: fake)
    pulse_calendar.forget()
    return fake


PC = Device('pc')


def send(*ops, days=0):
    head = STORE.head()
    answer = STORE.save(list(ops), head.rev, head.list_id, NOW + timedelta(days))
    return answer


def rows():
    """{words: the line} of everything that isn't closed."""
    return {line['text']: line for line in STORE.everything()['lines'] if line['state'] in ('open', 'miss')}


def shown(n=0, today=0):
    """[(part, words)] of the open lines day n has, as the page orders them."""
    wanted = TODAY + timedelta(n)
    lines = [r for r in STORE.everything()['lines'] if r['state'] == 'open' and r['place'] == 'day'
             and max(date.fromisoformat(r['day']), TODAY + timedelta(today)) == wanted]
    return [(r['part'], r['text']) for part in 'amde'
            for r in sorted(lines, key=lambda r: r['pos']) if r['part'] == part]


def under_it(words):
    top = rows()[words]['id']
    return [r['text'] for r in STORE.everything()['lines'] if r['parent'] == top]


# ---- reading Google

def two_weeks(client, calendar_id='made-up@example.com'):
    start = PACIFIC.localize(datetime(2030, 1, 7))
    return pulse_calendar.events(client, calendar_id, start, start + timedelta(days=14))


def test_every_page_is_read():
    google = Google((200, {'accessRole': 'reader', 'items': [{'summary': 'one'}], 'nextPageToken': 'p2'}),
                    (200, {'accessRole': 'reader', 'items': [{'summary': 'two'}]}))
    assert two_weeks(google, 'made#up@stand-in.example') == (
        'reader', [{'summary': 'one'}, {'summary': 'two'}])
    (url, first, timeout), (_, second, _) = google.asked
    assert url.endswith('/calendars/made%23up%40stand-in.example/events')
    assert first['singleEvents'] == 'true' and timeout
    assert first['timeMin'] == '2030-01-07T00:00:00-08:00'
    assert 'pageToken' not in first and second['pageToken'] == 'p2'


@pytest.mark.parametrize('body, why', [
    ({'error': {'message': 'Not Found', 'errors': [{'reason': 'notFound'}]}}, '404 notFound: Not Found'),
    ({}, '404'),
])
def test_a_page_that_fails_is_not_half_an_answer(body, why):
    google = Google((200, {'items': [{'summary': 'one'}], 'nextPageToken': 'p2'}), (404, body))
    with pytest.raises(pulse_calendar.Refused) as refused:
        two_weeks(google)
    assert str(refused.value) == why


def test_the_key_is_only_asked_for_reading(monkeypatch):
    from google.oauth2 import service_account
    asked = []
    monkeypatch.setattr(service_account.Credentials, 'from_service_account_info',
                        lambda key, scopes: asked.extend(scopes))
    pulse_calendar.session({})
    assert asked == ['https://www.googleapis.com/auth/calendar.events.readonly']


@pytest.mark.parametrize('start, end, days', [
    # All day: the end date is the day after.
    ({'date': '2030-01-07'}, {'date': '2030-01-08'}, (7, 7)),
    ({'date': '2030-01-07'}, {'date': '2030-01-10'}, (7, 9)),
    # Timed, told in another zone: it's the Pacific day that counts.
    ({'dateTime': '2030-01-08T03:00:00Z'}, {'dateTime': '2030-01-08T04:00:00Z'}, (7, 7)),
    # Over before the next day starts at 0300: still one day.
    ({'dateTime': '2030-01-07T23:00:00-08:00'}, {'dateTime': '2030-01-08T01:00:00-08:00'}, (7, 7)),
    ({'dateTime': '2030-01-07T23:00:00-08:00'}, {'dateTime': '2030-01-08T09:00:00-08:00'}, (7, 8)),
    ({'dateTime': '2030-01-07T23:00:00-08:00'}, {'dateTime': '2030-01-08T03:00:00-08:00'}, (7, 7)),
    ({'dateTime': '2030-01-07T23:00:00-08:00'}, {'dateTime': '2030-01-08T03:00:00.500-08:00'}, (7, 8)),
    # Before 0300 it's still the evening before.
    ({'dateTime': '2030-01-07T01:00:00-08:00'}, {'dateTime': '2030-01-07T02:00:00-08:00'}, (6, 6)),
    ({'dateTime': '2030-01-07T02:59:00-08:00'}, {'dateTime': '2030-01-07T09:00:00-08:00'}, (6, 7)),
    ({'dateTime': '2030-01-07T03:00:00-08:00'}, {'dateTime': '2030-01-07T09:00:00-08:00'}, (7, 7)),
])
def test_the_days_an_event_is_on(start, end, days):
    assert pulse_calendar.days_of({'start': start, 'end': end}) == tuple(date(2030, 1, d) for d in days)


# ---- what a read does

def test_new_events_become_lines_where_they_belong(google):
    send(PC.op('add', 'ownmorning', text='0545 - my own', to=day(0, 'm'), after=None),
         PC.op('add', 'ownlater00', text='2000 - call', to=day(0, 'e'), after=None))
    google.events['home-id'] = [all_day('a1', 'bins out'), timed('t1', 'class'),
                                timed('t2', 'early', start='05:30', end='05:45'),
                                all_day('old', 'last week', n=-7)]
    google.events['shared-id'] = [all_day('a2', 'water filter'), timed('t3', 'no', attendees=[{'self': True, 'responseStatus': 'declined'}]),
                                  timed('t4', 'mine to skip', attendees=[{'responseStatus': 'declined'}], start='12:00', end='13:00'),
                                  all_day('wl', 'Office', eventType='workingLocation'),
                                  {'id': 'p1', 'visibility': 'private', 'start': {'date': TODAY.isoformat()},
                                   'end': {'date': (TODAY + timedelta(1)).isoformat()}}]
    assert google.read() == ''
    assert shown() == [('a', 'bins out'), ('a', 'water filter'), ('a', '(private)'),
                       ('m', '0530-0545 - early'), ('m', '0545 - my own'),
                       ('d', '1200-1300 - mine to skip'),
                       ('e', '1815-1930 - class'), ('e', '2000 - call')]
    line = rows()['bins out']
    assert (line['cal'], line['cal_day'], line['own'], line['series']) == ('Home', TODAY.isoformat(), 0, None)
    # From today on, two weeks, to the end of the last night.
    assert {asked[1:] for asked in google.asked} == {(f'{TODAY}T00', f'{TODAY + timedelta(14)}T03')}


def test_one_after_midnight_comes_last_on_the_day_before(google):
    google.events['home-id'] = [timed('t1', 'night train', n=1, start='00:30', end='01:10'), timed('t2', 'show', start='22:00', end='23:00'),
                                timed('t3', 'the last day read', n=14, start='02:00', end='02:30'),
                                timed('t4', 'one too far', n=14, start='03:00', end='03:30')]
    google.read()
    assert shown() == [('e', '2200-2300 - show'), ('e', '0030-0110 - night train')] and shown(1) == []
    assert shown(13) == [('e', '0200-0230 - the last day read')] and shown(14) == []
    google.events['home-id'][1] = timed('t2', 'show', start='23:30', end='23:50')
    google.read()
    assert shown() == [('e', '2330-2350 - show'), ('e', '0030-0110 - night train')]


def test_a_timed_one_goes_by_when_james_says_the_parts_end(google):
    send(PC.op('ends', set={'week_d': '1430'}))
    google.events['home-id'] = [timed('t1', 'early', start='14:00', end='14:30'), timed('t2', 'late', start='14:45', end='15:30')]
    google.read()
    assert shown() == [('d', '1400-1430 - early'), ('e', '1445-1530 - late')]


def test_the_same_answer_again_writes_nothing(google):
    google.events['home-id'] = [all_day('a1', 'bins out'), timed('t1', 'class', n=1)]
    google.events['hol#id'] = [all_day('h1', 'A Holiday')]
    google.read()
    ids = {name: line['id'] for name, line in rows().items()}
    send(PC.op('check', ids['bins out']),
         PC.op('move', ids['1815-1930 - class'], to=BACKLOG, after=None),
         PC.op('add', 'noteunder0', text='bring shoes', to=under(ids['1815-1930 - class']), after=None))
    rev = STORE.head().rev
    google.read()
    assert STORE.head().rev == rev
    assert list(rows()) == ['1815-1930 - class', 'bring shoes'] and rows()['1815-1930 - class']['place'] == 'backlog'


def test_new_words_and_a_new_time(google):
    google.events['home-id'] = [timed('t1', 'class'), timed('t2', 'dinner', start='19:00', end='20:00'),
                                all_day('a1', 'bins')]
    google.read()
    send(PC.op('add', 'noteunder0', text='bring shoes', to=under(rows()['1815-1930 - class']['id']), after=None),
         PC.op('check', rows()['bins']['id']))
    google.events['home-id'] = [timed('t1', 'class, room 2', start='21:00', end='22:00'),
                                timed('t2', 'dinner', start='19:00', end='20:00'), all_day('a1', 'bins and boxes')]
    google.read()
    assert shown() == [('e', '1900-2000 - dinner'), ('e', '2100-2200 - class, room 2')]
    assert under_it('2100-2200 - class, room 2') == ['bring shoes']
    done = [r for r in STORE.everything()['lines'] if r['state'] == 'done']
    assert [r['text'] for r in done] == ['bins and boxes']         # still checked off


def test_moved_in_google_it_goes_there_and_opens(google):
    google.events['home-id'] = [all_day('a1', 'fix the gate')]
    google.read()
    top = rows()['fix the gate']['id']
    send(PC.op('add', 'noteunder0', text='bring shoes', to=under(top), after=None), PC.op('check', top))
    assert rows() == {}
    google.events['home-id'] = [all_day('a1', 'fix the gate', n=3)]
    google.read()
    assert shown(0) == [] and shown(3) == [('a', 'fix the gate')]
    assert rows()['fix the gate']['id'] == top and under_it('fix the gate') == ['bring shoes']


def test_deleted_or_declined_it_goes_and_what_was_typed_under_it_stays(google):
    google.events['home-id'] = [all_day('a1', 'plain'), all_day('a2', 'with notes')]
    google.read()
    ids = {name: line['id'] for name, line in rows().items()}
    send(PC.op('add', 'noteunder0', text='my words', to=under(ids['with notes']), after=None))
    google.events['home-id'] = [all_day('a1', 'plain', attendees=[{'self': True, 'responseStatus': 'declined'}])]
    google.read()
    assert sorted(rows()) == ['my words', 'with notes']
    kept = rows()['with notes']
    assert (kept['cal'], kept['own']) == (None, 1) and under_it('with notes') == ['my words']
    # Both come back in Google: the events get their lines again, his own stays.
    google.events['home-id'] = [all_day('a1', 'plain'), all_day('a2', 'with notes')]
    google.read()
    assert sorted(r['text'] for r in STORE.everything()['lines'] if r['state'] == 'open') == [
        'my words', 'plain', 'with notes', 'with notes']


def test_typed_under_a_line_google_took_away_meanwhile_it_is_not_lost(google):
    google.events['home-id'] = [all_day('a1', 'errand')]
    google.read()
    top = rows()['errand']['id']
    late = PC.op('add', 'noteunder0', text='typed offline', to=under(top), after=None)
    google.events['home-id'] = []
    google.read()
    assert rows() == {}
    send(late)
    google.read()
    assert sorted(rows()) == ['errand', 'typed offline'] and under_it('errand') == ['typed offline']
    assert rows()['errand']['cal'] is None


@pytest.mark.parametrize('answer, trouble', [
    ((500, {}), ''),
    ((200, {}), 'role'),                                          # an empty answer
    ((200, {'accessRole': 'writer', 'items': []}), 'role'),
    ((200, {'accessRole': 'freeBusyReader', 'items': []}), 'role'),
    ((200, ConnectionError('no network')), ''),
])
def test_a_calendar_that_does_not_answer_right_changes_nothing(google, answer, trouble, capsys):
    google.events['home-id'] = [all_day('a1', 'secret errand')]
    google.events['shared-id'] = [all_day('a2', 'shared thing')]
    google.read()
    google.events['shared-id'] = []
    google.answers['home-id'] = answer
    assert google.read() == trouble
    assert list(rows()) == ['secret errand']                       # the one that answered was followed
    logged = capsys.readouterr().out
    assert 'secret' not in logged and 'home-id' not in logged


def test_the_page_says_so_after_an_hour_of_failures(google, monkeypatch):
    google.answers['home-id'] = (500, {})
    assert google.read() == ''
    monkeypatch.setattr(pulse_calendar, 'STALE', -1)
    assert google.read() == 'old'
    assert pulse_calendar.status(STORE)['calendars'][0] == {'name': 'Home', 'problem': 'Google answered 500'}
    del google.answers['home-id']
    assert google.read() == '' and pulse_calendar.status(STORE)['read_at']


@pytest.mark.parametrize('setting, value', [
    ('GCAL_KEY_JSON', 'not json'), ('GCAL_CALENDARS', 'not json'), ('GCAL_CALENDARS', '[{"id": "x"}]'),
    ('GCAL_CALENDARS', '[]'), ('GCAL_CALENDARS', '[{"name": "a", "id": "1"}, {"name": "a", "id": "2"}]')])
def test_settings_that_make_no_sense(google, monkeypatch, setting, value):
    monkeypatch.setattr(config, setting, value)
    assert google.read() == 'setup' and rows() == {} and pulse_calendar.status(STORE)['problem']


def test_no_settings_no_calendar(google, monkeypatch):
    monkeypatch.setattr(config, 'GCAL_KEY_JSON', None)
    assert google.read() == '' and not google.asked and pulse_calendar.status(STORE) == {'set_up': False}


def test_a_page_asking_for_news_reads_on_the_side(google):
    google.events['home-id'] = [all_day('a1', 'bins out')]
    for _ in range(2):              # the second time it isn't due
        pulse_calendar.poke(STORE, NOW)
        for thread in threading.enumerate():
            if thread.name == 'pulse-calendar':
                thread.join(10)
    assert list(rows()) == ['bins out'] and len(google.asked) == len(Calendars.NAMES)


def test_days_nobody_read_are_not_lost(google):
    google.read()
    google.events['home-id'] = [all_day('a1', 'tuesday thing', n=1), all_day('a2', 'wednesday thing', n=2)]
    google.read(days=2)                                            # nothing was read for two days
    assert sorted(shown(2, today=2)) == [('a', 'tuesday thing'), ('a', 'wednesday thing')]
    google.answers['shared-id'] = (500, {})
    google.read(days=4)                                            # one calendar fails: the day doesn't move on
    del google.answers['shared-id']
    google.events['shared-id'] = [all_day('a3', 'added meanwhile', n=3)]
    google.read(days=5)
    assert ('a', 'added meanwhile') in shown(5, today=5)


def test_a_timed_one_and_a_birthday_roll_over(google):
    google.events['home-id'] = [timed('t1', 'call them'), all_day('b1', 'Bday', eventType='birthday')]
    google.read()
    google.read(days=1)
    assert shown(1, today=1) == [('a', 'Bday'), ('e', '1815-1930 - call them')]


def test_over_several_days_it_is_one_line_however_long_it_waits(google):
    google.events['home-id'] = [all_day('v1', 'visitors', days=3)]
    google.read()
    assert shown(0) == shown(1) == shown(2) == [('a', 'visitors')]
    google.read(days=2)
    assert shown(2, today=2) == [('a', 'visitors')]
    assert [r['state'] for r in STORE.everything()['lines'] if r['text'] == 'visitors'] == ['miss', 'miss', 'open']


def test_a_timed_one_over_several_days(google):
    google.events['home-id'] = [{**timed('v1', 'trip', start='17:00'),
                                 'end': {'dateTime': '2027-03-12T10:00:00-08:00'}}]
    google.read()
    assert shown(0) == [('e', '1700 - trip')] and shown(1) == [('a', 'trip')] == shown(2)


def test_a_repeating_one_takes_over_from_the_one_that_was_missed(google):
    google.events['home-id'] = [all_day(f'r_{n}', 'change filter', n=n, recurringEventId='r') for n in (0, 7)]
    google.read()
    first, second = sorted((r for r in STORE.everything()['lines']), key=lambda r: r['day'])
    assert first['series'] == second['series'] and first['id'] != second['id']
    google.read(days=7)
    assert shown(7, today=7) == [('a', 'change filter')]
    assert {r['state'] for r in STORE.everything()['lines']} == {'open', 'miss'}


def test_one_event_on_two_calendars_shows_once(google):
    # Two copies needn't share the event's own id, only its iCalUID.
    google.events['home-id'] = [timed('x', 'dinner out', iCalUID='u1')]
    google.events['shared-id'] = [timed('y', 'dinner out', iCalUID='u1')]
    google.read()
    assert shown() == [('e', '1815-1930 - dinner out')] and rows()['1815-1930 - dinner out']['cal'] == 'Home'
    # While one of the two can't be read, it's still that line, and still checked off.
    send(PC.op('check', rows()['1815-1930 - dinner out']['id']))
    google.answers['home-id'] = (500, {})
    google.read()
    del google.answers['home-id']
    google.read()
    assert rows() == {} and len(STORE.everything()['lines']) == 1


def test_a_repeating_one_on_two_calendars_is_one_line_a_time(google):
    first, second = (timed('', '', n=n)['start'] for n in (0, 1))
    utc = {'dateTime': datetime.fromisoformat(first['dateTime']).astimezone(timezone.utc).isoformat()}
    # The first one was moved to the second's day and time: they are still two.
    google.events['home-id'] = [timed(f'a_{n}', 'swim', n=1, iCalUID='u2', recurringEventId='a', originalStartTime=due)
                                for n, due in enumerate((first, second))]
    google.events['shared-id'] = [timed('b_0', 'swim', n=1, iCalUID='u2', recurringEventId='b', originalStartTime=utc)]
    google.read()
    lines = STORE.everything()['lines']
    assert [r['cal'] for r in lines] == ['Home', 'Home'] and len({r['series'] for r in lines}) == 1


def test_a_holiday_is_a_label_and_not_a_line(google):
    google.events['hol#id'] = [all_day('h1', 'A Holiday', n=1), all_day('h2', 'Another', n=1)]
    google.read()
    assert rows() == {} and STORE.everything()['holidays'] == {(TODAY + timedelta(1)).isoformat(): 'A Holiday / Another'}
    state = STORE.state(0, '', NOW)
    assert state['holidays'] == STORE.everything()['holidays']
    google.answers['hol#id'] = (500, {})
    google.read()
    assert STORE.everything()['holidays']                          # kept while Google won't say


def test_hidden_it_stays_away_until_shown_again(google):
    google.events['home-id'] = [all_day(f'r_{n}', 'standup', n=n, recurringEventId='r') for n in (0, 1, 2)]
    google.events['home-id'].append(all_day('a1', 'other'))
    google.read()
    today = next(r['id'] for r in STORE.everything()['lines']
                 if r['text'] == 'standup' and r['cal_day'] == TODAY.isoformat())
    send(PC.op('add', 'noteunder0', text='agenda', to=under(today), after=None))
    hide = PC.op('cal_hide', today)
    assert send(hide)['results'] == [{'id': hide['id'], 'ok': True}]
    assert list(rows()) == ['other']
    hidden = STORE.state(0, '', NOW)['hidden']
    assert list(hidden.values()) == ['standup']
    google.events['home-id'].append(all_day('r_3', 'standup', n=3, recurringEventId='r'))
    google.read()
    assert list(rows()) == ['other']
    send(PC.op('cal_show', key=list(hidden)[0], every=True))
    assert sorted(shown(0)) == [('a', 'other'), ('a', 'standup')]
    lines = {r['id']: r for r in STORE.everything()['lines']}
    assert lines['noteunder0']['parent'] == today and lines['noteunder0']['state'] == 'open'
    assert STORE.everything()['hidden'] == {}
    google.read()
    assert shown(3) == [('a', 'standup')]


def test_shown_again_later_the_days_gone_by_stay_away(google):
    google.events['home-id'] = [all_day('r_0', 'standup', recurringEventId='r'),
                                all_day('r_2', 'standup', n=2, recurringEventId='r')]
    google.read()
    send(PC.op('cal_hide', rows()['standup']['id']))
    [key] = STORE.everything()['hidden']
    send(PC.op('cal_show', key=key), days=1)
    assert [r['cal_day'] for r in STORE.everything()['lines'] if r['state'] == 'open'] == [
        (TODAY + timedelta(2)).isoformat()]


def test_its_words_are_google_s(google):
    google.events['home-id'] = [all_day('a1', 'google words')]
    google.read()
    id = rows()['google words']['id']
    typed = PC.op('text', id, text='mine', over=STORE.head().rev)
    answer = send(typed)
    assert answer['results'] == [{'id': typed['id'], 'ok': False, 'why': 'its words come from Google Calendar'}]
    assert list(rows()) == ['google words']


def test_a_restore_keeps_what_was_hidden_and_reads_the_rest_back(google):
    google.events['home-id'] = [all_day('a1', 'kept'), all_day('a2', 'hidden one')]
    google.read()
    send(PC.op('cal_hide', rows()['hidden one']['id']))
    file = STORE.everything()
    google.events['home-id'].append(all_day('a3', 'added since the file', n=1))
    google.read()
    STORE.restore(json.loads(json.dumps(file)), NOW)
    assert list(rows()) == ['kept']
    google.read()
    assert sorted(rows()) == ['added since the file', 'kept']
    assert list(STORE.everything()['hidden'].values())[0]['title'] == 'hidden one'


# ---- an event's note (functions/pulse_event_note.py): lines under it

@pytest.mark.parametrize('note, lines', [
    (None, []), ('', []), ('  <br>&nbsp;<p></p> ', []),
    ('milk\neggs\r\n\n  and   bread ', [(0, 'milk'), (0, 'eggs'), (0, 'and bread')]),
    ('call <b>the</b> school<br><i>room&nbsp;12</i> &amp; gate', [(0, 'call the school'), (0, 'room 12 & gate')]),
    ('Bring:<ul><li>shoes<ul><li>black ones</li></ul></li><li>water</li></ul>after',
     [(0, 'Bring:'), (1, 'shoes'), (2, 'black ones'), (1, 'water'), (0, 'after')]),
    ('<p>one</p><div>two</div>three', [(0, 'one'), (0, 'two'), (0, 'three')]),
    ('<table><tr><td>Mon</td><td><p>9 am</p></td></tr><tr><td>Tue</td><td></td></tr></table>', [(0, 'Mon - 9 am'), (0, 'Tue')]),
    ('Sam <sam@example.com> or <https://example.com/a?b=1&c=2>', [(0, 'Sam sam@example.com or https://example.com/a?b=1&c=2')]),
    ('5 < 6 and <notatag', [(0, '5 < 6 and <notatag')]),                    # newer versions of html.parser drop a tag without end
    ('<b>one</b> <two <sam@example.com> </b', [(0, 'one <two sam@example.com </b')]),
    ('<script>alert(1)</script><style>a{}</style>&lt;img src=x&gt;', [(0, '<img src=x>')]),
    ('one<br><![foo[ two', [(0, 'one'), (0, '<![foo[ two')]),                   # html.parser stops with an error at this one
    ('</ul></ul><li>one', [(0, 'one')]),
])
def test_the_words_of_a_note(note, lines):
    assert pulse_event_note.lines_of(note) == lines


@pytest.mark.parametrize('link, shows', [
    ('<a href="https://bad.example/x">Your bank</a>', 'Your bank https://bad.example/x'),          # where it really goes
    ('<a href="https://example.com/a">https://example.com/a</a>', 'https://example.com/a'),
    ('see <a href="https://example.com/">example.com</a> now', 'see https://example.com/ now'),
    ('<a href="javascript:alert(1)">press</a>', 'press'),
    ('<a>no address</a>', 'no address'),
    ('<a href="https://bad.example/x">Your bank', 'Your bank https://bad.example/x'),               # without its end
    ('<a href="https://bad.example/x">Your bank<a href="https://example.com/a">or this</a>',
     'Your bank https://bad.example/x or this https://example.com/a'),
])
def test_a_link_in_a_note_shows_where_it_goes(link, shows):
    assert pulse_event_note.lines_of(link) == [(0, shows)]


def test_a_note_without_end_is_cut():
    lines = pulse_event_note.lines_of('\n'.join(f'line {n}' for n in range(80)))
    assert len(lines) == 51 and lines[49:] == [(0, 'line 49'), (0, 'and 30 more in Google Calendar')]


NOTE = 'Bring:<ul><li>shoes</li><li>water</li></ul>Ask about March'


def tree(words):
    """What's under the line with these words: ['words', ['under it', ...], ...]."""
    lines = [r for r in STORE.everything()['lines'] if r['state'] == 'open']

    def below(id):
        return [x for r in sorted((r for r in lines if r['parent'] == id), key=lambda r: r['pos'])
                for x in (r['text'], below(r['id'])) if x]
    return below(next(r['id'] for r in lines if r['text'] == words))


def note_of(google, *notes, id='a1', title='class', **more):
    """Google has one event, with this note. Each is read, one after the other."""
    for note in notes:
        google.events['home-id'] = [all_day(id, title, description=note, **more)]
        assert google.read() == ''


def test_a_note_s_lines_go_under_their_event(google, capsys):
    note_of(google, NOTE)
    assert tree('class') == ['Bring:', ['shoes', 'water'], 'Ask about March']
    line = rows()['shoes']
    assert (line['cal'], line['cal_day'], line['own'], line['slot']) == ('Home', TODAY.isoformat(), 0, 'note')
    typed = PC.op('text', line['id'], text='mine', over=STORE.head().rev)
    assert not send(typed)['results'][0]['ok']              # Google's words, like the event's
    rev = STORE.head().rev
    google.read()
    assert STORE.head().rev == rev                          # the same answer again writes nothing
    said = capsys.readouterr().out
    assert not any(word in said for word in ('shoes', 'March', 'class')), said


def test_one_changed_line_leaves_the_others_alone(google):
    note_of(google, 'one\ntwo\nthree\nthree')
    send(PC.op('check', rows()['one']['id']), PC.op('add', 'mine000000', text='mine', to=under(rows()['two']['id']), after=None),
         PC.op('add', 'mine000001', text='last', to=under(rows()['class']['id']), after=max(
             (r for r in STORE.everything()['lines'] if r['text'] == 'three'), key=lambda r: r['pos'])['id']))
    note_of(google, 'one\nnew\ntwo, changed\nthree\nthree')
    # The checked one stays checked, what he typed stays under the old words, and
    # the new ones are where Google has them, his own line after all of them.
    assert tree('class') == ['new', 'two, changed', 'two', ['mine'], 'three', 'three', 'last']
    assert [r['text'] for r in STORE.everything()['lines'] if r['state'] == 'done'] == ['one']


def test_the_note_in_another_order(google):
    note_of(google, 'one\ntwo\nthree')
    ids = {name: line['id'] for name, line in rows().items()}
    send(PC.op('add', 'mine000000', text='mine', to=under(ids['class']), after=ids['three']))
    note_of(google, 'three\none\nfour\ntwo')
    assert tree('class') == ['three', 'one', 'four', 'two', 'mine']
    assert all(rows()[name]['id'] == id for name, id in ids.items())
    note_of(google, 'three<ul><li>one</li></ul>two')            # and one level further in
    assert tree('class') == ['three', ['one'], 'two', 'mine'] and rows()['one']['id'] == ids['one']
    note_of(google, '')
    assert tree('class') == ['mine']


def test_a_note_s_line_he_moved_stays_where_he_put_it(google):
    note_of(google, NOTE)
    ids = {name: line['id'] for name, line in rows().items()}
    send(PC.op('move', ids['water'], to=day(2, 'm'), after=None),
         PC.op('move', ids['Ask about March'], to=under(ids['class']), after=None))
    note_of(google, NOTE + '<br>one more')
    assert shown(2) == [('m', 'water')] and tree('class')[0] == 'Ask about March'
    assert 'one more' in tree('class')
    note_of(google, 'one more')                                 # not in the note anymore: gone there too
    assert shown(2) == [] and tree('class') == ['one more']


def test_a_note_s_lines_never_go_in_a_circle(google):
    """He put a line under another one, and then Google has the two the other
    way around. His own way stays, and reading it again changes nothing."""
    note_of(google, 'one\ntwo\nthree')
    ids = {name: line['id'] for name, line in rows().items()}
    send(PC.op('move', ids['one'], to=under(ids['two']), after=None))
    turned = 'one<ul><li>two</li></ul>three'
    note_of(google, turned)
    assert tree('class') == ['two', ['one'], 'three']
    rev = STORE.head().rev
    note_of(google, turned)
    assert STORE.head().rev == rev


def test_nor_when_the_line_above_them_goes(google):
    note_of(google, 'top\none\ntwo')
    ids = {name: line['id'] for name, line in rows().items()}
    send(PC.op('move', ids['two'], to=under(ids['top']), after=None), PC.op('move', ids['one'], to=under(ids['two']), after=None))
    note_of(google, 'one<ul><li>two</li></ul>')
    assert tree('class') == ['two', ['one']]


def test_nor_when_the_event_itself_is_under_its_note(google):
    note_of(google, 'top\none')
    ids = {name: line['id'] for name, line in rows().items()}
    send(PC.op('move', ids['top'], to=day(2, 'm'), after=None), PC.op('move', ids['one'], to=under(ids['top']), after=None),
         PC.op('move', ids['class'], to=under(ids['one']), after=None))
    note_of(google, 'one')
    assert tree('top') == ['one', ['class']]                    # the two above it stay, as his own
    note_of(google, 'one')
    rev = STORE.head().rev
    note_of(google, 'one')
    assert STORE.head().rev == rev and tree('top') == ['one', ['class', ['one']]]


def test_an_event_that_goes_takes_its_note_and_not_what_he_typed(google):
    note_of(google, NOTE)
    send(PC.op('add', 'mine000000', text='size 9', to=under(rows()['shoes']['id']), after=None))
    google.events['home-id'] = []
    google.read()
    assert tree('class') == ['Bring:', ['shoes', ['size 9']]]
    assert all((r['cal'], r['slot'], r['own']) == (None, None, 1) for r in rows().values())
    note_of(google, NOTE)                                       # and is back, next to his own
    assert len([r for r in STORE.everything()['lines'] if r['text'] == 'shoes' and r['state'] == 'open']) == 2
    google.events['home-id'] = []
    google.read()
    assert sorted(rows()) == ['Bring:', 'class', 'shoes', 'size 9']


def test_an_event_with_a_note_that_moves(google):
    note_of(google, NOTE)
    ids = {name: line['id'] for name, line in rows().items()}
    send(PC.op('check', ids['shoes']))
    note_of(google, NOTE, n=3)
    assert shown() == [] and shown(3) == [('a', 'class')] and tree('class') == ['Bring:', ['water'], 'Ask about March']
    assert rows()['water']['cal_day'] == (TODAY + timedelta(3)).isoformat()
    send(PC.op('check', ids['class']))
    note_of(google, NOTE, 'something else', n=3)                # nothing opens under a checked one
    assert rows() == {}
    note_of(google, NOTE, n=4)                                  # on another day it opens, with its note
    assert shown(4) == [('a', 'class')] and tree('class') == ['Bring:', ['water'], 'Ask about March']


def test_a_note_s_line_hidden_is_hidden_every_time(google):
    google.events['home-id'] = [all_day(f'r_{n}', 'class', n=n, recurringEventId='r', description=NOTE) for n in (0, 1)]
    google.read()
    first = next(r for r in STORE.everything()['lines'] if r['text'] == 'Bring:' and r['cal_day'] == TODAY.isoformat())
    send(PC.op('cal_hide', first['id']))
    assert sorted(r['text'] for r in STORE.everything()['lines'] if r['state'] == 'open') == ['Ask about March', 'Ask about March', 'class', 'class']
    google.events['home-id'].append(all_day('r_2', 'class', n=2, recurringEventId='r', description=NOTE))
    google.read()
    assert 'shoes' not in rows() and len(shown(2)) == 1
    [(key, title)] = STORE.state(0, '', NOW)['hidden'].items()
    assert title == 'Bring:'
    send(PC.op('cal_show', key=key, every=True))
    google.read()
    lines = [r for r in STORE.everything()['lines'] if r['state'] == 'open']
    assert [len([r for r in lines if r['text'] == words]) for words in ('class', 'Bring:', 'shoes', 'Ask about March')] == [3, 3, 3, 3]


def test_a_note_every_day_of_the_event_and_every_time(google):
    note_of(google, NOTE, days=2)
    assert len([r for r in STORE.everything()['lines'] if r['text'] == 'shoes' and r['state'] == 'open']) == 2
    send(PC.op('add', 'mine000000', text='size 9', to=under(next(
        r['id'] for r in STORE.everything()['lines'] if r['text'] == 'shoes' and r['cal_day'] == TODAY.isoformat())), after=None))
    google.read(days=1)                                         # the missed day's line hands it over
    assert shown(1, today=1) == [('a', 'class')] and tree('class') == ['Bring:', ['shoes', ['size 9'], 'water'], 'Ask about March']


def test_checking_the_event_checks_its_note_also_what_the_page_had_not_seen(google):
    note_of(google, 'one')
    ids = {name: line['id'] for name, line in rows().items()}
    late = PC.op('check', ids['class'], seen=[ids['one']])
    note_of(google, 'one\ntwo')
    send(late)
    assert rows() == {}


def test_a_restore_brings_a_note_back(google):
    note_of(google, NOTE)
    file = json.loads(json.dumps(STORE.everything()))
    note_of(google, 'other')
    STORE.restore(file, NOW)
    google.read()
    assert tree('class') == ['other']
    note_of(google, NOTE)
    assert tree('class') == ['Bring:', ['shoes', 'water'], 'Ask about March'] and rows()['shoes']['slot'] == 'note'
