"""Espresso: the shot log and what to set for the next shot.

/espresso          the next shot's settings, and the form that logs it: shots are
                   logged on a phone, while they're pulled
/espresso/history  how taste is going, and what it goes with
/espresso/setup    bags (and the freezer), upkeep, puck prep and pressure profiles, and
                   now and then a profile to try
/espresso/pour     not a page: where the PC that reads the scale sends each pour.
                   The Log page fills in the grams from it (/espresso/from_scale)
                   and History draws it (/espresso/shot_pour)

Every page is behind the admin password (James, 2026-10-11): it's a personal
tool. Everything logged is in MySQL (mysql_tables/espresso_log.sql);
functions/espresso.py works out the suggestions, fresh on each page load (tens
of milliseconds, on numpy alone), so a shot just logged already counts. Each
taster's are their own: everything is for James unless ?who= says otherwise.

How shots are timed changed on 2026-12-10. Before, the total came off the
machine's screen (pump on to pump off) and the flow off the scale (first drip
to last). Since, both are taps on the page: start, first drip, machine off. So
the totals compare, and flows since run a few seconds shorter, which
functions/espresso.py allows for (SCALE_RAN_ON).
"""

import json
import math
import re
import secrets
from bisect import bisect_left
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

import config
from extensions import _same, auth, db_cursor, limiter, named_lock, transaction
from functions import espresso as esp
from functions import espresso_pours
from helpers import (PACIFIC, ValidationError, fit_text, json_object, pacific_today, parse_choice, parse_float,
                     parse_int, parse_iso_day)
from monitoring import alerts

bp = Blueprint('espresso', __name__)

BAG_SHOTS = 12                        # of the bag in use, listed beside the form
JAMES = 'James'                       # whose shot it is, unless the form says
SHOWN_MAX = 500                       # espresso_shots.shown's width
NOT_TASTED = 'none'                   # the taste answer for a shot nobody tasted
WAITS = 8 * 24 * 3600                 # seconds a shot can wait for its score: the page keeps one for a week

FORM_NAMES = {'grind': 'Grind', 'dose_g': 'Dose', 'out_g': 'Grams out', 'temp_f': 'Water temp',
              'total_s': 'Total seconds', 'flow_s': 'Flow seconds'}

# A prep tool or habit: on the shot form and ticked to start, on it and not
# ticked, on it and ticked when it's its turn (one or two at a time, see
# esp.prep_turn), or not on it.
PREP_STATES = ('usual', 'sometimes', 'compare', 'off')
# Shots each way before History says which prep is steadier, and before it
# says they're the same. A tool that cuts the scatter in shot times from 14%
# to 10% is noticed 4 times in 10 at the first and 3 in 4 at the second.
COMPARE_FROM, COMPARE_ENOUGH = 15, 45

UPKEEP_LISTED = 20                    # entries under What was done lately

# What a bag's label says, if it does, as it says it (and each box's width).
BAG_SAYS = {'origin': 80, 'process': 60, 'variety': 80, 'altitude': 40, 'roast_label': 40}
# Offered as you type the process, with whatever earlier bags said.
PROCESSES = ('Washed', 'Natural', 'Honey', 'Anaerobic')


##### reading #####

BAGS_SQL = """
SELECT id, roaster, name, roast, decaf, roast_date, frozen, thawed, opened, finished, size_g, notes, general_notes
      ,green_g, first_crack_s, roast_s, roast_notes, roast_label, origin, process, variety, altitude
FROM espresso_bags
ORDER BY opened DESC, id DESC
"""

KINDS_SQL = """
SELECT id, name, every_days, every_shots, rezero, active
FROM espresso_upkeep_kinds
ORDER BY id
"""

UPKEEP_SQL = """
SELECT u.id, u.kind_id, u.done_at, u.moved, u.notes, k.name, k.rezero
FROM espresso_upkeep u
INNER JOIN espresso_upkeep_kinds k ON k.id = u.kind_id
ORDER BY u.done_at, u.id
"""

REZEROS_SQL = """
SELECT u.id, u.done_at AS zeroed_at, u.moved, u.notes
FROM espresso_upkeep u
INNER JOIN espresso_upkeep_kinds k ON k.id = u.kind_id
WHERE k.rezero = 1
ORDER BY u.done_at, u.id
"""

# A shot's era and time, for working out the next one's (esp.grind_era).
ERAS_SQL = """
SELECT grind_era, pulled_at
FROM espresso_shots
ORDER BY pulled_at, id
"""

PROFILES_SQL = """
SELECT id, version, letter, label, t1, p1, t2, p2, t3, p3, t4, p4, t5, p5, active
FROM espresso_profiles
ORDER BY letter, id
"""

PREP_SQL = """
SELECT id, name, state, linked
FROM espresso_prep
ORDER BY place IS NULL, place, id
"""

SHOTS_SQL = """
SELECT s.id, s.pulled_at, s.bag_id, s.profile_id, s.grind, s.grind_era, s.dose_g, s.out_g, s.temp_f
      ,s.total_s, s.flow_s, s.taster, s.taste, s.sour, s.bitter, s.bad, s.prep, s.pick, s.shown, s.notes
      ,g.roaster, g.name, v.version
FROM espresso_shots s
INNER JOIN espresso_bags g ON g.id = s.bag_id
INNER JOIN espresso_profiles v ON v.id = s.profile_id
ORDER BY s.pulled_at, s.id
"""


def _rows(cursor, sql, params=()):
    """The rows as dicts, with DECIMALs as floats."""
    cursor.execute(sql, params)
    names = [column[0] for column in cursor.description]
    return [dict(zip(names, (float(v) if isinstance(v, Decimal) else v for v in row)))
            for row in cursor.fetchall()]


def _bean(row):
    """Which beans these are: the same on every bag of them."""
    return f"{row['roaster']} {row['name']}".lower()


def _part_gone(part, whole):
    """How much of the whole is past this part, in %."""
    return 100 * (1 - part / whole) if part and whole else None


def _steps(steps):
    """'12.5 s at 1 bar, then 9 bar until you stop'. The machine holds the last
    pressure until James turns it off at the target weight, so how long
    the last steps say is no guide to how long they ran."""
    steps = list(steps)
    held = steps[-1][1] if steps else 0
    while held and steps and steps[-1][1] == held:
        steps.pop()
    said = [f'{t:g} s at {p:g} bar' for t, p in steps if p]
    if held:
        said.append(f"{'then ' if said else ''}{held:g} bar until you stop")
    return ', '.join(said)


def read_shots(cursor):
    shots = _rows(cursor, SHOTS_SQL)
    for shot in shots:
        shot['bean'] = _bean(shot)
        shot['title'] = f"{shot['roaster']} {shot['name']}"
        shot['drip'] = esp.first_drip(shot)
    return shots


def _tasters(shots):
    """Everyone who has tasted a shot, James first."""
    return [JAMES] + sorted({s['taster'] for s in shots} - {JAMES})


def _who(tasters):
    """The taster a page is for."""
    who = request.args.get('who')
    return who if who in tasters else JAMES


def _read_setup(cursor):
    """(bags newest first, profiles by letter)."""
    bags = _rows(cursor, BAGS_SQL)
    today = pacific_today()
    for bag in bags:
        bag['bean'] = _bean(bag)
        bag['title'] = f"{bag['roaster']} {bag['name']}"
        bag['lost'] = _part_gone(bag['size_g'], bag['green_g'])
        bag['developed'] = _part_gone(bag['first_crack_s'], bag['roast_s'])
        # As of today, or the day it was finished.
        day = bag['finished'] or today
        bag['off_roast'] = esp.days_off_roast(bag, day)
        bag['freezer_days'] = esp.freezer_days(bag, day)
    profiles = _rows(cursor, PROFILES_SQL)
    for profile in profiles:
        profile['steps'] = _steps(esp.steps_of(profile))
        profile['drops_off'] = esp.drops_off(profile)
    return bags, profiles


def _read(cursor):
    """(bags newest first, profiles by letter, shots oldest first)."""
    return (*_read_setup(cursor), read_shots(cursor))


def _zeroed(cursor):
    """When the grinder was re-zeroed, oldest first."""
    return [row['zeroed_at'] for row in _rows(cursor, REZEROS_SQL)]


def _upkeep(kinds, done, shots):
    """The kinds of upkeep on the list, each with its `state`
    (esp.upkeep_state): when it was last done, and whether it's due. `shots`
    is everyone's every shot."""
    now, by_kind = _now(), {k['id']: [u['done_at'] for u in done if u['kind_id'] == k['id']] for k in kinds}
    return [{**k, 'state': esp.upkeep_state(k, by_kind[k['id']], shots, now)} for k in kinds if k['active']]


def _due(kinds, done, shots):
    """The names of what's due. The tab to Setup has a dot while anything is."""
    return [k['name'] for k in _upkeep(kinds, done, shots) if k['state'] and k['state']['due']]


def _curves(profiles):
    """{profile id: its steps}, for the page to draw them and the shots pulled
    on them."""
    return {p['id']: esp.steps_of(p) for p in profiles}


def _prep_used(shot):
    """The prep ids a shot used, or None if it wasn't asked."""
    if shot['prep'] is None:
        return None
    return {int(i) for i in shot['prep'].split(',') if i}


def _compared(prep):
    """The ids on Compare, in the same order however the form lists them:
    whose turn it is goes by it."""
    return sorted(p['id'] for p in prep if p['state'] == 'compare')


def _links(prep):
    """The prep on the shot form that's linked: a shot uses one of them, and
    never two (James, 2026-12-27: a naked or a 2-spout portafilter). {link:
    their ids}. One whose others are all off is like any other."""
    links = {}
    for p in prep:
        if p['linked'] and p['state'] != 'off':
            links.setdefault(p['linked'], []).append(p['id'])
    return {link: ids for link, ids in links.items() if len(ids) > 1}


def _starts_on(ids, usual, compared, turn, shots):
    """Which of these linked ids a new shot starts on, so there's always one:
    the one whose turn it is, or the usual one, or the last one used."""
    if turn in ids:
        return turn
    free = [i for i in ids if i not in compared] or ids
    return next((i for i in free if i in usual),
                next((i for s in reversed(shots) for i in free if i in (_prep_used(s) or ())), free[0]))


@contextmanager
def _writing():
    """A cursor whose writes all happen, or none do."""
    with db_cursor() as (conn, cursor), transaction(conn, cursor):
        yield cursor


def _now():
    """Pacific time, as the tables keep it."""
    return datetime.now(PACIFIC).replace(tzinfo=None, microsecond=0)


@bp.app_template_filter('espresso_num')
def _num(value):
    """18.0 as 18, 18.2 as 18.2."""
    return '' if value is None else f'{value:g}'


@bp.app_template_filter('espresso_day')
def _short_day(day):
    """Dec 26, with the year when it isn't this one; '' for no day."""
    if day is None:
        return ''
    return f'{day:%b} {day.day}' + (f', {day.year}' if day.year != pacific_today().year else '')


@bp.app_template_filter('espresso_sour_bitter')
def _sour_bitter(shot):
    """'A bit sour', 'Very sour and a bit bitter', or '' if not said."""
    return esp.sour_bitter(shot)


@bp.app_template_filter('espresso_time')
def _min_sec(seconds):
    """510 as 8:30."""
    return '' if seconds is None else f'{seconds // 60}:{seconds % 60:02d}'


##### reading forms #####

def _number(field, needed=True):
    """A number from the log form, inside esp.FORM_LIMITS. Out of range is
    refused, not clamped: it's a typo, and only James knows what was meant."""
    name = FORM_NAMES[field]
    value = parse_float(request.form.get(field), name, default=None)
    if value is None:
        if needed:
            raise ValidationError(f'{name} is needed')
        return None
    low, high = esp.FORM_LIMITS[field]
    if not low <= value <= high:
        raise ValidationError(f'{name} must be {low} to {high}')
    return value


def _day(field, name, needed=False):
    value = (request.form.get(field) or '').strip()
    if not value and not needed:
        return None
    day = parse_iso_day(value)
    if day is None:
        raise ValidationError(f'{name} must be a date')
    return day


def _seconds(field, name):
    """8:30 as 510."""
    value = (request.form.get(field) or '').strip()
    if not value:
        return None
    time = re.fullmatch(r'([0-9]{1,2}):([0-5][0-9])', value)
    if not time:
        raise ValidationError(f'{name} must be minutes and seconds, like 8:30')
    return int(time[1]) * 60 + int(time[2])


def _text(field, max_len, name=None):
    """Trimmed text; `name` makes it needed."""
    value = fit_text((request.form.get(field) or '').strip(), max_len)
    if name and not value:
        raise ValidationError(f'{name} is needed')
    return value


def _id(field='id'):
    return parse_int(request.form.get(field), field, default=0)


def _known(rows, row_id, name):
    """The row with this id, or a 400."""
    for row in rows:
        if row['id'] == row_id:
            return row
    raise ValidationError(f'{name} is not one of yours')


##### /espresso #####

def _open_bags(bags, shots):
    """The bags being used, the last one pulled from first. One still in the
    freezer isn't open yet."""
    last = {shot['bag_id']: i for i, shot in enumerate(shots)}
    return sorted((b for b in bags if b['opened'] and b['finished'] is None), key=lambda b: -last.get(b['id'], -1))


# Which way a setting moved, in words: down, up.
WAYS = {'grind': ('finer', 'coarser'), 'dose_g': ('less', 'more'), 'temp_f': ('cooler', 'hotter'),
        'out_g': ('shorter', 'longer')}


def _card(pick, last, run_on, era):
    """A pick as the page shows it: its settings, what each was on the bag's
    last shot where that's different (not a grind number from before a
    re-zero, which isn't in this `era`), and how much it's going on. The taste
    to expect goes with the settings but isn't said until the shot is scored
    (_after): known before, he'd score that and not the cup. The time is said
    beside the timer (James, 2026-12-28)."""
    was = {}
    if last:
        was = {k: f'{WAYS[k][pick[k] > last[k]]}, was {last[k]:g}' for k, by in esp.CHANGE_WITHIN.items()
               if abs(last[k] - pick[k]) > by and (k != 'grind' or last['grind_era'] == era)}
        if last['profile_id'] != pick['profile_id']:
            was['profile_id'] = f"was {last['version']}"
    why = ''
    if pick['expect'] is not None:
        near = round(pick['near'])
        why = ('None of your shots were close to this yet.' if near == 0
               else f"About {near} of your shots {'was' if near == 1 else 'were'} close to this.")
    return {'was': was, 'why': why, 'set': {
        **{k: pick[k] for k in esp.SETTINGS},
        'stop_g': round(2 * (pick['out_g'] - run_on)) / 2,       # to the half gram, sooner by what still drips
        'expect': None if pick['expect'] is None else round(float(pick['expect']), 2), 'seconds': round(float(pick['seconds']))}}


def _after(shot):
    """What a shot just saved was expected to be, if it followed a
    suggestion, by its settings as they are now: they can be changed after."""
    said, shown = [], json.loads(shot['shown']) if shot['shown'] else None
    name = _picked(shot, shown)
    if name:
        pick = shown[name]
        if pick.get('expect') and shot['taste'] is not None:
            said.append(f"Expected about {pick['expect']:.1f}.")
        if pick.get('seconds') and shot['total_s']:
            said.append(f"Took {shot['total_s']} s, {pick['seconds']:.0f} expected.")
    return ' '.join(said)


@bp.route('/espresso')
@auth.login_required
def espresso_log():
    with db_cursor() as (_conn, cursor):
        bags, profiles, shots = _read(cursor)
        rezeros = _rows(cursor, REZEROS_SQL)
        prep = _rows(cursor, PREP_SQL)
        kinds, done = _rows(cursor, KINDS_SQL), _rows(cursor, UPKEEP_SQL)
    zeroed = [z['zeroed_at'] for z in rezeros]
    edit = next((s for s in shots if str(s['id']) == request.args.get('edit')), None)
    tasters = _tasters(shots)
    who = edit['taster'] if edit else _who(tasters)

    # The prep on the form: the usual ones ticked, and of any being compared
    # the one whose turn it is. A shot being changed shows what it used, and
    # one from before prep was asked doesn't ask now.
    names, compared = {p['id']: p['name'] for p in prep}, _compared(prep)
    turn = esp.prep_turn(compared, len(shots)) if compared else None
    comparing = names[turn] if turn else f'without {names[compared[0]]}' if compared else None
    if edit:
        used = _prep_used(edit)
    else:
        usual = {p['id'] for p in prep if p['state'] == 'usual'}
        used = usual | {turn}
        for ids in _links(prep).values():
            used = used - set(ids) | {_starts_on(ids, usual, compared, turn, shots)}
    prep = [] if used is None else [{**p, 'ticked': p['id'] in used, 'state': 'on'} for p in prep
                                    if p['state'] != 'off' or p['id'] in used]
    links = _links(prep)
    linked = [[p for p in prep if p['id'] in ids] for ids in links.values()]

    # The bag: the one asked for, or the open one last pulled from. A finished
    # one only for a shot pulled before it was and not scored yet (the page
    # asks for it with `held`), or every shot after goes on it too.
    choices = _open_bags(bags, shots)
    wanted, late = str(edit['bag_id']) if edit else request.args.get('bag'), edit or request.args.get('held')
    bag = next((b for b in bags if str(b['id']) == wanted and (edit or b['opened']) and (late or not b['finished'])),
               choices[0] if choices else None)
    if edit:
        choices += [b for b in bags if b['opened'] and b['finished']]
    if bag and bag not in choices:
        choices = [bag] + choices

    picks, why, times, cards = None, None, None, {}
    if bag and not edit:
        last = next((s for s in reversed(shots) if s['bag_id'] == bag['id']), None)
        era = esp.grind_era(shots, zeroed)
        picks = esp.suggest(shots, bag, [p['id'] for p in profiles if p['active']], esp.curves_of(profiles), _now(),
                            who, era=era, moved=esp.moved_at(shots, rezeros))
        if picks:
            why, times = picks.pop('why'), picks.pop('times')
            run_on = esp.run_on(shots)
            cards = {name: _card(pick, last, run_on, era) for name, pick in picks.items()}

    here = [s for s in reversed(shots) if bag and s['bag_id'] == bag['id']]
    return render_template(
        'espresso.html', bag=bag, bags=choices, edit=edit, cards=cards, why=why, times=times, who=who, tasters=tasters,
        same=bool(cards) and cards['next']['set'] == cards['safe']['set'],
        profiles=[p for p in profiles if p['active'] or (edit and p['id'] == edit['profile_id'])],
        values=edit or (cards['next']['set'] if cards else {}), curves=_curves(profiles),
        form_id=secrets.token_hex(8), limits=esp.FORM_LIMITS, drips_on=esp.DRIPS_ON, missed=esp.DRIP_MISSED,
        ran_on=esp.SCALE_RAN_ON, tapped_since=esp.TAPPED_SINCE.date(),
        amounts=esp.AMOUNTS, recent=here[:BAG_SHOTS], total=len(here), saved=request.args.get('saved'),
        after=next(((s, _after(s)) for s in shots if str(s['id']) == request.args.get('shot')), None),
        prep=[p for p in prep if p['linked'] not in links], linked=linked, comparing=comparing, not_tasted=NOT_TASTED, due=_due(kinds, done, shots))


# What a suggestion keeps besides its settings: where it said to stop, and
# what it expected. A page from before they were asked for has none.
SHOWN_TOO = ('stop_g', 'expect', 'seconds')


def _shown():
    """The suggestions the form was shown with ({'who', 'next', 'safe'}, the
    settings of each and what it expected), as the page sent them; None if it
    sent none, or none that read right. Not worth losing the shot over either way."""
    try:
        sent = json.loads(request.form.get('suggestions') or '{}')
        shown = {name: {k: float(sent[name][k]) for k in (*esp.SETTINGS, *SHOWN_TOO)
                        if k in esp.SETTINGS or sent[name].get(k) is not None} for name in ('next', 'safe')}
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    if not all(math.isfinite(v) for pick in shown.values() for v in pick.values()):
        return None
    for pick in shown.values():
        pick['profile_id'] = int(pick['profile_id'])
    who = sent.get('who')
    return {'who': who[:20] if isinstance(who, str) else None, **shown}


def _picked(shot, shown):
    """Which suggestion this shot followed: 'next', 'safe', '' for the taster's
    own settings, or None if they were for someone else."""
    if shown is None:
        return ''
    if shown['who'] not in (None, shot['taster']):
        return None
    return next((name for name in ('next', 'safe') if esp.followed(shot, shown[name])), '')


def _taste():
    """1 to 10, or None for a shot nobody tasted: said on purpose, so a taste
    left out by mistake is still refused."""
    if request.form.get('taste') == NOT_TASTED:
        return None
    taste = parse_int(request.form.get('taste'), 'Taste', default=None)
    if taste is None:
        raise ValidationError('Taste is needed')
    taste += 0.5 if request.form.get('taste_half') else 0
    low, high = esp.FORM_LIMITS['taste']
    if not low <= taste <= high:
        raise ValidationError(f'Taste must be {low} to {high}')
    return taste


def _prep_sent(listed):
    """The prep ids the form says were used, in order. A linked one's button
    is prep_ and its link, which may have changed since the page was opened."""
    sent = [i for name, ids in request.form.lists() if re.fullmatch('prep(_[0-9]+)?', name) for i in ids]
    return sorted({_known(listed, parse_int(i, 'Prep', default=0), 'That prep')['id'] for i in sent})


def _check_links(listed, used, new):
    """Of prep that's linked, a shot uses one: never two, and never none on a
    new shot. (One changed later may be from before they were.)"""
    for link in {p['linked'] for p in listed if p['linked']}:
        n = sum(p['linked'] == link and p['id'] in used for p in listed)
        if n > 1 or (new and not n and link in _links(listed)):
            raise ValidationError('Pick one: ' + ' or '.join(p['name'] for p in listed if p['linked'] == link))


def _stopped_at():
    """When the page's timer was stopped (it says how many seconds ago), or
    None. A shot scored later was still pulled then: its grind number is in
    the era of that time. A number that can't be right isn't worth losing the
    shot over."""
    try:
        ago = int(request.form.get('stopped_ago') or '')
    except ValueError:
        return None
    return _now() - timedelta(seconds=ago) if 0 <= ago <= WAITS else None


def _pulled_at():
    """When a shot was pulled: as typed, or when its timer was stopped, or now."""
    value = (request.form.get('pulled_at') or '').strip()
    if not value:
        return _stopped_at() or _now()
    try:
        pulled_at = datetime.fromisoformat(value)
    except ValueError:
        raise ValidationError('When must be a date and time')
    if pulled_at.tzinfo or pulled_at > _now() + timedelta(minutes=10):
        raise ValidationError("When can't be in the future")
    return pulled_at


def _changed(cursor, was, shot):
    """What a changed shot's settings and time decide, worked out again: the
    era of its grind number, if it's said to have been pulled at another time,
    and which suggestion it followed."""
    out = {}
    if shot['pulled_at'] != was['pulled_at']:
        # Itself, as it was, with the rest: it may be the only one that says
        # which era its old time was in. Alone, it keeps its own.
        shots = _rows(cursor, ERAS_SQL)
        if len(shots) > 1:
            out['grind_era'] = esp.grind_era(shots, _zeroed(cursor), at=shot['pulled_at'])
    if was['shown'] and any(shot[k] != was[k] for k in (*esp.SETTINGS, 'taster')):
        out['pick'] = _picked(shot, json.loads(was['shown']))
    return out


@bp.route('/espresso/log', methods=['POST'])
@auth.login_required
def espresso_save():
    """Log a shot, or with an id, change one."""
    shot = {'bag_id': _id('bag_id'), 'profile_id': _id('profile_id'), 'pulled_at': _pulled_at(),
            'taste': _taste(), 'bad': int(bool(request.form.get('bad'))), 'notes': _text('notes', 255),
            **{k: _number(k) for k in ('grind', 'dose_g', 'out_g', 'temp_f')},
            **{k: _number(k, needed=False) for k in ('total_s', 'flow_s')}}
    for k in ('sour', 'bitter'):
        amount = parse_choice(request.form.get(k), k.title(), [str(a) for a in esp.AMOUNTS], default=None)
        # Not tasted says nothing of how it tasted, so nothing ticked here
        # before it counts (the page clears these and greys them out).
        shot[k] = None if amount is None or shot['taste'] is None else int(amount)

    shot_id, form_id, saved, new_id = _id(), _text('form_id', 16), 'Saved.', None
    with _writing() as cursor:
        # The shot as it's saved already: the one being changed, or this one
        # sent twice, by a double tap, or a retry when the answer was lost.
        was = None
        if shot_id:
            was = _known(_rows(cursor, 'SELECT * FROM espresso_shots WHERE id = %s', (shot_id,)), shot_id, 'That shot')
        elif form_id:
            was = next(iter(_rows(cursor, 'SELECT * FROM espresso_shots WHERE form_id = %s', (form_id,))), None)
        if was and not request.form.get('pulled_at'):
            shot['pulled_at'] = was['pulled_at']    # unchanged, not now
        past = esp.DRIPS_ON if shot['pulled_at'] < esp.TAPPED_SINCE else 0
        if shot['total_s'] and shot['flow_s'] and shot['flow_s'] > shot['total_s'] + past:
            raise ValidationError("First drip to off can't be longer than the total")
        if not _known(_rows(cursor, BAGS_SQL), shot['bag_id'], 'That bag')['opened']:
            raise ValidationError('That bag is still in the freezer: open it on Setup first')
        _known(_rows(cursor, PROFILES_SQL), shot['profile_id'], 'That profile')
        # Only a form that asked says what prep was used: one that didn't
        # leaves a changed shot's as it was, and a new one's NULL.
        if request.form.get('prep_asked'):
            listed = _rows(cursor, PREP_SQL)
            used = _prep_sent(listed)
            if shot_id or not was:      # one sent twice was fine when it was saved
                _check_links(listed, used, new=not was)
            shot['prep'] = ','.join(map(str, used))
        tasters = _tasters(_rows(cursor, 'SELECT DISTINCT taster FROM espresso_shots'))
        shot['taster'] = parse_choice(request.form.get('taster'), 'Taster', tasters, default=JAMES)
        if shot_id:
            shot.update(_changed(cursor, was, shot))
            if shot['pulled_at'] != was['pulled_at']:
                _free_pour(cursor, shot_id)
            cursor.execute(f"UPDATE espresso_shots SET {', '.join(f'{k} = %s' for k in shot)} WHERE id = %s",
                           (*shot.values(), shot_id))
        elif was:
            # Something may have been put right before the retry.
            saved, new_id = 'That one was already saved.', was['id']
            if any(was[k] != v for k, v in shot.items()):
                saved = 'That one was already saved, before your last changes: tap Edit to make them.'
        else:
            # A re-zero logged on Setup since the last shot starts the grind
            # numbers over.
            era = esp.grind_era(_rows(cursor, ERAS_SQL), _zeroed(cursor), at=shot['pulled_at'])
            # What it was shown is kept, so whether it followed a suggestion
            # can be worked out again if esp.followed's rule changes.
            shown = _shown()
            kept = json.dumps(shown, separators=(',', ':')) if shown else None
            shot.update(grind_era=era, pick=_picked(shot, shown),
                        shown=kept if kept and len(kept) <= SHOWN_MAX else None, form_id=form_id or None)
            cursor.execute(f"INSERT INTO espresso_shots ({', '.join(shot)}) "
                           f"VALUES ({', '.join(['%s'] * len(shot))})", tuple(shot.values()))
            new_id = cursor.lastrowid
    _find_pours()
    # A changed shot may be from a bag long finished: back to the one in use.
    if shot_id:
        return _shot_done(saved, shot['taster'])
    return _shot_done(saved, shot['taster'], bag=shot['bag_id'], shot=new_id)


def _shot_done(saved, taster, **log):
    """Back to the list on History if a changed shot was opened from it, or to
    the Log page."""
    if request.form.get('from') == 'history':
        return redirect(url_for('espresso.espresso_history', who=None if taster == JAMES else taster,
                                saved=saved, _anchor='shots'))
    return redirect(url_for('espresso.espresso_log', **log, saved=saved))


@bp.route('/espresso/delete', methods=['POST'])
@auth.login_required
def espresso_delete():
    with _writing() as cursor:
        cursor.execute('DELETE FROM espresso_shots WHERE id = %s', (_id(),))
    _find_pours()
    return _shot_done('Deleted.', _text('taster', 20))


##### /espresso/pour: the pours off the scale #####

# The PC sends one pour at a time, and everything it has saved when it first
# can, or when they've been found again.
POUR_LIMITS = '60 per minute; 1000 per day'
POUR_SECONDS = (5, 200)               # from the first drip to the last drops
POUR_GRAMS = (20, 150)
POUR_READINGS = 2000                  # at about 9 a second, over 3 minutes
POURS_SINCE = datetime(2026, 12, 30)  # the first the scale ever sent
POUR_WAIT = 5                         # seconds, for the one before it to be saved
_NO_SUCH_TABLE, _DUPLICATE = 1146, 1062

# Before History lists a pour without a shot. Its shot may still be on the
# phone, waiting for its score, and that can be the next morning. Listed
# sooner, "This shot" could give its pour to another shot, and "Not a shot"
# deletes it.
POUR_SETTLES = timedelta(days=1)

FREE_POURS_SQL = """
SELECT id, dripped_at, ended_at, out_g
FROM espresso_pours
WHERE shot_id IS NULL
ORDER BY ended_at, id
"""

NO_POUR_SQL = """
SELECT s.id, s.pulled_at, s.total_s, s.out_g
FROM espresso_shots s
LEFT JOIN espresso_pours p ON p.shot_id = s.id
WHERE p.id IS NULL
    AND s.pulled_at >= %s
ORDER BY s.pulled_at, s.id
"""

SHOT_POUR_SQL = """
SELECT p.dripped_at, p.ended_at, p.out_g, p.readings, s.total_s
FROM espresso_pours p
INNER JOIN espresso_shots s ON s.id = p.shot_id
WHERE p.shot_id = %s
"""


def _free_pour(cursor, shot_id):
    """A shot moved to another time may have another pour, so it lets go of the
    one it has. With the move, not after it: if that failed, nothing would say
    later that the old pour isn't its own. The table not being there yet is no
    reason to lose the change, and MySQL carries on after it."""
    try:
        cursor.execute('UPDATE espresso_pours SET shot_id = NULL WHERE shot_id = %s', (shot_id,))
    except Exception as e:
        if getattr(e, 'errno', None) != _NO_SUCH_TABLE:
            raise


def _find_pours():
    """Give each pour without a shot its shot, where that's clear
    (espresso_pours.match). Called after a pour comes in and after a shot is
    saved, since either can be first. It looks at every one still waiting: a
    shot can settle an earlier one too. A deleted shot's pour is free again.

    What was saved is saved already, so a failure here (the table isn't there
    yet) is only reported."""
    try:
        with _writing() as cursor:
            cursor.execute('UPDATE espresso_pours SET shot_id = NULL WHERE shot_id NOT IN (SELECT id FROM espresso_shots)')
            free = _rows(cursor, FREE_POURS_SQL)
            if free:
                shots = _rows(cursor, NO_POUR_SQL, (free[0]['ended_at'] - espresso_pours.MINUTE,))
                for pour_id, shot_id in espresso_pours.match(free, shots):
                    cursor.execute('UPDATE espresso_pours SET shot_id = %s WHERE id = %s', (shot_id, pour_id))
    except Exception as e:
        alerts.alert_throttled('espresso_pours_failed', exc=type(e).__name__, msg=e)


def _within(value, limits):
    """Is it a number (from JSON) inside these limits? NaN never is."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and limits[0] <= value <= limits[1]


def _moment(value, name):
    """A time sent as 2026-12-31T13:23:59.991Z, in Pacific and to the tenth of
    a second, as the table keeps it."""
    try:
        at = datetime.fromisoformat(value)
        if at.tzinfo is None:
            raise ValueError
        at = (at + timedelta(microseconds=50_000)).astimezone(PACIFIC).replace(tzinfo=None)
    except (TypeError, ValueError, OverflowError):
        raise ValidationError(f'{name} must be a time with its zone')
    # A minute, in case the two clocks don't quite agree.
    if not POURS_SINCE <= at <= _now() + timedelta(minutes=1):
        raise ValidationError(f"{name} can't be right")
    return at.replace(microsecond=at.microsecond // 100_000 * 100_000)


def _pour_sent():
    """The pour in the request, as its row. It's sent the way the PC keeps it
    (record in groundskeeper's scale/pours.py). Anything out of range is
    refused, not clamped."""
    sent = json_object(silent=True)
    dripped_at, ended_at = _moment(sent.get('first_drip'), 'first_drip'), _moment(sent.get('end'), 'end')
    if not _within((ended_at - dripped_at).total_seconds(), POUR_SECONDS):
        raise ValidationError('A pour takes {} to {} seconds'.format(*POUR_SECONDS))
    if not _within(sent.get('grams'), POUR_GRAMS):
        raise ValidationError('grams must be {} to {}'.format(*POUR_GRAMS))
    if not isinstance(sent.get('gap_over_1s'), bool):
        raise ValidationError('gap_over_1s must be true or false')
    readings = sent.get('readings')
    if not isinstance(readings, list) or not 1 <= len(readings) <= POUR_READINGS:
        raise ValidationError(f'readings must be a list of 1 to {POUR_READINGS}')
    # The scale itself stops at 2 kg, and shows less than nothing once a tared
    # cup is lifted off.
    if not all(isinstance(r, list) and len(r) == 2 and _within(r[0], (-60, 300)) and _within(r[1], (-3000, 3000))
               for r in readings):
        raise ValidationError('Each reading must be [seconds, grams]')
    return {'dripped_at': dripped_at, 'ended_at': ended_at, 'out_g': round(sent['grams'], 1), 'gap': int(sent['gap_over_1s']),
            'readings': json.dumps([[round(t, 2), round(g, 2)] for t, g in readings], separators=(',', ':'))}


@bp.route('/espresso/pour', methods=['POST'])
@limiter.limit(POUR_LIMITS)
def espresso_pour():
    """Save a pour off the scale. The PC that sends them has a key of its own,
    in the X-Scale-Key header. It can add pours and correct them, and nothing
    else: it's never the admin password, which opens everything.

    One that overlaps a pour that's saved already is the same pour: sent
    again, or found again in the scale's messages with better rules. Its
    numbers are replaced and it keeps its shot (James, 2027-01-01). So the PC
    can always send a pour again."""
    if not _same(request.headers.get('X-Scale-Key'), config.SCALE_KEY):
        return jsonify(error='Not the right key'), 401
    pour = _pour_sent()
    # One at a time: two sent at once wouldn't see each other's row, and the
    # same pour would be there twice.
    with db_cursor() as (conn, cursor), named_lock(cursor, 'espresso_pours', POUR_WAIT), transaction(conn, cursor):
        # Two, if what was cut in two is one pour now: the one with a shot
        # stays. The other goes first, or both could have one first drip.
        there = [row['id'] for row in _rows(cursor, 'SELECT id FROM espresso_pours WHERE dripped_at <= %s AND ended_at >= %s '
                                                    'ORDER BY shot_id IS NULL, ended_at DESC', (pour['ended_at'], pour['dripped_at']))]
        for other in there[1:]:
            cursor.execute('DELETE FROM espresso_pours WHERE id = %s', (other,))
        if there:
            cursor.execute(f"UPDATE espresso_pours SET {', '.join(f'{k} = %s' for k in pour)} WHERE id = %s",
                           (*pour.values(), there[0]))
        else:
            cursor.execute(f"INSERT INTO espresso_pours ({', '.join(pour)}) "
                           f"VALUES ({', '.join(['%s'] * len(pour))})", tuple(pour.values()))
    _find_pours()
    return jsonify(saved=True)


@bp.route('/espresso/from_scale')
@auth.login_required
def espresso_from_scale():
    """What the scale says of the shot being scored, whose timer stopped ?ago=
    seconds ago: its grams, and how long it flowed, for a first drip that
    wasn't tapped. Nothing if no pour fits, or it isn't here yet.

    Nothing else about the pour, not even that one came in odd: James would
    score that and not the cup (2026-12-30)."""
    ago = parse_float(request.args.get('ago'), 'ago', default=None)
    if ago is None or not 0 <= ago <= WAITS:
        return jsonify({})
    off = datetime.now(PACIFIC).replace(tzinfo=None) - timedelta(seconds=ago)
    with db_cursor() as (_conn, cursor):
        pour = espresso_pours.just_ended(_rows(cursor, FREE_POURS_SQL), off)
    if not pour:
        return jsonify({})
    return jsonify(out_g=pour['out_g'], flow_s=espresso_pours.tapped_flow(pour, off))


@bp.route('/espresso/shot_pour')
@auth.login_required
def espresso_shot_pour():
    """A saved shot's pour, for History to draw when it's opened."""
    with db_cursor() as (_conn, cursor):
        pour = next(iter(_rows(cursor, SHOT_POUR_SQL, (parse_int(request.args.get('shot'), 'shot', default=0),))), None)
    if not pour:
        return jsonify({})
    seconds = (pour['ended_at'] - pour['dripped_at']).total_seconds()
    return jsonify(out_g=pour['out_g'], seconds=seconds, starts=espresso_pours.starts_at(pour, pour['total_s']),
                   flow=espresso_pours.flow(json.loads(pour['readings']), seconds))


def _lost_pours(free, shots, poured):
    """The pours that found no shot, oldest first, each with the `shot` it's
    nearest to. `shots` is everyone's, `poured` the ids of those with a pour."""
    without = [s for s in shots if s['id'] not in poured]
    return [{**p, 'shot': espresso_pours.nearest(p, without)} for p in free if p['ended_at'] < _now() - POUR_SETTLES]


@bp.route('/espresso/lost_pour', methods=['POST'])
@auth.login_required
def espresso_lost_pour():
    """A pour that found no shot: it was this shot's, or it was no shot and goes.
    Either can settle another that's waiting. Tapped twice is fine."""
    pour_id = _id()
    with _writing() as cursor:
        if request.form.get('drop'):
            saved = 'Deleted.'
            cursor.execute('DELETE FROM espresso_pours WHERE id = %s AND shot_id IS NULL', (pour_id,))
        else:
            saved, shot_id = 'Saved.', _id('shot')
            _known(_rows(cursor, 'SELECT id FROM espresso_shots WHERE id = %s', (shot_id,)), shot_id, 'That shot')
            taken = ValidationError('That shot has a pour already')
            if any(p['id'] != pour_id for p in _rows(cursor, 'SELECT id FROM espresso_pours WHERE shot_id = %s', (shot_id,))):
                raise taken
            try:
                cursor.execute('UPDATE espresso_pours SET shot_id = %s WHERE id = %s AND shot_id IS NULL', (shot_id, pour_id))
            except Exception as e:
                if getattr(e, 'errno', None) != _DUPLICATE:
                    raise
                raise taken from e      # it got one since the line above (uq_shot)
    _find_pours()
    return _shot_done(saved, _text('taster', 20))


##### /espresso/history #####

SHOTS_SHOWN = {'phone': 20, 'pc': 40}  # the list of every shot, until Show all
BEST_SHOWN = 10                       # and each Best coffee list
CHART_SHOTS = 60                      # the Taste chart's shorter view
# A row on fewer scored shots than this is greyed: the same settings on the
# same bag move taste by about 1.2 points, so a few shots can be luck.
FEW_SHOTS = 5
# A flavor family on fewer coffees than this isn't drawn.
FEW_COFFEES = 3
PROFILES_DRAWN = 5                    # as many columns as fit a phone
# How far above or below its bag's average a shot is drawn on the setting
# charts. The few further off sit at the edge, so all six read the same.
REACH = 4
SET_EXACTLY = ('temp_f', 'dose_g')    # set by hand, never measured, so no stray values to cut off

# The charts are as wide as the page gives them, with their text one size, so
# places on them are in percent: from the left, and from the top.


AWAY = timedelta(days=70)             # a gap between shots worth marking


def _scale(low, high, start=0, end=100):
    """Where a value goes between two places, never past either."""
    return lambda v: round(start + min(max((v - low) / ((high - low) or 1), 0), 1) * (end - start), 2)


def _long_day(day):
    return f'{day:%b} {day.day}, {day.year}'


@bp.app_template_filter('espresso_line')
def _shot_line(shot):
    """A shot in a few words, for the line under a chart."""
    return (f"{_long_day(shot['pulled_at'])}: taste {shot['taste'] or 0:g}, {shot['title']}, "
            f"grind {shot['grind']:g}, {shot['dose_g']:g} to {shot['out_g']:g} g, "
            f"{shot['temp_f']:g}\N{DEGREE SIGN}, {shot['version']}" + (f", {shot['total_s']} s" if shot['total_s'] else ''))


def _taste_chart(shots, done, bags, most=None):
    """Taste shot by shot (the newest `most`), with the average of the last
    ten, a mark for any upkeep `done` between two of them, a gap of months
    where there is one, and which coffee each was, in the color of its
    roast: a bag of the same coffee roasted another way starts again."""
    good = esp.scored(shots)
    average = esp.running([s['taste'] for s in good])
    good, average = good[-(most or len(good)):], average[-(most or len(good)):]
    if not good:
        return None
    x, y = _scale(0, len(good) - 1) if len(good) > 1 else lambda i: 50 + 100 * i, _scale(1, 10, 100, 0)
    # Halfway between the last shot before it and the first after. An older
    # re-zero can have a shot's own time, and was done before it.
    pulled, gaps = [s['pulled_at'] for s in good], {}
    for u in done:
        gaps.setdefault(bisect_left(pulled, u['done_at']), []).append(f"{u['done_at']:%b} {u['done_at'].day}: {u['name']}")
    coffees, last = [], None
    for i, s in enumerate(good):
        roast = bags[s['bag_id']]['roast']
        if (s['bean'], roast) != last:
            coffees.append({'from': i, 'title': s['title'], 'name': s['name'], 'roast': roast})
            last = s['bean'], roast
        coffees[-1]['to'] = i
    return {'n': len(good),
            'marks': [{'x': x(i - 0.5), 'tip': '. '.join(said)} for i, said in gaps.items() if 0 < i < len(good)],
            'dots': [{'x': x(i), 'y': y(s['taste']), 'picked': bool(s['pick']), 'id': s['id']} for i, s in enumerate(good)],
            'line': ' '.join(f'{x(i)},{y(a)}' for i, a in enumerate(average)),
            'away': [{'x': x(i - 0.5), 'before': f'{pulled[i - 1]:%b %Y}', 'after': f'{pulled[i]:%b %Y}'}
                     for i in range(1, len(good)) if pulled[i] - pulled[i - 1] > AWAY],
            'coffees': [{**c, 'x': x(c['from'] - 0.5), 'wide': round(x(c['to'] + 0.5) - x(c['from'] - 0.5), 2)} for c in coffees],
            'ys': [(y(v), v) for v in (2, 4, 6, 8, 10)],
            'xs': [_long_day(good[i]['pulled_at']) for i in sorted({0, len(good) - 1})]}


def _knob_chart(shots, knob):
    """Taste, above or below the bag's average, against a knob. The few shots
    furthest out sit at the edges, or they'd squeeze the rest together. Not on
    SET_EXACTLY's: James picks those numbers, so each has its own place."""
    points, bands = esp.against(shots, knob)
    if not points:
        return None
    values = sorted(p[0] for p in points)
    if knob in SET_EXACTLY:
        low, high = values[0], values[-1]
    else:
        low, high = values[int(len(values) * 0.015)], values[math.ceil(len(values) * 0.985) - 1]
    x = _scale(low, high) if high > low else lambda v: 50
    y = _scale(-REACH, REACH, 100, 0)
    ends = [f'{low:.1f}', f'{high:.1f}'] if high > low else [f'{low:.1f}']
    if knob == 'grind' and high > low:
        ends = [f'{low:+.1f}, finer', f'coarser, {high:+.1f}']
    return {'dots': [{'x': x(v), 'y': y(t), 'id': s['id']} for v, t, s in points],
            'bands': [{'x': x(v), 'y': y(t), 'tip': f'Around {v:.1f}: {t:+.1f} over {n} shots'} for v, t, n in bands],
            'line': ' '.join(f'{x(v)},{y(t)}' for v, t, _n in bands),
            'ys': [(y(v), f'{v:+d}' if v else '0') for v in range(-REACH, REACH + 1, 2)], 'xs': ends}


# In a column chart, for keeping dots off each other: how tall it is, how far
# apart two dots must be, and how far to a side one can move, all in pixels.
COLUMNS_TALL, DOT_APART = 200, 9
DOT_SIDES = {True: (0, 9, -9, 18, -18), False: (0, 9, -9)}     # with room, and five columns on a phone


def _column_chart(columns):
    """A chart of what coffees scored, in columns: a dot each, and beside them
    the score to expect of one like that with its likely range. Each column is
    {'name', 'under', 'score' and 'half' (that range each side; both None for
    just the dots), 'dots': [(name, average, scored shots)]}. None with under
    two of them."""
    if len(columns) < 2:
        return None
    ends = [v for c in columns for v in ([d[1] for d in c['dots']]
                                         + ([c['score'] - c['half'], c['score'] + c['half']] if c['score'] is not None else []))]
    low, high = max(math.floor(min(ends)), 1), min(math.ceil(max(ends)), 10)
    y = _scale(low, high, 100, 0)
    out = []
    for c in columns:
        dots, put = [], []
        for name, average, n in sorted(c['dots'], key=lambda d: -d[2]):
            at = y(average) / 100 * COLUMNS_TALL
            free = (o for o in DOT_SIDES[len(columns) < 5] if all(math.hypot(o - a, at - b) >= DOT_APART for a, b in put))
            put.append((next(free, 0), at))
            dots.append({'x': put[-1][0], 'y': y(average), 'few': n < FEW_SHOTS,
                         'tip': f"{name}: {average:.1f} average, {n} shot{'' if n == 1 else 's'}"})
        said = None
        if c['score'] is not None:
            low_end, high_end = max(c['score'] - c['half'], 1), min(c['score'] + c['half'], 10)
            said = {'y': y(c['score']), 'from': y(high_end), 'to': y(low_end), 'text': f"{c['score']:.1f}",
                    'tip': f"{c['name']}: {c['score']:.1f}, likely between {low_end:.1f} and {high_end:.1f}"}
        out.append({**c, 'dots': dots, 'said': said, 'coffees': sorted(c['dots'], key=lambda d: -d[1])})
    return {'columns': out, 'tall': COLUMNS_TALL, 'ys': [(y(v), v) for v in range(low, high + 1)]}


def _flavor_chart(flavors, names):
    """What the bag says: a column for each flavor family with enough
    coffees."""
    return _column_chart([
        {'name': f['name'], 'under': f"{len(f['coffees'])} coffees", 'score': f['score'], 'half': esp.LIKELY * f['doubt'],
         'dots': [(names[bean], average, n) for bean, average, n in f['coffees']]}
        for f in flavors if len(f['coffees']) >= FEW_COFFEES])


def _profiles_beside(shots, profiles):
    """The profiles to draw beside each other: the most pulled that have
    enough scored shots, in the order of their names."""
    n = {p: n for p, n, _average, _best in esp.averages(shots, lambda s: s['profile_id']) if n >= FEW_SHOTS}
    most = sorted(n, key=lambda p: -n[p])[:PROFILES_DRAWN]
    return [p['id'] for p in profiles if p['id'] in most]


def _profile_chart(shots, labels, beside, fair, names):
    """By profile: a column each, a dot per coffee pulled on it. What each
    should score on the same coffee is moved by one amount for all of them, up
    to where plain averages are, since scores have run lower or higher of late
    than over the whole log."""
    dots = {p: [(names[bean], average, n) for bean, n, average, _best in
                esp.averages([s for s in shots if s['profile_id'] == p], lambda s: s['bean'])] for p in beside}
    away = [average - fair['profiles'][p] for p in beside for _name, average, _n in dots[p]] if fair else []
    return _column_chart([
        {'name': labels[p].split(' ')[0], 'profile': p, 'under': f"{sum(n for _name, _average, n in dots[p])} shots", 'dots': dots[p],
         'score': fair['profiles'][p] + sum(away) / len(away) if fair else None,
         'half': esp.LIKELY * fair['beside'][p] if fair else None}
        for p in beside])


def _best(shots, bags, key, fair=None):
    """One Best coffee list, the best average first: each row {'n' (scored
    shots), 'average', 'best', 'bags' (how many), 'newest' (the newest of
    them, which names the row and gives its roast and when last opened)}.
    With `fair` ({key: (score, how far out it could be)}), each has its
    'fair' too, and the best of those is first. 'range' is where its score
    likely is, in percent of the way from 1 to 10, to draw.
    James asked for roasters and coffees as well as bags, to see which are
    worth buying again (2026-12-15)."""
    ids = esp.bags_of(shots, key)
    rows = []
    for k, n, average, best in esp.averages(shots, key):
        newest = max((bags[i] for i in ids[k]), key=lambda b: (b['opened'] or date.min, b['id']))
        mine, at = fair.get(k) if fair else None, _scale(1, 10)
        score, half = (mine[0], esp.LIKELY * mine[1]) if mine else (average, 0)
        rows.append({'n': n, 'average': average, 'best': best, 'bags': len(ids[k]), 'newest': newest, 'fair': mine,
                     'score': score, 'half': half, 'range': (at(score - half), at(score), at(score + half))})
    return sorted(rows, key=lambda r: -r['fair'][0] if r['fair'] else 0)


def _comparison(shots, profiles, prep):
    """The prep being compared, as History shows it: {'rows': [(name, shots,
    how much their times vary)], 'said': the verdict}; None with none on
    Compare. By how steady the times are, never by taste: whoever scores a
    shot knows which tool it had. Everyone's shots count."""
    compared = _compared(prep)[:2]
    if not compared:
        return None
    names = {p['id']: p['name'] for p in prep}
    first, other = names[compared[0]], names[compared[1]] if len(compared) > 1 else None
    # With no profiles saved there are no shots either, and Times needs a curve.
    times = esp.Times([s for s in shots if not s['bad']][-esp.MODEL_SHOTS:], esp.curves_of(profiles)) if profiles else None
    timed = times.shots if times else []
    sides = esp.prep_sides([_prep_used(s) for s in timed], compared)
    found = esp.steadiness(times, sides) if timed else None   # None until each side has two shots
    counts = sides.count(True), sides.count(False)
    if not found or min(counts) < COMPARE_FROM:
        said = f'Too early to say: it takes at least {COMPARE_FROM} shots each way.'
    else:
        if found['high'] < 1:
            said = f'Probably steadier with {first}.'
        elif found['low'] > 1:
            said = f'Probably steadier with {other}.' if other else f'Probably steadier without {first}.'
        else:
            said = 'About the same: use whichever you like.' if min(counts) >= COMPARE_ENOUGH else "Can't tell yet."
        longer = round(100 * found['longer'])
        said += (f" Shots with {first} take {abs(longer)}% {'longer' if longer > 0 else 'less time'}." if longer
                 else f' Shots with {first} take no longer or shorter.')
    vary = (found['with'], found['without']) if found else (None, None)
    return {'rows': list(zip((first, other or 'Without it'), counts, vary)), 'said': said}


@bp.route('/espresso/history')
@auth.login_required
def espresso_history():
    with db_cursor() as (_conn, cursor):
        bags, profiles, shots = _read(cursor)
        prep = _rows(cursor, PREP_SQL)
        kinds, done = _rows(cursor, KINDS_SQL), _rows(cursor, UPKEEP_SQL)
        poured = {row['shot_id'] for row in _rows(cursor, 'SELECT shot_id FROM espresso_pours WHERE shot_id IS NOT NULL')}
        lost = _lost_pours(_rows(cursor, FREE_POURS_SQL), shots, poured)
    tasters = _tasters(shots)
    who = _who(tasters)
    # From everyone's shots, which all say how long one takes.
    compared, due = _comparison(shots, profiles, prep), _due(kinds, done, shots)
    everyones, shots = shots, [s for s in shots if s['taster'] == who]
    beside = _profiles_beside(shots, profiles)
    fair = esp.fair_scores(everyones, profiles, {b['id']: b['notes'] for b in bags}, _now(), who, beside)
    by_id = {b['id']: b for b in bags}
    names = {b['bean']: b['title'] for b in reversed(bags)}      # as its newest bag has it
    labels = {p['id']: f"{p['version']} {p['label']}" for p in profiles}
    by_profile = [{'id': p, 'name': labels[p], 'n': n, 'average': average, 'best': best,
                   'fair': fair['profiles'].get(p) if fair else None}
                  for p, n, average, best in esp.averages(shots, lambda s: s['profile_id'])]
    by_profile.sort(key=lambda r: -(r['fair'] or 0))
    charts = [_taste_chart(shots, done, by_id, CHART_SHOTS)]
    if charts[0] and charts[0]['n'] < len(esp.scored(shots)):
        charts.append(_taste_chart(shots, done, by_id))
    return render_template(
        'espresso_history.html', summary=esp.summary(shots), shots=shots[::-1], scored=len(esp.scored(shots)),
        charts=charts if charts[0] else [], knobs=[(plot[0], _knob_chart(shots, knob)) for knob, plot in esp.PLOTS.items()],
        who=who, tasters=tasters, saved=request.args.get('saved'), due=due, curves=_curves(profiles),
        poured=poured, lost=lost,
        # A roaster is the same whatever its case, like a bean (_bean).
        by_roaster=_best(shots, by_id, lambda s: s['roaster'].lower()),
        by_coffee=_best(shots, by_id, lambda s: s['bean'], fair and fair['coffees']),
        by_bag=_best(shots, by_id, lambda s: s['bag_id']),
        best_shown=BEST_SHOWN, shots_shown=SHOTS_SHOWN, few_shots=FEW_SHOTS, by_profile=by_profile, fair=bool(fair),
        profile_chart=_profile_chart(shots, labels, beside, fair, names),
        not_drawn=[r['name'].split(' ')[0] for r in by_profile if r['id'] not in beside],
        flavors=_flavor_chart(fair['flavors'], names) if fair else None, compared=compared)


##### /espresso/setup #####

def _to_try(shots, profiles):
    """esp.profile_to_try, as the page shows it: James's, since he programs
    the machine. It's on Setup, not the Log page, so it's there when a bag is
    opened and not at every shot: not a daily thing (James, 2026-12-24)."""
    found = esp.profile_to_try(shots, profiles, _now(), JAMES)
    if not found or 'waiting' in found:
        return found
    # How the profile it's most like has tasted.
    _key, n, average, _top = next(row for row in esp.averages([s for s in shots if s['taster'] == JAMES],
                                                              lambda s: s['profile_id']) if row[0] == found['like']['id'])
    curves = [{'label': c.label, 'why': c.why, 'steps': c.steps, 'said': _steps(c.steps)} for c in found['curves']]
    return {**found, 'first': curves[0], 'others': curves[1:], 'like_n': n, 'like_average': average}


@bp.route('/espresso/setup')
@auth.login_required
def espresso_setup():
    with db_cursor() as (_conn, cursor):
        bags, profiles, shots = _read(cursor)
        prep = _rows(cursor, PREP_SQL)
        kinds, done = _rows(cursor, KINDS_SQL), _rows(cursor, UPKEEP_SQL)
    # A re-zero can be taken back only until a shot is logged after it, since
    # a shot's era is set when it's saved.
    pending = esp.zeroed_since(shots, [u['done_at'] for u in done if u['rezero']])
    for u in done:
        u['kept'] = u['rezero'] and u['done_at'] not in pending
    waiting = next((u['id'] for u in reversed(done) if u['rezero'] and not u['kept']), None)
    upkeep = [{**k, 'pending': waiting if k['rezero'] else None} for k in _upkeep(kinds, done, shots)]
    edit = next((b for b in bags if str(b['id']) == request.args.get('edit')), None)
    # What earlier labels said, offered as you type, so one origin isn't
    # spelled two ways. Anything else can still be typed.
    said = {k: sorted({b[k] for b in bags if b[k]}, key=str.casefold) for k in BAG_SAYS if k != 'altitude'}
    said['process'] = sorted(set(said['process']) | set(PROCESSES), key=str.casefold)
    # A bag out of the freezer, being opened: the edit form, with the bags
    # it takes over from to finish.
    opening = next((b for b in bags if str(b['id']) == request.args.get('open') and not b['opened']), None)
    beans = {}   # each bean once, its newest bag's details
    for bag in bags:
        beans.setdefault(bag['bean'], bag)
    # What each bag has done so far: everyone's shots, and James's taste.
    pulled = Counter(s['bag_id'] for s in shots)
    tasted = {bag: average for bag, _n, average, _best in esp.averages([s for s in shots if s['taster'] == JAMES],
                                                                     lambda s: s['bag_id'])}
    for bag in bags:
        bag.update(shots=pulled[bag['id']], average=tasted.get(bag['id']))
    by_profile = {p: (n, average) for p, n, average, _best in esp.averages([s for s in shots if s['taster'] == JAMES],
                                                                          lambda s: s['profile_id'])}
    return render_template(
        'espresso_setup.html', bags=bags, edit=edit or opening, opening=opening, beans=list(beans.values()),
        curves=_curves(profiles), by_profile=by_profile, profiles=profiles, to_try=_to_try(shots, profiles), fair_try=esp.FAIR_TRY, roasts=esp.ROASTS,
        letters=esp.LETTERS, steps=esp.STEPS, today=pacific_today(),
        saved=request.args.get('saved'), upkeep=upkeep, kinds=kinds, done_lately=done[:-UPKEEP_LISTED - 1:-1],
        prep=prep, links=_links(prep), said=said, widths=BAG_SAYS)


@bp.route('/espresso/bag', methods=['POST'])
@auth.login_required
def espresso_bag():
    """Open a bag, put a new one in the freezer, or with an id, change one
    (`opening` it out of the freezer, if it says so)."""
    bag_id = _id()
    new, opening = not bag_id, bool(bag_id and request.form.get('opening'))
    frozen, thawed = _day('frozen', 'Frozen'), _day('thawed', 'Out of the freezer')
    bag = {'roaster': _text('roaster', 60, 'Roaster'), 'name': _text('name', 80, 'Name'),
           # Picked every time, so a Medium is never just what the form started on.
           'roast': parse_choice(request.form.get('roast'), 'Roast', esp.ROASTS, default=None),
           **{k: _text(k, width) for k, width in BAG_SAYS.items()},
           'decaf': int(bool(request.form.get('decaf'))), 'roast_date': _day('roast_date', 'Roast date'),
           'frozen': frozen, 'thawed': thawed,
           # A bag waiting in the freezer isn't opened yet.
           'opened': _day('opened', 'Opened', needed=opening or not frozen),
           'size_g': parse_int(request.form.get('size_g'), 'Size', default=None, min_value=1, max_value=5000),
           'notes': _text('notes', 255), 'general_notes': _text('general_notes', 255),
           # These are for beans James roasted.
           'green_g': parse_int(request.form.get('green_g'), 'Green weight', default=None, min_value=1, max_value=5000),
           'first_crack_s': _seconds('first_crack', 'First crack'), 'roast_s': _seconds('roast_time', 'Total roast'),
           'roast_notes': _text('roast_notes', 255)}
    if not bag['roast']:
        raise ValidationError('Roast is needed: your best guess by eye')
    if bag['green_g'] and bag['size_g'] and bag['size_g'] >= bag['green_g']:
        raise ValidationError('The yield must be less than the green weight')
    if bag['first_crack_s'] and bag['roast_s'] and bag['first_crack_s'] >= bag['roast_s']:
        raise ValidationError('First crack must be before the roast ends')
    if thawed and not frozen:
        raise ValidationError('Out of the freezer needs the day it went in')
    if thawed and thawed < frozen:
        raise ValidationError("It can't come out of the freezer before it went in")
    if frozen and bag['opened'] and not thawed:
        raise ValidationError('An open bag that was frozen needs the day it came out')
    if thawed and bag['opened'] and thawed > bag['opened']:
        raise ValidationError("It went in the freezer sealed, so it can't be opened before it came out")
    with _writing() as cursor:
        # The same bag opened twice is a second tap, or Back and the button
        # again. Two the same in the freezer can be two bags.
        same = next((b for b in _rows(cursor, BAGS_SQL) if not b['finished'] and all(b[k] == v for k, v in bag.items())),
                    None) if new and bag['opened'] else None
        if same:
            bag_id = same['id']
        elif new:
            cursor.execute(f"INSERT INTO espresso_bags ({', '.join(bag)}) "
                           f"VALUES ({', '.join(['%s'] * len(bag))})", tuple(bag.values()))
            bag_id = cursor.lastrowid
        else:
            _known(_rows(cursor, BAGS_SQL), bag_id, 'That bag')
            cursor.execute(f"UPDATE espresso_bags SET {', '.join(f'{k} = %s' for k in bag)} WHERE id = %s",
                           (*bag.values(), bag_id))
        # The bags it takes over from, once it's open. None was finished before
        # it was opened itself.
        if bag['opened'] and (new or opening):
            for done in request.form.getlist('finish'):
                cursor.execute('UPDATE espresso_bags SET finished = CASE WHEN opened > %s THEN opened ELSE %s END '
                               'WHERE id = %s AND id <> %s AND finished IS NULL',
                               (bag['opened'], bag['opened'], parse_int(done, 'finish', default=0), bag_id))
    if not bag['opened']:
        if bag['thawed']:
            return redirect(url_for('espresso.espresso_setup', saved='Out of the freezer.', _anchor='thawing'))
        return redirect(url_for('espresso.espresso_setup', saved='In the freezer.', _anchor='freezer'))
    if new or opening:
        return redirect(url_for('espresso.espresso_log', bag=bag_id, saved='Bag opened.'))
    return redirect(url_for('espresso.espresso_setup', saved='Saved.'))


@bp.route('/espresso/bag_thaw', methods=['POST'])
@auth.login_required
def espresso_bag_thaw():
    """A bag came out of the freezer today. It waits under Out of the freezer
    until it's opened from there."""
    today = pacific_today()
    with _writing() as cursor:
        bag = _known(_rows(cursor, BAGS_SQL), _id(), 'That bag')
        # Taken out already: a second tap changes nothing.
        if bag['frozen'] and not bag['thawed']:
            if bag['frozen'] > today:
                raise ValidationError("Its frozen date is after today: fix it with Edit first")
            cursor.execute('UPDATE espresso_bags SET thawed = %s WHERE id = %s', (today, bag['id']))
    return redirect(url_for('espresso.espresso_setup', saved='Out of the freezer.', _anchor='thawing'))


def _moved():
    """How far a re-zero moved the grind numbers: what one was, less what it
    is now, the short way round the dial (48 that's now 0 moved by -2). None
    if not said; one without the other is refused."""
    low, high = esp.FORM_LIMITS['grind']
    was, now = (parse_float(request.form.get(k), 'Each grind number', default=None) for k in ('moved_from', 'moved_to'))
    if was is None and now is None:
        return None
    if was is None or now is None:
        raise ValidationError('Give both numbers, what it was and what it is now, or neither')
    if not (low <= was <= high and low <= now <= high):
        raise ValidationError(f'Each grind number must be {low} to {high}')
    moved = was - now
    if abs(moved) > high / 2:
        moved -= math.copysign(high, moved)
    return round(moved, 1)


def _already(cursor, done, **said):
    """This one is noted already, by a second tap. Anything said now that
    wasn't then is added to it."""
    said = {k: v for k, v in said.items() if v not in (None, '', done[k])}
    more = {k: v for k, v in said.items() if done[k] in (None, '')}
    if more:
        cursor.execute(f"UPDATE espresso_upkeep SET {', '.join(f'{k} = %s' for k in more)} WHERE id = %s",
                       (*more.values(), done['id']))
    if said != more:
        return 'Already noted, with something else said: take that one back first to change it.'
    return 'Already noted: this was added to it.' if more else 'Already noted.'


def _log_rezero(cursor, kind):
    """The grinder was re-zeroed just now, so the next shot starts its grind
    numbers over. What to say about it."""
    if request.form.get('day'):
        raise ValidationError("A re-zero is logged when it's done, not for another day")
    moved, now = _moved(), _now()
    eras = _rows(cursor, ERAS_SQL)
    if pending := esp.zeroed_since(eras, _zeroed(cursor)):
        done = next(z for z in _rows(cursor, REZEROS_SQL) if z['zeroed_at'] == pending[-1])
        return _already(cursor, done, moved=moved, notes=_text('notes', 255))
    # It only counts if it's after the latest shot (esp.zeroed_since), and a
    # shot's time can be typed up to 10 minutes ahead.
    if eras and eras[-1]['pulled_at'] >= now:
        raise ValidationError(f"The latest shot is logged at {eras[-1]['pulled_at']:%H:%M:%S}, not before now: "
                              'try again after that, or change its time')
    cursor.execute('INSERT INTO espresso_upkeep (kind_id, done_at, moved, notes) VALUES (%s, %s, %s, %s)',
                   (kind['id'], now, moved, _text('notes', 255)))
    return 'Noted: the next shot starts the grind numbers over.'


def _log_upkeep(cursor, kind):
    """This kind of upkeep was done today, or on the day given. What to say
    about it."""
    now, day = _now(), _day('day', 'Day')
    if day and day > now.date():
        raise ValidationError("Day can't be after today")
    # Another day's time isn't known, so noon.
    done_at = now if day in (None, now.date()) else datetime.combine(day, time(12))
    for u in _rows(cursor, UPKEEP_SQL):
        if u['kind_id'] == kind['id'] and u['done_at'].date() == done_at.date():
            return _already(cursor, u, notes=_text('notes', 255))
    cursor.execute('INSERT INTO espresso_upkeep (kind_id, done_at, notes) VALUES (%s, %s, %s)',
                   (kind['id'], done_at, _text('notes', 255)))
    return f"{kind['name']} noted."


@bp.route('/espresso/upkeep', methods=['POST'])
@auth.login_required
def espresso_upkeep():
    """Log one thing done to the machine or grinder, or with `delete`, take
    one back. A re-zero can be taken back only while no shot has been logged
    since, since a shot's era is set when it's saved."""
    with _writing() as cursor:
        if request.form.get('delete'):
            gone = next((u for u in _rows(cursor, UPKEEP_SQL) if u['id'] == _id()), None)
            if gone and gone['rezero'] and not esp.zeroed_since(_rows(cursor, ERAS_SQL), [gone['done_at']]):
                saved = 'A shot has been logged since, so it stays.'
            else:
                cursor.execute('DELETE FROM espresso_upkeep WHERE id = %s', (_id(),))
                saved = 'Deleted.'
        else:
            kind = _known(_rows(cursor, KINDS_SQL), _id('kind_id'), 'That kind of upkeep')
            saved = (_log_rezero if kind['rezero'] else _log_upkeep)(cursor, kind)
    return redirect(url_for('espresso.espresso_setup', saved=saved, _anchor='upkeep'))


def _every(field, name, high):
    """How often a kind of upkeep comes round, or None. Out of range is
    refused, not clamped, as on the log form."""
    every = parse_int(request.form.get(field), name, default=None)
    if every is not None and not 1 <= every <= high:
        raise ValidationError(f'{name} must be 1 to {high}, or empty')
    return every


@bp.route('/espresso/upkeep_kind', methods=['POST'])
@auth.login_required
def espresso_upkeep_kind():
    """Add a kind of upkeep, or with an id, change one. Never deleted: what
    was done keeps its name."""
    kind_id = _id()
    kind = {'name': _text('name', 40, 'Name'), 'every_days': _every('every_days', 'Days', 999),
            'every_shots': _every('every_shots', 'Shots', 9999)}
    with _writing() as cursor:
        listed = _rows(cursor, KINDS_SQL)
        if kind['name'].casefold() in {k['name'].casefold() for k in listed if k['id'] != kind_id}:
            raise ValidationError(f"{kind['name']} is on the list already")
        if kind_id:
            kind['active'] = int(bool(request.form.get('active')))
            if _known(listed, kind_id, 'That kind of upkeep')['rezero'] and not kind['active']:
                raise ValidationError("The suggestions use the re-zero, so it can't be turned off")
            cursor.execute(f"UPDATE espresso_upkeep_kinds SET {', '.join(f'{k} = %s' for k in kind)} WHERE id = %s",
                           (*kind.values(), kind_id))
        else:
            cursor.execute(f"INSERT INTO espresso_upkeep_kinds ({', '.join(kind)}) "
                           f"VALUES ({', '.join(['%s'] * len(kind))})", tuple(kind.values()))
    return redirect(url_for('espresso.espresso_setup', saved='Saved.', _anchor='upkeep'))


@bp.route('/espresso/bag_finish', methods=['POST'])
@auth.login_required
def espresso_bag_finish():
    """Finish a bag today, or open a finished one again."""
    finished = None if request.form.get('reopen') else pacific_today()
    with _writing() as cursor:
        cursor.execute('UPDATE espresso_bags SET finished = %s WHERE id = %s', (finished, _id()))
    return redirect(url_for('espresso.espresso_setup', saved='Saved.'))


@bp.route('/espresso/prep', methods=['POST'])
@auth.login_required
def espresso_prep():
    """Add a prep tool or habit, or with an id, say whether it's on the shot
    form, and ticked to start (PREP_STATES). Never deleted: shots keep it."""
    state = parse_choice(request.form.get('state'), 'Use', PREP_STATES, default='sometimes')
    prep_id = _id()
    with _writing() as cursor:
        listed = _rows(cursor, PREP_SQL)
        if state == 'compare' and sum(p['state'] == 'compare' and p['id'] != prep_id for p in listed) > 1:
            raise ValidationError('Two at a time: take one of the others off Compare first')
        if prep_id:
            link = _known(listed, prep_id, 'That prep')['linked']
            cursor.execute('UPDATE espresso_prep SET state = %s WHERE id = %s', (state, prep_id))
            if link and state == 'usual':
                _one_usual(cursor, [p for p in listed if p['linked'] == link and p['id'] != prep_id])
        else:
            name = _text('name', 40, 'Name')
            if name.casefold() in {p['name'].casefold() for p in listed}:
                raise ValidationError(f'{name} is on the list already')
            cursor.execute('INSERT INTO espresso_prep (name, state) VALUES (%s, %s)', (name, state))
    return redirect(url_for('espresso.espresso_setup', saved='Saved.', _anchor='prep'))


def _one_usual(cursor, others):
    """A shot starts on one of the prep that's linked, so only one of them is
    the usual: these others aren't."""
    for p in others:
        if p['state'] == 'usual':
            cursor.execute("UPDATE espresso_prep SET state = 'sometimes' WHERE id = %s", (p['id'],))


@bp.route('/espresso/prep_order', methods=['POST'])
@auth.login_required
def espresso_prep_order():
    """List the prep in this order on the shot form. Any that wasn't sent
    (it's off) goes after, in the order it was in."""
    with _writing() as cursor:
        listed = _rows(cursor, PREP_SQL)
        sent = [_known(listed, parse_int(i, 'Prep', default=0), 'That prep')['id'] for i in request.form.getlist('ids')]
        for place, prep_id in enumerate(dict.fromkeys(sent + [p['id'] for p in listed]), 1):
            cursor.execute('UPDATE espresso_prep SET place = %s WHERE id = %s', (place, prep_id))
    return redirect(url_for('espresso.espresso_setup', saved='Saved.', _anchor='prep'))


@bp.route('/espresso/prep_link', methods=['POST'])
@auth.login_required
def espresso_prep_link():
    """Link two kinds of prep, and any that either is linked to: a shot uses
    one of them and never two. With `unlink`, each is on its own again."""
    with _writing() as cursor:
        if request.form.get('unlink'):
            cursor.execute('UPDATE espresso_prep SET linked = NULL WHERE linked = %s', (_id('unlink'),))
        else:
            listed = _rows(cursor, PREP_SQL)
            two = [_known(listed, _id(k), 'That prep') for k in ('first', 'other')]
            if two[0] is two[1]:
                raise ValidationError('Pick two different ones to link')
            all_of = [p for p in listed if p in two or (p['linked'] and p['linked'] in (two[0]['linked'], two[1]['linked']))]
            link = min(p['id'] for p in all_of)
            for p in all_of:
                cursor.execute('UPDATE espresso_prep SET linked = %s WHERE id = %s', (link, p['id']))
            _one_usual(cursor, [p for p in all_of if p['state'] == 'usual'][1:])
    return redirect(url_for('espresso.espresso_setup', saved='Saved.', _anchor='prep'))


@bp.route('/espresso/profile', methods=['POST'])
@auth.login_required
def espresso_profile():
    """Save what was just programmed into one of the machine's letters as a
    new version of it. The old version goes off."""
    letter = parse_choice(request.form.get('letter'), 'Letter', esp.LETTERS, default='E')
    profile = {'letter': letter, 'label': _text('label', 60, 'Name')}
    for i in esp.STEPS:
        profile[f't{i}'] = parse_float(request.form.get(f't{i}'), f'Step {i} seconds', default=0, min_value=0, max_value=99)
        profile[f'p{i}'] = parse_float(request.form.get(f'p{i}'), f'Step {i} bar', default=0, min_value=0, max_value=15)
    if not any(bar for _seconds, bar in esp.steps_of(profile)):
        raise ValidationError('A profile needs at least one step with seconds and bar')
    with _writing() as cursor:
        taken = [p['version'] for p in _rows(cursor, PROFILES_SQL) if p['letter'] == letter]
        latest = max((int(v[1:]) for v in taken if v[1:].isdigit()), default=0)
        profile.update(version=f'{letter}{latest + 1}', active=1)
        cursor.execute('UPDATE espresso_profiles SET active = 0 WHERE letter = %s', (letter,))
        cursor.execute(f"INSERT INTO espresso_profiles ({', '.join(profile)}) "
                       f"VALUES ({', '.join(['%s'] * len(profile))})", tuple(profile.values()))
    return redirect(url_for('espresso.espresso_setup', saved=f"{profile['version']} saved.", _anchor='profiles'))


@bp.route('/espresso/profile_active', methods=['POST'])
@auth.login_required
def espresso_profile_active():
    """Turn a profile version on (and any other on its letter off), or off."""
    with _writing() as cursor:
        profile = _known(_rows(cursor, PROFILES_SQL), _id(), 'That profile')
        if request.form.get('on'):
            cursor.execute('UPDATE espresso_profiles SET active = 0 WHERE letter = %s', (profile['letter'],))
            cursor.execute('UPDATE espresso_profiles SET active = 1 WHERE id = %s', (profile['id'],))
        else:
            cursor.execute('UPDATE espresso_profiles SET active = 0 WHERE id = %s', (profile['id'],))
    return redirect(url_for('espresso.espresso_setup', saved='Saved.', _anchor='profiles'))
