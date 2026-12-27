"""Front page, static games, the about and privacy pages, feedback, SEO
files, redirects, and catch-all."""

import hashlib
import os
import threading
import time
from datetime import timedelta

from flask import Blueprint, current_app, redirect, render_template, request, send_from_directory, url_for
from werkzeug.exceptions import HTTPException

import admin_pages
import site_pages
from data import etl_dash_queries
from extensions import (FEEDBACK_POST_LIMITS, INTERACTIVE_LIMITS, JS_ERROR_LIMITS, NOT_FOUND_LIMITS, auth, db_cursor,
                        from_another_site, limiter, log_page_visit, pst_now_str, visitor_key)
from helpers import (FEEDBACK_BODY_MAX, FEEDBACK_HEADER_MAX, FEEDBACK_REFERRER_MAX, NOT_A_PERSON, bot_reason,
                     browser_label, feedback_flooded, fit_text, issue_form_token, log_dropped, pacific_today)
from monitoring import alerts
from routes.dashboards import etl_round_name

# Namespaces the signature, so a token minted for this form cannot be replayed
# into another form that later uses the same mechanism.
FEEDBACK_TOKEN_SALT = 'feedback-form'

bp = Blueprint('misc', __name__)


@bp.route("/")
def run_index():
    if request.method == 'GET':
        # With visitor_hash, the people who landed here, against the solver
        # visits that name this page as their referrer. No view reads it yet:
        # the solver views list their own pages, and site_idle leaves it out
        # (datasets/health_checks.yaml).
        log_page_visit('index.html')
    by_path = {page.path: page for page in site_pages.all_pages()}
    return render_template("index.html", popular=[by_path[path] for path in popular_paths() if path in by_path],
                           chip_titles=site_pages.chip_titles())


##### popular solvers #####

# A first-time visitor's home page offers the solvers the most people opened
# over the last week, in the row a returning visitor's own recent pages fill
# instead (the page's script swaps them in). The page never waits on MySQL: a
# stale memo starts one read in the background and the page shows what the
# memo has, so after a restart the row is empty until that read lands (0.44 s
# on prod, 2026-12-18). A failed read keeps the last list.
POPULAR_SHOWN = 4
POPULAR_DAYS = 7
POPULAR_CACHE_SECONDS = 3 * 3600
POPULAR_RETRY_SECONDS = 600
# People a day per solver page, added up over the days: visitor_hash lasts a
# day. Same pages (dash_pages) and filters as vw_prod_solver_use_7d.
POPULAR_SQL = """
SELECT d.url_segment, COUNT(DISTINCT v.visitor_hash) AS people
FROM app_visits AS v
INNER JOIN dash_pages AS d ON d.page_name = v.page_name
WHERE v.submit_time >= %s
    AND d.kind = 'solver'
    AND v.visitor_hash IS NOT NULL
    AND v.user_agent <> 'jj-healthcheck'
    AND v.referrer NOT LIKE '%%127.0.0.1:5000%%'
    AND v.referrer NOT LIKE '%%apple-apps-staging%%'
    AND NOT (LOWER(v.user_agent) REGEXP
        'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|preview|monitor|lighthouse')
GROUP BY d.url_segment
ORDER BY people DESC, d.url_segment
LIMIT 10
"""
_popular = {'paths': [], 'expires': 0.0, 'reading': False}
_popular_lock = threading.Lock()


def _spawn(target):
    """Run target off the request. Tests swap this out."""
    threading.Thread(target=target, name='home-popular', daemon=True).start()


def _read_popular():
    """Read the most-opened solvers into the memo. Never raises."""
    solvers = {page.path for page in site_pages.all_pages() if page.kind == 'solver'}
    try:
        with db_cursor() as (_, cursor):
            cursor.execute(POPULAR_SQL, (pacific_today() - timedelta(days=POPULAR_DAYS),))
            rows = cursor.fetchall()
        paths = [f'/{segment}' for segment, _people in rows if f'/{segment}' in solvers][:POPULAR_SHOWN]
    except Exception as e:
        alerts.alert_throttled('home_popular_read_failed', exc=type(e).__name__, msg=e)
        paths = None
    with _popular_lock:
        if paths is not None:
            _popular['paths'] = paths
        _popular['expires'] = time.monotonic() + (POPULAR_RETRY_SECONDS if paths is None else POPULAR_CACHE_SECONDS)
        _popular['reading'] = False


def popular_paths():
    """The most-opened solvers' paths, most first, from the memo (maybe none
    yet). Going stale starts one read in the background."""
    with _popular_lock:
        start = time.monotonic() >= _popular['expires'] and not _popular['reading']
        if start:
            _popular['reading'] = True
        paths = list(_popular['paths'])
    if start:
        try:
            _spawn(_read_popular)
        except Exception as e:   # no thread to be had: try again later
            alerts.alert_throttled('home_popular_read_failed', exc=type(e).__name__, msg=e)
            with _popular_lock:
                _popular['expires'] = time.monotonic() + POPULAR_RETRY_SECONDS
                _popular['reading'] = False
    return paths


HUB_LAYOUT = 'hub_layout'
ADMIN_SETTING_SQL = "SELECT value FROM admin_settings WHERE name = %s"
ADMIN_SETTING_UPSERT = """
INSERT INTO admin_settings (name, value, updated_at) VALUES (%s, %s, %s) AS new
ON DUPLICATE KEY UPDATE value = new.value, updated_at = new.updated_at
"""


def _etl_rounds():
    """[(round, its name, its panels)] for the ETL dashboard's sheets."""
    rounds = {}
    for name, details in etl_dash_queries.items():
        if 'round' in details:
            rounds.setdefault(details['round'], []).append(details.get('label') or name)
    return [(r, etl_round_name(r), panels) for r, panels in sorted(rounds.items())]


def _saved_outline():
    """James's hub outline ('' if he hasn't saved one), or None if it can't
    be read (the hub then shows the built-in layout)."""
    try:
        with db_cursor() as (_conn, cursor):
            cursor.execute(ADMIN_SETTING_SQL, (HUB_LAYOUT,))
            row = cursor.fetchone()
    except Exception as e:
        alerts.alert_throttled('admin_layout_read_failed', exc=type(e).__name__, msg=e)
        return None
    return (row[0] or '') if row else ''


def _hub(typed=None, error=None):
    etl_rounds = _etl_rounds()
    known = admin_pages.cards(etl_rounds)
    saved = _saved_outline()
    groups = admin_pages.layout(saved or admin_pages.default_outline(etl_rounds), known)
    outline = typed if typed is not None else admin_pages.outline_text(groups, known)
    return render_template('jj_admin.html', groups=groups, cards=known, outline=outline,
                           read_failed=saved is None, layout_error=error,
                           layout_saved=request.args.get('saved') == '1')


@bp.route('/jj_admin')
@auth.login_required
def jj_admin():
    """Every password-protected page, on one page. They share its password,
    so the browser doesn't ask again on the way through. Laid out by James's
    outline (admin_pages.py); a test fails if a protected page isn't linked
    here."""
    return _hub()


@bp.route('/jj_admin/layout', methods=['POST'])
@auth.login_required
def jj_admin_layout():
    """Save James's outline of the hub. An empty box goes back to the
    built-in layout. A bad line saves nothing and shows the box again, as
    typed, with what's wrong."""
    text = request.form.get('outline', '').strip()
    known = admin_pages.cards(_etl_rounds())
    try:
        admin_pages.parse_outline(text, known, strict=True)
    except admin_pages.OutlineError as e:
        return _hub(typed=text, error=str(e)), 400
    try:
        with db_cursor() as (conn, cursor):
            cursor.execute(ADMIN_SETTING_UPSERT, (HUB_LAYOUT, text, pst_now_str()))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('admin_layout_save_failed', exc=type(e).__name__, msg=e)
        return _hub(typed=text, error="The database didn't answer, so nothing was saved. Try again in a minute."), 503
    return redirect(url_for('misc.jj_admin', saved=1))


@bp.route('/dogs')
def dogs():
    log_page_visit('dog_count.html')
    return render_template('dog_count.html')


@bp.route("/hex")
def hex_game_redirect():
    return redirect("/umbra", code=301)


# The games that run in the page alone, by the name their page script sends,
# and the page name they log under in app_visits: each page load is a visit
# row, and its first move a '<page> (play)' row (POST /game-play, sent by
# templates/_game_play.html), the way a solver's first solve is a '(solve)'
# row. The /etl_dash Games sheet counts them (vw_prod_games_today and the
# views beside it).
GAME_PAGES = {'umbra': 'umbra.html', 'tilt_connect4': 'tilt_connect4.html',
              'kintsugi': 'kintsugi.html', 'thread': 'thread.html'}


@bp.route("/umbra")
def umbra_game():
    log_page_visit(GAME_PAGES['umbra'])
    return render_template("hex.html")


@bp.route("/tiltconnect4")
def connect4tilt_game():
    log_page_visit(GAME_PAGES['tilt_connect4'])
    return render_template("tilt_connect4.html")


@bp.route("/kintsugi")
def kintsugi_game():
    log_page_visit(GAME_PAGES['kintsugi'])
    return render_template("kintsugi.html")


@bp.route("/thread")
def thread_game():
    log_page_visit(GAME_PAGES['thread'])
    return render_template("thread.html")


@bp.route('/game-play', methods=['POST'])
@limiter.limit(INTERACTIVE_LIMITS)
def game_play():
    """A game page's first move: {"game": one of GAME_PAGES}. Logged as
    '<page> (play)'; 204, or 400 for any other body, which logs nothing."""
    try:
        data = request.get_json(silent=True)
    except RecursionError:   # nested too deep to parse: one more bad body
        data = None
    page = GAME_PAGES.get(data.get('game')) if isinstance(data, dict) and isinstance(data.get('game'), str) else None
    if page is None:
        return '', 400
    log_page_visit(f'{page} (play)')
    return '', 204


##### browser errors #####

# Error messages that aren't this site's bugs: dropped with no alert. A plain
# substring of the message, case and all. When a js_error alert turns out to
# be noise, add a distinctive piece of its msg= here; it takes effect with the
# next deploy.
JS_ERROR_IGNORE = (
    # The connection dropped under a fetch, in each browser's own words.
    'Failed to fetch',                                  # Chrome, Edge
    'Load failed',                                      # Safari
    'NetworkError when attempting to fetch',            # Firefox
    'The network connection was lost',                  # Safari
    'The Internet connection appears to be offline',    # Safari
    # Scripts a browser or app puts into the page, so their errors carry the
    # page's own address.
    '__gCrWeb',                     # Chrome on iOS
    '__firefox__',                  # Firefox on iOS
    'instantSearchSDKJSBridge',     # Facebook's and Instagram's in-app browser
    'webkit.messageHandlers',       # other in-app browsers
    'ResizeObserver loop',          # a harmless Chrome warning
)
JS_ERROR_MESSAGE_MAX = 200
# An error further along its line than this is dropped too. The site's scripts
# are written by hand, no line near this long (tests/test_page_scripts.py
# checks), while code a browser puts into the page is usually minified, with
# thousands of characters on a line. Its messages change with every browser
# release, so a list entry each would never end.
JS_ERROR_MAX_COL = 2000
# Like an error tracker: an alert the first time a page and message is seen,
# then not again for a day (a dyno restart, about daily, also starts over).
JS_ERROR_WINDOW = 24 * 60 * 60
# Caps on the alerts of the last JS_ERROR_WINDOW, so a flood of made-up
# reports can't fill the inbox or Papertrail's daily log cap: this many
# site-wide, and of those at most JS_ERROR_PAGE_ALERTS for one page (one bug
# is worded differently in each browser) and JS_ERROR_VISITOR_ALERTS from one
# visitor (a bot can't use up the day's alerts alone). The last
# JS_ERROR_RESERVED of the site-wide ones go only to an error a second
# visitor has reported too, so a few senders making up reports can't use
# them all: a real bug hits more than one player. The alert that starts the
# reserve says so, and the first new error over the site-wide cap still
# alerts, with a note saying the cap was reached.
JS_ERROR_MAX_ALERTS = 30
JS_ERROR_PAGE_ALERTS = 5
JS_ERROR_VISITOR_ALERTS = 5
JS_ERROR_RESERVED = 10
JS_ERROR_RESERVE_NOTE = '%d alerts in a day: a new error now alerts only once a second visitor reports it' \
    % (JS_ERROR_MAX_ALERTS - JS_ERROR_RESERVED)
JS_ERROR_CAP_NOTE = 'site-wide cap of %d reached: new errors are dropped until older alerts are a day old' \
    % JS_ERROR_MAX_ALERTS
# Errors waiting on a second visitor, kept at most this many (oldest out).
JS_ERROR_WAITING_MAX = 500
# Endpoints that never render a page of the site's own: files, JSON and
# redirects (and every endpoint named *_redirect).
JS_ERROR_NOT_PAGES = frozenset({
    'misc.catch_all', 'misc.serve_png_icon', 'static', 'misc.favicon_ico', 'misc.ads_txt', 'misc.robots_txt',
    'misc.sitemap', 'blossom.blossom_reset', 'doghorse.doghorse_puzzle', 'pulse.state', 'pulse.download',
    'pulse.checked', 'pulse.earlier_notes', 'pulse.calendar', 'pulse.offline_worker'})

_js_errors_seen = {}            # (page, message) -> (when it alerted, the visitors who sent it)
_js_errors_waiting = {}         # (page, message) -> (when first sent, who) while waiting on a second visitor
_js_errors_cap_noted = None     # when an alert last carried JS_ERROR_CAP_NOTE
_js_errors_lock = threading.Lock()
_clock = time.monotonic         # tests move it on
# Visitors are kept as a keyed hash of their address, in memory only; the
# key is new each time the dyno starts.
_VISITOR_KEY = os.urandom(16)


def _visitor():
    return hashlib.blake2b(str(visitor_key()).encode(), key=_VISITOR_KEY, digest_size=8).hexdigest()


def _admit(page, message, visitor):
    """The extra alert fields for a report that alerts ({}, or a note), or
    None for one that doesn't: once a day for each page and message, within
    the caps. An alert counts against every visitor who sent it."""
    global _js_errors_cap_noted
    now = _clock()
    key = (page, message)

    def visitor_full(v):
        return sum(1 for _, who in _js_errors_seen.values() if v in who) >= JS_ERROR_VISITOR_ALERTS

    with _js_errors_lock:
        for table in (_js_errors_seen, _js_errors_waiting):
            for old in [k for k, (at, _) in table.items() if now - at >= JS_ERROR_WINDOW]:
                del table[old]
        if key in _js_errors_seen:
            return None
        if sum(1 for p, _ in _js_errors_seen if p == page) >= JS_ERROR_PAGE_ALERTS or visitor_full(visitor):
            return None
        used, senders = len(_js_errors_seen), {visitor}
        if used >= JS_ERROR_MAX_ALERTS - JS_ERROR_RESERVED:
            first = _js_errors_waiting.get(key)
            if first is None:
                if len(_js_errors_waiting) >= JS_ERROR_WAITING_MAX:
                    del _js_errors_waiting[min(_js_errors_waiting, key=lambda k: _js_errors_waiting[k][0])]
                _js_errors_waiting[key] = (now, visitor)
                return None
            if first[1] == visitor or visitor_full(first[1]):
                return None
            senders.add(first[1])
        extra = {}
        if used >= JS_ERROR_MAX_ALERTS:
            if _js_errors_cap_noted is not None and now - _js_errors_cap_noted < JS_ERROR_WINDOW:
                return None
            _js_errors_cap_noted = now
            extra = {'note': JS_ERROR_CAP_NOTE}
        elif used == JS_ERROR_MAX_ALERTS - JS_ERROR_RESERVED - 1:
            extra = {'note': JS_ERROR_RESERVE_NOTE}
        _js_errors_waiting.pop(key, None)
        _js_errors_seen[key] = (now, frozenset(senders))
        return extra


def _page_of(path):
    """The site's own page `path` is on, as its URL rule ('/about',
    '/etl_dash/<int:round>'), or None. Anything else (a 404, a file, a
    redirect, a made-up path) can't have sent a report, and would let a bot
    make up a new alert for every path it tries. Made-up arguments
    (/etl_dash/1, /etl_dash/2 and on) are the same page, for the same
    reason."""
    if not isinstance(path, str) or not path.startswith('/') or len(path) > 200:
        return None
    try:
        rule, _ = current_app.url_map.bind_to_environ(request.environ).match(path, method='GET', return_rule=True)
    except HTTPException:       # not found, POST only, or a redirect
        return None
    if rule.endpoint in JS_ERROR_NOT_PAGES or rule.endpoint.endswith('_redirect'):
        return None
    return rule.rule


def _position(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 10 ** 7 else 0


def _js_error_alert(data):
    """The page (see _page_of) and the alert's fields for a report worth
    one, or None."""
    agent = request.user_agent.string or ''
    if not agent or NOT_A_PERSON.search(agent.lower()) or from_another_site():
        return None
    kind, path, message = data.get('kind'), data.get('path'), data.get('message')
    page = _page_of(path)
    if kind not in ('error', 'rejection') or not isinstance(message, str) or page is None:
        return None
    # No page has a script on line 1 of its HTML, so an error there is from
    # code put into the page: Chrome counts the lines of an on...= attribute
    # added after the page has loaded from the attribute's own text. base.html
    # skips these too.
    if _position(data.get('line')) == 1:
        return None
    # Minified code put into the page: see JS_ERROR_MAX_COL. base.html again too.
    if _position(data.get('col')) > JS_ERROR_MAX_COL:
        return None
    message = ' '.join(message.split())[:JS_ERROR_MESSAGE_MAX]
    if not message or any(noise in message for noise in JS_ERROR_IGNORE):
        return None
    return page, {'path': path, 'kind': kind,
                  'at': '%d:%d' % (_position(data.get('line')), _position(data.get('col'))),
                  'browser': browser_label(agent), 'msg': message}


@bp.app_context_processor
def _js_error_noise():
    """JS_ERROR_IGNORE and JS_ERROR_MAX_COL for base.html's reporter, which
    skips those errors itself so they don't use up a page load's three
    reports."""
    return {'js_error_ignore': JS_ERROR_IGNORE, 'js_error_max_col': JS_ERROR_MAX_COL}


@bp.route('/js-error', methods=['POST'])
@limiter.limit(JS_ERROR_LIMITS)
def js_error():
    """A page's own script failed in a visitor's browser (sent by base.html):
    {"kind": "error" or "rejection", "path", "message", "line", "col"}.

    Emails through a JJ_ALERT check=js_error line, once a day per page and
    message (JS_ERROR_WINDOW), within the caps (JS_ERROR_MAX_ALERTS). It
    stores nothing: no database row, no visit, and no log line for a report
    it drops, so a flood costs nothing. 204
    whether or not it alerts; 400 for a body that isn't a JSON object.
    The page sends a plain string, not a JSON content type, hence force."""
    try:
        data = request.get_json(force=True, silent=True)
    except RecursionError:   # nested too deep to parse: one more bad body
        data = None
    if not isinstance(data, dict):
        return '', 400
    found = _js_error_alert(data)
    if found:
        page, fields = found
        extra = _admit(page, fields['msg'], _visitor())
        if extra is not None:
            alerts.alert('js_error', sev='warn', **fields, **extra)
    return '', 204


@bp.route('/about')
def about():
    log_page_visit('about.html')
    return render_template('about.html')


@bp.route('/privacy-policy')
def privacy_policy():
    log_page_visit('privacy_policy.html')
    return render_template('privacy_policy.html')


@bp.route("/feedback", methods=["POST", "GET"])
@limiter.limit(FEEDBACK_POST_LIMITS, methods=["POST"])
def feedback():
    # GET only: its post isn't a page view.
    if request.method == "GET":
        log_page_visit('feedback.html')
    if request.method == "POST":

        feedback_header = fit_text(request.form['feedback_header'], FEEDBACK_HEADER_MAX)
        feedback_body = fit_text(request.form['feedback_body'], FEEDBACK_BODY_MAX)
        referrer = fit_text(request.form['referrer'], FEEDBACK_REFERRER_MAX)

        # A bot's post is dropped, not stored (helpers.bot_reason has the
        # checks and the 2026-10-13 scanner that prompted them). It still
        # gets the thank-you page, so it learns nothing.
        reason = bot_reason(request.form, 'feedback_extra', 'feedback_token',
                            FEEDBACK_TOKEN_SALT)
        if reason == 'stale':
            # No usable token: a person on an old copy of the page or a tab
            # left open past a day. Show the form again with their text.
            return render_template(
                "feedback.html", resubmit=True, referrer=referrer,
                feedback_header=feedback_header, feedback_body=feedback_body,
                feedback_token=issue_form_token(FEEDBACK_TOKEN_SALT, resubmit=True))
        if reason is None and feedback_flooded(db_cursor, 'feedback'):
            reason = 'flood'
            alerts.alert_throttled('feedback_flood', referrer=referrer)
        if reason:
            log_dropped('feedback', reason, f'{feedback_header} | {feedback_body}')
            return render_template("feedback_received.html")

        # log inputs. Written inline rather than through the write-behind
        # queue: feedback arrives every week or two and matters, so it is
        # worth waiting on the confirmation that a page-visit row is not.
        try:
            with db_cursor() as (conn, cursor):
                query = """
                INSERT INTO feedback (submit_time, referrer, feedback_header, feedback_body)
                VALUES (CONVERT_TZ(NOW(), 'UTC', 'America/Los_Angeles'), %s, %s, %s);
                """
                cursor.execute(query, (referrer, feedback_header, feedback_body))
                conn.commit()
        except Exception as err:
            # Deliberately broad. mysql.connector.Error covers the pool and
            # connection failures, but the visitor is told their feedback was
            # received either way, so nothing here may turn into a 500.
            print("Error:", err)
            # The row is gone and the visitor is told it was received, so the
            # whole message goes to the log. The alert is throttled: one email
            # says saving is broken, and the log has the rest.
            kept = alerts.scrub(f'{feedback_header} | {feedback_body}', max_len=3000)
            print(f"feedback not saved: {kept}", flush=True)
            alerts.alert_throttled('feedback_write_failed', sev='crit',
                                   header=feedback_header, body=feedback_body, msg=err)
        else:
            # Notify on write rather than by polling the table: instant, and
            # with no "which rows have I already seen" bookkeeping to get wrong.
            if not alerts.alert_throttled('feedback_new', sev='info',
                                          header=feedback_header,
                                          referrer=referrer):
                # A bound that does not depend on detection working. Even a
                # bot that passes every check cannot turn one form into an
                # inbox full, and real feedback arrives every week or two, so
                # two genuine submissions inside one throttle window is not a
                # case worth optimising for - the digest carries both anyway.
                print("feedback alert throttled", flush=True)

        return render_template("feedback_received.html")
    else:
        return render_template("feedback.html",
                               feedback_token=issue_form_token(FEEDBACK_TOKEN_SALT))


@bp.route("/feedback_received", methods=["GET"])
def feedback_received():
    log_page_visit('feedback_received.html')
    return render_template("feedback_received.html")


@bp.route('/robots.txt')
def robots_txt():
    return send_from_directory(current_app.static_folder, 'robots.txt', mimetype='text/plain')


@bp.route('/sitemap.xml')
def sitemap():
    pages = [
        '/', '/wordiply', '/wordle', '/antiwordle', '/quordle',
        '/blossom', '/smush', '/ribbit', '/guess_the_phrase', '/chainle', '/circuits', '/typeshift', '/4x3',
        '/4x6', '/firsts', '/cube_clear', '/semantle', '/connections', '/strands', '/waffle', '/contexto',
        '/weaver',
        '/any_word',
        '/doghorse',
        '/feedback',
        '/about', '/privacy-policy',
        '/mtg', '/youtube_trending', '/umbra', '/tiltconnect4', '/kintsugi',
        '/thread',
    ]
    xml = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for page in pages:
        xml.append(f'  <url><loc>https://www.jamesapplewhite.com{page}</loc></url>')
    xml.append('</urlset>')
    return '\n'.join(xml), 200, {'Content-Type': 'application/xml'}


@bp.route('/ads.txt')
def ads_txt():
    return send_from_directory(current_app.static_folder, 'ads.txt', mimetype='text/plain')


@bp.route('/<path:icon_name>.png')
def serve_png_icon(icon_name):
    # iPhones ask for apple-touch-icon-precomposed.png and sized variants
    # (-240x240) by themselves. The one icon serves them all: on 2026-12-16
    # about 230 router lines a day were those asks and their 404s.
    if icon_name.startswith('apple-touch-icon'):
        icon_name = 'apple-touch-icon'
    return redirect(url_for('static', filename=f'{icon_name}.png'), code=302)


@bp.route('/favicon.ico')
def favicon_ico():
    return redirect(url_for('static', filename='favicon.ico'), code=302)


##### legacy URL redirects #####

@bp.route('/antiwordle_og')
def antiwordle_og_redirect():
    return redirect('/antiwordle', code=301)


@bp.route('/blossom_bee')
def blossom_bee_redirect():
    return redirect('/blossom', code=301)


@bp.route('/quordle_mobile')
def quordle_mobile_redirect():
    return redirect('/quordle', code=301)


@bp.route('/wordle_og')
def wordle_og_redirect():
    return redirect('/wordle', code=301)


# Catch-all route for undefined paths
@bp.route('/<path:path>')
@limiter.limit(NOT_FOUND_LIMITS)
def catch_all(path):
    # This, not app.py's errorhandler(404), is where essentially every 404
    # lands: returning the status code never invokes the handler.
    #
    # Only referred 404s are logged. Unreferred ones are scanner traffic, and
    # NOT_FOUND_LIMITS permits 600/hour per visitor - at ~196 bytes a row that
    # is most of a gigabyte a year into a 1 GB database, with nothing pruning
    # it. A referrer means a real link led somewhere broken, which is
    # the only version of this worth keeping.
    if request.headers.get('Referer'):
        log_page_visit(f'error.html (404: {path})')
    return render_template('error.html', return_type='404 - Page Not Found'), 404
