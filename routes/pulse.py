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

from extensions import from_another_site, limiter, login_mark, real_site, try_login
from functions import pulse_calendar, pulse_ops
from functions.pulse_store import alert, store
from helpers import PACIFIC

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
    plain = ('icon.svg', 'icon-180.png', 'manifest.webmanifest')
    return [f'/static/pulse/{name}?v={VERSION}' for name in versioned] + [f'/static/pulse/{name}' for name in plain]

##### signing in #####

# Pulse has its own sign-in, with the admin login and its lockout. The cookie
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

OPS_BYTES = 1024 * 1024                 # Notes alone can be bigger than the site's 64 KB
RESTORE_BYTES = 16 * 1024 * 1024
OPS_A_REQUEST = 200


def _serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='pulse-in',
                                  signer_kwargs={'digest_method': hashlib.sha256})


def _signed_in():
    """This request's sign-in, {'mine', 'out', 'at'}, or None. `out` is how
    often "Sign out everywhere" had been used by then."""
    try:
        got, at = _serializer().loads(request.cookies.get(COOKIE, ''), max_age=MINE_SECONDS, return_timestamp=True)
    except BadData:
        return None
    if not isinstance(got, dict) or got.get('login') != login_mark():
        return None
    age = (datetime.now(timezone.utc) - at).total_seconds()
    if not got.get('mine') and age > GUEST_SECONDS:
        return None
    return {'mine': bool(got.get('mine')), 'out': got.get('out'), 'age': age}


def _set_cookie(response, mine, out):
    response.set_cookie(COOKIE, _serializer().dumps({'login': login_mark(), 'mine': mine, 'out': out}),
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
    who, out = _signed_in(), store().head().out
    if who is None or who['out'] != out:
        # With the count, a device can tell "Sign out everywhere" (it erases
        # its copy) from a sign-in that only ran out (it keeps it).
        return jsonify(error='signed out', out=out), 401
    g.pulse = who
    return None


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
        _set_cookie(response, True, who['out'])
    return response


@bp.route('/pulse')
def page():
    who = _signed_in()
    try:
        out = store().head().out
    except Exception:
        # The database is down. The page itself holds no list: it draws the
        # device's own copy, and every call it makes is checked again.
        out = who['out'] if who else 0
    if who is None or who['out'] != out:
        return render_template('pulse_signin.html', version=VERSION, out=out)
    g.pulse = who
    response = make_response(render_template('pulse.html', version=VERSION, out=out, mine=who['mine'],
                                             practice=not real_site(), offline=OFFLINE))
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


@bp.route('/pulse/signin', methods=['POST'])
@limiter.limit(SIGN_IN_LIMITS)
@_guarded
def sign_in():
    data = _body(4096) or {}
    name, password = data.get('username'), data.get('password')
    if not (isinstance(name, str) and isinstance(password, str) and try_login(name, password)):
        return jsonify(error='wrong'), 401
    out = store().head().out
    response = jsonify(out=out)
    _set_cookie(response, data.get('mine') is True, out)
    return response


@bp.route('/pulse/signout', methods=['POST'])
@limiter.limit(SIGN_IN_LIMITS)
@_guarded
def sign_out():
    data = _body(4096) or {}
    out = store().sign_out_everywhere() if data.get('everywhere') is True else g.pulse['out']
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
    """Settings, Checked off lately."""
    return jsonify(lines=store().checked_off())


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
