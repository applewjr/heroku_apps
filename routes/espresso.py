"""Espresso: the shot log and what to set for the next shot.

/espresso          the next shot's settings, and the form that logs it: shots are
                   logged on a phone, while they're pulled
/espresso/history  how taste is going, and what it goes with
/espresso/setup    bags (and the freezer), the grinder, puck prep and pressure profiles,
                   and now and then a profile to try

Every page is behind the admin password (James, 2026-10-11): it's a personal
tool. Shots, bags and profiles are in MySQL (mysql_tables/espresso_log.sql);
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
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal

from flask import Blueprint, redirect, render_template, request, url_for

from extensions import auth, db_cursor, transaction
from functions import espresso as esp
from helpers import (PACIFIC, ValidationError, fit_text, pacific_today, parse_choice, parse_float,
                     parse_int, parse_iso_day)

bp = Blueprint('espresso', __name__)

RECENT_SHOTS = 5
CHART_SHOTS = 60
JAMES = 'James'                       # whose shot it is, unless the form says
SHOWN_MAX = 500                       # espresso_shots.shown's width
NOT_TASTED = 'none'                   # the taste answer for a shot nobody tasted

FORM_NAMES = {'grind': 'Grind', 'dose_g': 'Dose', 'out_g': 'Grams out', 'temp_f': 'Water temp',
              'total_s': 'Total seconds', 'flow_s': 'Flow seconds'}

# A prep tool or habit: on the shot form and ticked to start, on it and not
# ticked, or not on it.
PREP_STATES = ('usual', 'sometimes', 'off')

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

REZEROS_SQL = """
SELECT id, zeroed_at, notes
FROM espresso_rezeros
ORDER BY zeroed_at, id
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
SELECT id, name, state
FROM espresso_prep
ORDER BY id
"""

SHOTS_SQL = """
SELECT s.id, s.pulled_at, s.bag_id, s.profile_id, s.grind, s.grind_era, s.dose_g, s.out_g, s.temp_f
      ,s.total_s, s.flow_s, s.taster, s.taste, s.sour, s.bitter, s.bad, s.prep, s.pick, s.notes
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


def _prep_used(shot):
    """The prep ids a shot used, or None if it wasn't asked."""
    if shot['prep'] is None:
        return None
    return {int(i) for i in shot['prep'].split(',') if i}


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


def _card(pick, last):
    """A pick as the page shows it: its settings, what each was on the bag's
    last shot where that's different, and what to expect."""
    was = {}
    if last:
        was = {k: f'{last[k]:g}' for k, by in esp.CHANGE_WITHIN.items() if abs(last[k] - pick[k]) > by}
        if last['profile_id'] != pick['profile_id']:
            was['profile_id'] = last['version']
    why = ''
    if pick['expect'] is not None:
        near = round(pick['near'])
        why = (f"Expect about {pick['expect']:.1f}. "
               + ('None of your shots were close to this yet.' if near == 0
                  else f"About {near} of your shots {'was' if near == 1 else 'were'} close to this."))
    return {'was': was, 'why': why, 'set': {k: pick[k] for k in esp.SETTINGS}}


@bp.route('/espresso')
@auth.login_required
def espresso_log():
    with db_cursor() as (_conn, cursor):
        bags, profiles, shots = _read(cursor)
        zeroed = _zeroed(cursor)
        prep = _rows(cursor, PREP_SQL)
    edit = next((s for s in shots if str(s['id']) == request.args.get('edit')), None)
    tasters = _tasters(shots)
    who = edit['taster'] if edit else _who(tasters)

    # The prep on the form: the usual ones ticked. A shot being changed shows
    # what it used, and one from before prep was asked doesn't ask now.
    used = _prep_used(edit) if edit else {p['id'] for p in prep if p['state'] == 'usual'}
    prep = [] if used is None else [{**p, 'ticked': p['id'] in used} for p in prep
                                    if p['state'] != 'off' or p['id'] in used]

    # The bag: the one asked for, or the open one last pulled from.
    choices = _open_bags(bags, shots)
    wanted = str(edit['bag_id']) if edit else request.args.get('bag')
    bag = next((b for b in bags if str(b['id']) == wanted and (edit or b['opened'])), choices[0] if choices else None)
    if bag and bag not in choices:
        choices = [bag] + choices

    picks, why, cards = None, None, {}
    if bag and not edit:
        last = next((s for s in reversed(shots) if s['bag_id'] == bag['id']), None)
        picks = esp.suggest(shots, bag, [p['id'] for p in profiles if p['active']], esp.curves_of(profiles), _now(),
                            who, era=esp.grind_era(shots, zeroed))
        if picks:
            why = picks.pop('why')
            cards = {name: _card(pick, last) for name, pick in picks.items()}

    return render_template(
        'espresso.html', bag=bag, bags=choices, edit=edit, cards=cards, why=why, who=who, tasters=tasters,
        same=bool(cards) and cards['next']['set'] == cards['safe']['set'],
        profiles=[p for p in profiles if p['active'] or (edit and p['id'] == edit['profile_id'])],
        values=edit or (cards['next']['set'] if cards else {}),
        form_id=secrets.token_hex(8), limits=esp.FORM_LIMITS, drips_on=esp.DRIPS_ON,
        amounts=esp.AMOUNTS, recent=shots[:-RECENT_SHOTS - 1:-1], total=len(shots), saved=request.args.get('saved'),
        rezeroed=(esp.zeroed_since(shots, zeroed) or [None])[-1], prep=prep, not_tasted=NOT_TASTED)


def _shown():
    """The suggestions the form was shown with ({'who', 'next', 'safe'}, the
    settings of each), as the page sent them; None if it sent none, or none
    that read right. Not worth losing the shot over either way."""
    try:
        sent = json.loads(request.form.get('suggestions') or '{}')
        shown = {name: {k: float(sent[name][k]) for k in esp.SETTINGS} for name in ('next', 'safe')}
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


def _pulled_at():
    value = (request.form.get('pulled_at') or '').strip()
    if not value:
        return _now()
    try:
        pulled_at = datetime.fromisoformat(value)
    except ValueError:
        raise ValidationError('When must be a date and time')
    if pulled_at.tzinfo or pulled_at > _now() + timedelta(minutes=10):
        raise ValidationError("When can't be in the future")
    return pulled_at


@bp.route('/espresso/log', methods=['POST'])
@auth.login_required
def espresso_save():
    """Log a shot, or with an id, change one."""
    shot = {'bag_id': _id('bag_id'), 'profile_id': _id('profile_id'), 'pulled_at': _pulled_at(),
            'taste': _taste(), 'bad': int(bool(request.form.get('bad'))), 'notes': _text('notes', 255),
            **{k: _number(k) for k in ('grind', 'dose_g', 'out_g', 'temp_f')},
            **{k: _number(k, needed=False) for k in ('total_s', 'flow_s')}}
    if shot['total_s'] and shot['flow_s'] and shot['flow_s'] > shot['total_s'] + esp.DRIPS_ON:
        raise ValidationError("Flow seconds can't be that far past total seconds")
    for k in ('sour', 'bitter'):
        amount = parse_choice(request.form.get(k), k.title(), [str(a) for a in esp.AMOUNTS], default=None)
        # Not tasted says nothing of how it tasted, so nothing ticked here
        # before it counts (the page clears these and greys them out).
        shot[k] = None if amount is None or shot['taste'] is None else int(amount)

    shot_id, form_id, saved = _id(), _text('form_id', 16), 'Saved.'
    with _writing() as cursor:
        if not _known(_rows(cursor, BAGS_SQL), shot['bag_id'], 'That bag')['opened']:
            raise ValidationError('That bag is still in the freezer: open it on Setup first')
        _known(_rows(cursor, PROFILES_SQL), shot['profile_id'], 'That profile')
        # Only a form that asked says what prep was used: one that didn't
        # leaves a changed shot's as it was, and a new one's NULL.
        if request.form.get('prep_asked'):
            listed = _rows(cursor, PREP_SQL)
            used = sorted({_known(listed, parse_int(i, 'Prep', default=0), 'That prep')['id']
                           for i in request.form.getlist('prep')})
            shot['prep'] = ','.join(map(str, used))
        tasters = _tasters(_rows(cursor, 'SELECT DISTINCT taster FROM espresso_shots'))
        shot['taster'] = parse_choice(request.form.get('taster'), 'Taster', tasters, default=JAMES)
        if shot_id:
            _known(_rows(cursor, 'SELECT id FROM espresso_shots'), shot_id, 'That shot')
            if not request.form.get('pulled_at'):
                del shot['pulled_at']   # unchanged, not now
            cursor.execute(f"UPDATE espresso_shots SET {', '.join(f'{k} = %s' for k in shot)} WHERE id = %s",
                           (*shot.values(), shot_id))
        elif form_id and _rows(cursor, 'SELECT id FROM espresso_shots WHERE form_id = %s', (form_id,)):
            saved = 'That one was already saved.'   # sent twice, by a double tap or a retry
        else:
            # A re-zero since the last shot, said on Setup or ticked here,
            # starts the grind numbers over. Ticked here, it's kept too, so
            # Setup lists it.
            eras, zeroed = _rows(cursor, ERAS_SQL), _zeroed(cursor)
            era = esp.grind_era(eras, zeroed, at=shot['pulled_at'])
            if request.form.get('rezeroed') and not esp.zeroed_since(eras, zeroed, at=shot['pulled_at']):
                era += 1
                cursor.execute('INSERT INTO espresso_rezeros (zeroed_at) VALUES (%s)', (shot['pulled_at'],))
            # What it was shown is kept, so whether it followed a suggestion
            # can be worked out again if esp.followed's rule changes.
            shown = _shown()
            kept = json.dumps(shown, separators=(',', ':')) if shown else None
            shot.update(grind_era=era, pick=_picked(shot, shown),
                        shown=kept if kept and len(kept) <= SHOWN_MAX else None, form_id=form_id or None)
            cursor.execute(f"INSERT INTO espresso_shots ({', '.join(shot)}) "
                           f"VALUES ({', '.join(['%s'] * len(shot))})", tuple(shot.values()))
    # A changed shot may be from a bag long finished: back to the one in use.
    return redirect(url_for('espresso.espresso_log', bag=None if shot_id else shot['bag_id'], saved=saved))


@bp.route('/espresso/delete', methods=['POST'])
@auth.login_required
def espresso_delete():
    with _writing() as cursor:
        cursor.execute('DELETE FROM espresso_shots WHERE id = %s', (_id(),))
    return redirect(url_for('espresso.espresso_log', saved='Deleted.'))


##### /espresso/history #####

# The charts' drawing area, in SVG units: about a phone's width, so text
# keeps its size there.
CHART = {'width': 360, 'height': 220, 'left': 28, 'right': 352, 'top': 10, 'bottom': 192}

# The Best coffee tables show this many rows until Show all.
BEST_SHOWN = 10
# A row on fewer scored shots than this is greyed: the same settings on the
# same bag move taste by about 1.2 points, so a few shots can be luck.
FEW_SHOTS = 5


def _scale(low, high, start, end):
    return lambda v: round(start + (v - low) / ((high - low) or 1) * (end - start), 1)


def _shot_line(shot):
    """A shot in a few words, for a chart's tooltip."""
    return (f"{shot['pulled_at']:%b} {shot['pulled_at'].day}, {shot['pulled_at'].year}: "
            f"taste {shot['taste']:g}, {shot['title']}, "
            f"grind {shot['grind']:g}, {shot['dose_g']:g} to {shot['out_g']:g} g, "
            f"{shot['temp_f']:g}\N{DEGREE SIGN}, {shot['version']}")


def _taste_chart(shots):
    """Taste shot by shot, with the average of the last ten."""
    good = esp.scored(shots)
    average = esp.running([s['taste'] for s in good])
    good, average = good[-CHART_SHOTS:], average[-CHART_SHOTS:]
    if not good:
        return None
    x = _scale(0, len(good) - 1, CHART['left'] + 6, CHART['right'] - 6)
    y = _scale(1, 10, CHART['bottom'], CHART['top'])
    ends = [(i, good[i]['pulled_at']) for i in sorted({0, len(good) - 1})]
    return {'dots': [{'x': x(i), 'y': y(s['taste']), 'picked': bool(s['pick']), 'tip': _shot_line(s)}
                     for i, s in enumerate(good)],
            'line': ' '.join(f'{x(i)},{y(a)}' for i, a in enumerate(average)),
            'ys': [(y(v), v) for v in (2, 4, 6, 8, 10)],
            'xs': [(x(i), f'{day:%b} {day.year}') for i, day in ends]}


def _knob_chart(shots, knob):
    """Taste, above or below the bag's average, against a knob."""
    points, bands = esp.against(shots, knob)
    if not points:
        return None
    low, high = min(p[0] for p in points), max(p[0] for p in points)
    reach = max(2, max(abs(p[1]) for p in points))
    x = _scale(low, high, CHART['left'] + 8, CHART['right'] - 8)
    y = _scale(-reach, reach, CHART['bottom'], CHART['top'])
    return {'dots': [{'x': x(v), 'y': y(t), 'tip': _shot_line(s)} for v, t, s in points],
            'bands': [{'x': x(v), 'y': y(t), 'tip': f'{v:.1f}: {t:+.1f} over {n} shots'} for v, t, n in bands],
            'line': ' '.join(f'{x(v)},{y(t)}' for v, t, _n in bands),
            'ys': [(y(v), f'{v:+d}' if v else '0') for v in range(-int(reach), int(reach) + 1, 2 if reach >= 4 else 1)],
            'xs': [(x(v), f'{v:.1f}') for v in ((low, (low + high) / 2, high) if high > low else (low,))]}


def _best(shots, bags, key):
    """One Best coffee table, the best average first: each row {'n' (scored
    shots), 'average', 'best', 'bags' (how many), 'newest' (the newest of
    them, which names the row and gives its roast and when last opened)}.
    James asked for roasters and coffees as well as bags, to see which are
    worth buying again (2026-12-15)."""
    ids = esp.bags_of(shots, key)
    rows = []
    for k, n, average, best in esp.averages(shots, key):
        newest = max((bags[i] for i in ids[k]), key=lambda b: (b['opened'] or date.min, b['id']))
        rows.append({'n': n, 'average': average, 'best': best, 'bags': len(ids[k]), 'newest': newest})
    return rows


@bp.route('/espresso/history')
@auth.login_required
def espresso_history():
    knob = parse_choice(request.args.get('knob'), 'knob', esp.PLOTS, default='grind')
    with db_cursor() as (_conn, cursor):
        bags, profiles, shots = _read(cursor)
    tasters = _tasters(shots)
    who = _who(tasters)
    shots = [s for s in shots if s['taster'] == who]
    titles = {b['id']: b for b in bags}
    labels = {p['id']: f"{p['version']} {p['label']}" for p in profiles}
    by_bag = [(titles[b], *row) for b, *row in esp.averages(shots, lambda s: s['bag_id'])]
    return render_template(
        'espresso_history.html', chart=CHART, summary=esp.summary(shots), shots=shots[::-1],
        taste=_taste_chart(shots), against=_knob_chart(shots, knob), knob=knob, plots=esp.PLOTS,
        chart_shots=CHART_SHOTS, who=who, tasters=tasters,
        by_bag=by_bag, roasted=any(b['lost'] or b['developed'] for b, *_ in by_bag),
        # A roaster is the same whatever its case, like a bean (_bean).
        by_roaster=_best(shots, titles, lambda s: s['roaster'].lower()),
        by_coffee=_best(shots, titles, lambda s: s['bean']),
        best_shown=BEST_SHOWN, few_shots=FEW_SHOTS,
        by_profile=[(labels[p], *row) for p, *row in esp.averages(shots, lambda s: s['profile_id'])])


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
        zeroed = _zeroed(cursor)
        prep = _rows(cursor, PREP_SQL)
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
    return render_template(
        'espresso_setup.html', bags=bags, edit=edit or opening, opening=opening, beans=list(beans.values()),
        profiles=profiles, to_try=_to_try(shots, profiles), fair_try=esp.FAIR_TRY, roasts=esp.ROASTS,
        letters=esp.LETTERS, steps=esp.STEPS, today=pacific_today(),
        saved=request.args.get('saved'), last_zeroed=zeroed[-1] if zeroed else None,
        rezero_pending=bool(esp.zeroed_since(shots, zeroed)), prep=prep, said=said, widths=BAG_SAYS)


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
        if new:
            cursor.execute(f"INSERT INTO espresso_bags ({', '.join(bag)}) "
                           f"VALUES ({', '.join(['%s'] * len(bag))})", tuple(bag.values()))
            bag_id = cursor.lastrowid
        else:
            _known(_rows(cursor, BAGS_SQL), bag_id, 'That bag')
            cursor.execute(f"UPDATE espresso_bags SET {', '.join(f'{k} = %s' for k in bag)} WHERE id = %s",
                           (*bag.values(), bag_id))
        # The bags it takes over from, once it's open.
        if bag['opened'] and (new or opening):
            for done in request.form.getlist('finish'):
                cursor.execute('UPDATE espresso_bags SET finished = %s WHERE id = %s AND id <> %s AND finished IS NULL',
                               (bag['opened'], parse_int(done, 'finish', default=0), bag_id))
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


@bp.route('/espresso/rezero', methods=['POST'])
@auth.login_required
def espresso_rezero():
    """The grinder was re-zeroed just now, so the next shot starts its grind
    numbers over. With `undo`, it wasn't after all: only while no shot has
    been logged since, since a shot's era is set when it's saved."""
    with _writing() as cursor:
        eras, rows = _rows(cursor, ERAS_SQL), _rows(cursor, REZEROS_SQL)
        pending = esp.zeroed_since(eras, [row['zeroed_at'] for row in rows])
        if request.form.get('undo'):
            ids = [row['id'] for row in rows if row['zeroed_at'] in pending]
            if ids:
                cursor.execute(f"DELETE FROM espresso_rezeros WHERE id IN ({', '.join(['%s'] * len(ids))})", ids)
            saved = 'Undone.' if ids else 'A shot has been logged since, so it stays.'
        elif pending:
            saved = 'Already noted.'   # a second tap
        else:
            # It only counts if it's after the latest shot (esp.zeroed_since),
            # and a shot's time can be typed up to 10 minutes ahead.
            now = _now()
            if eras and eras[-1]['pulled_at'] >= now:
                raise ValidationError(f"The latest shot is logged at {eras[-1]['pulled_at']:%H:%M:%S}, not before now: "
                                      'try again after that, or change its time')
            cursor.execute('INSERT INTO espresso_rezeros (zeroed_at, notes) VALUES (%s, %s)',
                           (now, _text('notes', 255)))
            saved = 'Noted: the next shot starts the grind numbers over.'
    return redirect(url_for('espresso.espresso_setup', saved=saved, _anchor='grinder'))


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
        if prep_id:
            _known(listed, prep_id, 'That prep')
            cursor.execute('UPDATE espresso_prep SET state = %s WHERE id = %s', (state, prep_id))
        else:
            name = _text('name', 40, 'Name')
            if name.casefold() in {p['name'].casefold() for p in listed}:
                raise ValidationError(f'{name} is on the list already')
            cursor.execute('INSERT INTO espresso_prep (name, state) VALUES (%s, %s)', (name, state))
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
    return redirect(url_for('espresso.espresso_setup', saved=f"{profile['version']} saved."))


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
    return redirect(url_for('espresso.espresso_setup', saved='Saved.'))
