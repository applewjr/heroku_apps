"""Pulse (/pulse): James's own task list, on the PC and as an app on the
phone. This file has the page, its sign-in and the calls its scripts make.

    functions/pulse_store.py   the list in MySQL
    functions/pulse_ops.py     what each change does to the list
    functions/pulse_repeats.py fills the days from the repeats in Settings
    functions/pulse_calendar.py reads Google Calendar into the list
    static/pulse/              the page itself: sync.js keeps every change on
                               the device until the server has it, list.js is
                               the list, view.js draws it, sw.js keeps the page
                               on the device so it opens without signal

The repo is public, so nothing James writes in Pulse may show up in code,
tests or a log line: a failure is logged by its type and place only.
"""

import functools
import hashlib
import json
import mimetypes
import time
from datetime import datetime, timezone
from pathlib import Path

from flask import Blueprint, current_app, g, jsonify, make_response, render_template, request
from itsdangerous import BadData, URLSafeTimedSerializer
from werkzeug.exceptions import HTTPException

import config
from extensions import count_wrong_login, from_another_site, limiter, login_mark, real_site, try_login
from functions import pulse_calendar, pulse_code, pulse_ops
from functions.pulse_store import alert, store
from helpers import PACIFIC
from monitoring import alerts

bp = Blueprint('pulse', __name__)

# Windows can have a .js down as plain text, which a browser won't run.
mimetypes.add_type('text/javascript', '.js')
mimetypes.add_type('application/manifest+json', '.webmanifest')

##### the page's version #####

_ROOT = Path(__file__).resolve().parent.parent
_FILES = sorted([*_ROOT.glob('static/pulse/*'), *_ROOT.glob('templates/pulse*.html'),
                 _ROOT / 'templates' / '_pulse_head.html'])
# Every answer carries it. The page stays open for days, so when this changes
# it loads itself again, once nothing is being typed or waiting to be saved.
VERSION = hashlib.sha256(b'\0'.join(f.read_bytes() for f in _FILES)).hexdigest()[:12]

##### opening without signal #####

# False takes it all back: each device drops its stored copy the next time it
# opens Pulse with signal, and goes back to plain pages. For when the stored
# copy itself is the thing that's broken.
OFFLINE = True
_WORKER = (_ROOT / 'static' / 'pulse' / 'sw.js').read_text(encoding='utf-8')
_WORKER_GONE = """self.addEventListener("install", function () { self.skipWaiting(); });
self.addEventListener("activate", function (e) {
  e.waitUntil(caches.keys().then(function (names) {
    return Promise.all(names.filter(function (n) { return n.indexOf("pulse-") === 0; }).map(function (n) { return caches.delete(n); }));
  }).then(function () { return self.registration.unregister(); }));
});
"""


def _page_files():
    """What the page needs beside itself, at the addresses it asks for them."""
    versioned = ('pulse.css', 'sync.js', 'list.js', 'signin.js', 'view.js', 'crystal.js', 'settings.js')
    plain = ('icon-gem.svg', 'icon-gem-white-180.png', 'manifest.webmanifest')
    return [f'/static/pulse/{name}?v={VERSION}' for name in versioned] + [f'/static/pulse/{name}' for name in plain]

##### signing in #####

# Pulse has its own sign-in, with the admin login and its lockout, and a code
# from an authenticator app (functions/pulse_code.py). The cookie
# opens Pulse and nothing else, so a lost phone can't get into the rest of
# admin, and the admin cookie doesn't open Pulse.
COOKIE = 'pulse_in'
MINE_SECONDS = 60 * 24 * 60 * 60        # "This is my device"
GUEST_SECONDS = 24 * 60 * 60            # any other: gone when the browser closes, and after a day at most
RENEW_SECONDS = 24 * 60 * 60

STATE_LIMITS = "60 per minute"
OPS_LIMITS = "120 per minute"
SIGN_IN_LIMITS = "10 per minute"
FILE_LIMITS = "10 per minute"
SIGNED_OUT_LIMITS = "30 per minute"     # a page that hears it's signed out stops asking

OPS_BYTES = 1024 * 1024                 # Notes alone can be bigger than the site's 64 KB
RESTORE_BYTES = 16 * 1024 * 1024       # a real one is about 1 MB, but 15,000 long lines came to 9
OPS_A_REQUEST = 200


def _serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='pulse-in',
                                  signer_kwargs={'digest_method': hashlib.sha256})


def _signed_in():
    """This request's sign-in, {'mine', 'out', 'id', 'numbered', 'age'}, or
    None. `out` is how often "Sign out everywhere" had been used by then, and
    `id` its number in pulse_store's sign_ins(). _still_in() has to agree.

    A cookie from before they had numbers (numbered: False) gets one made from
    itself, which it keeps when it's renewed. So signing out ends that cookie
    along with the renewed one."""
    cookie = request.cookies.get(COOKIE, '')
    try:
        got, at = _serializer().loads(cookie, max_age=MINE_SECONDS, return_timestamp=True)
    except BadData:
        return None
    if not isinstance(got, dict) or got.get('login') != login_mark():
        return None
    age = (datetime.now(timezone.utc) - at).total_seconds()
    if not got.get('mine') and age > GUEST_SECONDS:
        return None
    # Without the signature: the same one can be written in more than one way.
    id = got.get('id') or hashlib.sha256(cookie.rpartition('.')[0].encode()).hexdigest()[:24]
    return {'mine': bool(got.get('mine')), 'out': got.get('out'), 'id': id, 'numbered': bool(got.get('id')), 'age': age}


def _still_in(who):
    """Has nobody signed this one out, there or everywhere?"""
    return (who is not None and who['out'] == store().head().out
            and store().is_signed_in(who['id'], who['numbered']))


def _set_cookie(response, mine, out, id):
    response.set_cookie(COOKIE, _serializer().dumps({'login': login_mark(), 'mine': mine, 'out': out, 'id': id}),
                        max_age=MINE_SECONDS if mine else None, path='/pulse',
                        secure=True, httponly=True, samesite='Lax')     # Lax: a link in an email has to work


@bp.before_request
def check_request():
    if request.method == 'POST':
        # Only Pulse's own scripts send this header, and another site's page can't add it.
        if from_another_site() or 'X-Pulse' not in request.headers:
            return jsonify(error='not from Pulse'), 403
    # offline_worker: nothing in it but file names, and a signed-out device
    # has to be able to get the version that removes it.
    if request.endpoint in ('pulse.page', 'pulse.sign_in', 'pulse.offline_worker'):
        return None
    return _need_sign_in()


def _guarded(view):
    """A failure answers 503, which the page takes for "try again", and is
    logged without its message: a database error can quote a line's text."""
    @functools.wraps(view)
    def run(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except HTTPException:
            raise
        except Exception as e:
            alert('pulse_failed', e)
            return jsonify(error='server'), 503
    return run


@_guarded
def _need_sign_in():
    who = _signed_in()
    if not _still_in(who):
        return _signed_out()
    g.pulse = who
    return None


@limiter.shared_limit(SIGNED_OUT_LIMITS, scope='pulse_out')       # one budget, whatever is asked for
def _signed_out():
    """With the count, a device can tell "Sign out everywhere" (it erases its
    copy) from a sign-in that only ran out (it keeps it). Limited here, since
    the limits of what was asked for only count once somebody is signed in."""
    return jsonify(error='signed out', out=store().head().out), 401


@bp.after_request
def headers(response):
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['Content-Security-Policy'] = (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
        "manifest-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    response.headers['X-Pulse-Version'] = VERSION
    response.headers['X-Pulse-Now'] = str(int(time.time() * 1000))
    who = g.get('pulse')
    if who:     # what the page says next to Saved, '' when all is well
        response.headers['X-Pulse-Cal'] = pulse_calendar.trouble(store())
    # Renewed only by a call the page makes holding the lock that signing out
    # takes. Any other answer could land after it and sign the device back in.
    if (who and who['mine'] and who['age'] > RENEW_SECONDS
            and request.endpoint in ('pulse.state', 'pulse.ops') and 'X-Pulse-Leaving' not in request.headers):
        _renew(response, who)
    return response


def _renew(response, who):
    try:
        id = store().sign_in(MINE_SECONDS, who['id'], who['numbered'])
    except Exception as e:      # the one it has is still good, and the next call tries again
        alert('pulse_failed', e)
        return
    if id is not None:
        _set_cookie(response, True, who['out'], id)


@bp.after_app_request
def say_which_version(response):
    """sw.js only keeps scripts that are its own version's. An address that
    names another version gets what this one has, which nothing may keep: during
    a deploy that would be an old script under the new one's address."""
    if request.endpoint == 'static' and (request.view_args or {}).get('filename', '').startswith('pulse/'):
        response.headers['X-Pulse-Version'] = VERSION
        if request.args.get('v', VERSION) != VERSION:
            response.headers['Cache-Control'] = 'no-store'
    return response


@bp.route('/pulse')
def page():
    who = _signed_in()
    try:
        out, still = store().head().out, _still_in(who)
    except Exception:
        # The database is down. The page itself holds no list: it draws the
        # device's own copy, and every call it makes is checked again.
        out, still = who['out'] if who else 0, who is not None
    if not still:
        return render_template('pulse_signin.html', version=VERSION, out=out, code=_asks_code())
    g.pulse = who
    response = make_response(render_template('pulse.html', version=VERSION, out=out, mine=who['mine'],
                                             practice=not real_site(), offline=OFFLINE, code=_asks_code()))
    if who['mine']:     # the only answer sw.js keeps: never the sign-in form, nor another device's page
        response.headers['X-Pulse-Page'] = '1'
    return response


@bp.route('/pulse/sw.js')
def offline_worker():
    """static/pulse/sw.js, told this version and its files. A service worker
    has to be served from where it works: from /static it couldn't."""
    if OFFLINE:
        source = f'var VERSION = {json.dumps(VERSION)}, FILES = {json.dumps(_page_files())};\n{_WORKER}'
    else:
        source = _WORKER_GONE
    response = current_app.response_class(source, mimetype='text/javascript')
    response.headers['Service-Worker-Allowed'] = '/pulse'       # or it would cover /pulse/... and miss /pulse
    return response


def _body(most):
    request.max_content_length = most
    try:
        data = request.get_json(silent=True)
    except RecursionError:      # nested too deep to parse
        data = None
    return data if isinstance(data, dict) else None


def _asks_code():
    """Does signing in take a code from James's authenticator app as well? For
    the real list always. Staging and a local run have the practice list, and
    ask only when they are given a key, to try it out."""
    return real_site() or bool(config.PULSE_CODE_KEY)


def _code_is_right(code):
    """After the right password only, so a wrong code is worth an alert:
    somebody has the password."""
    key = pulse_code.read_key(config.PULSE_CODE_KEY)
    if key is None:             # not a wrong try, and never a way in without a code
        alerts.alert_throttled('pulse_code', why='PULSE_CODE_KEY is missing or is not a key, so nobody can sign in')
        return False
    step = pulse_code.step_of(key, code, time.time()) if isinstance(code, str) else None
    if step is not None and store().use_code(step):
        return True
    count_wrong_login()
    alerts.alert_throttled('pulse_code', why='the right password with a ' + ('wrong code' if step is None else 'code that was used before'))
    return False


@bp.route('/pulse/signin', methods=['POST'])
@limiter.limit(SIGN_IN_LIMITS)
@_guarded
def sign_in():
    data = _body(4096) or {}
    name, password = data.get('username'), data.get('password')
    # The same answer whichever was wrong: a guesser isn't told that he has the password.
    if not (isinstance(name, str) and isinstance(password, str) and try_login(name, password)
            and (not _asks_code() or _code_is_right(data.get('code')))):
        return jsonify(error='wrong'), 401
    out, mine = store().head().out, data.get('mine') is True
    response = jsonify(out=out)
    _set_cookie(response, mine, out, store().sign_in(MINE_SECONDS if mine else GUEST_SECONDS))
    return response


@bp.route('/pulse/signout', methods=['POST'])
@limiter.limit(SIGN_IN_LIMITS)
@_guarded
def sign_out():
    data, out = _body(4096) or {}, g.pulse['out']
    if data.get('everywhere') is True:
        out = store().sign_out_everywhere()
    else:                       # a copy of the cookie stops working too
        store().sign_out(g.pulse['id'], MINE_SECONDS)
    g.pulse = None
    response = jsonify(out=out)
    response.delete_cookie(COOKIE, path='/pulse', secure=True, httponly=True, samesite='Lax')
    return response


##### the list #####

@bp.route('/pulse/state')
@limiter.limit(STATE_LIMITS)
@_guarded
def state():
    """Anything new since change `since`? 204 when not, mostly from memory."""
    now = datetime.now(timezone.utc)
    pulse_calendar.poke(store(), now)       # reads Google on the side, when that's due
    since = request.args.get('since', 0, type=int)
    found = store().state(since, request.args.get('list', ''), now)
    return ('', 204) if found is None else jsonify(found)


@bp.route('/pulse/ops', methods=['POST'])
@limiter.limit(OPS_LIMITS)
@_guarded
def ops():
    """Save a batch of changes. An empty one is a test: it goes through the
    lock and the database like any other."""
    data = _body(OPS_BYTES) or {}
    changes, since, list_id = data.get('ops'), data.get('since'), data.get('list')
    if not (isinstance(changes, list) and len(changes) <= OPS_A_REQUEST and type(since) is int
            and isinstance(list_id, str) and all(_is_change(op) for op in changes)):
        return jsonify(error='bad request'), 400
    return jsonify(store().save(changes, since, list_id, datetime.now(timezone.utc)))


def _is_change(op):
    return (isinstance(op, dict) and isinstance(op.get('kind'), str)
            and all(isinstance(op.get(k), str) and pulse_ops.ID.fullmatch(op[k]) for k in ('id', 'by')))


@bp.route('/pulse/checked')
@limiter.limit(FILE_LIMITS)
@_guarded
def checked():
    """Settings, Checked off and deleted lately."""
    return jsonify(lines=store().closed_lately())


@bp.route('/pulse/notes')
@limiter.limit(STATE_LIMITS)
@_guarded
def earlier_notes():
    """Settings, Earlier Notes: the list of them, or the words of one."""
    before = request.args.get('before', type=int)
    return jsonify(versions=store().earlier_notes()) if before is None else jsonify(text=store().notes_before(before))


@bp.route('/pulse/calendar')
@limiter.limit(FILE_LIMITS)
@_guarded
def calendar():
    """Settings, Google Calendar."""
    return jsonify(pulse_calendar.status(store()))


@bp.route('/pulse/download')
@limiter.limit(FILE_LIMITS)
@_guarded
def download():
    response = jsonify(store().everything())
    name = 'pulse' if real_site() else 'pulse-practice'
    stamp = datetime.now(PACIFIC).strftime('%Y-%m-%d-%H%M')
    response.headers['Content-Disposition'] = f'attachment; filename="{name}-{stamp}.json"'
    return response


@bp.route('/pulse/restore', methods=['POST'])
@limiter.limit(FILE_LIMITS)
@_guarded
def restore():
    try:
        answer = store().restore(_body(RESTORE_BYTES), datetime.now(timezone.utc))
        pulse_calendar.again(store())
        return jsonify(answer)
    except pulse_ops.Refused as why:
        return jsonify(error=str(why)), 400
