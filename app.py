"""App entry point: creates the Flask app, binds extensions, registers
blueprints, and owns app-level handlers. Gunicorn serves this via `app:app`.

Routes live in the routes/ package:
    routes/wordgames.py  - wordle, antiwordle, quordle, fixer, word finders
    routes/blossom.py    - blossom solver, admin, feedback
    routes/smush.py      - smush word list, crowd corrections, admin
    routes/espresso.py   - espresso shot log and suggestions
    routes/dashboards.py - youtube trending, etl status, mtg prices
    routes/pulse.py      - James's own task list, with a sign-in of its own
    routes/misc.py       - front page, games, feedback, SEO files, redirects

Shared services (db, cache, limiter, auth) live in extensions.py,
env/secret loading in config.py, and startup dataset loads in data.py.
"""

import logging
import sys
from datetime import timedelta

from flask import Flask, g, jsonify, redirect, render_template, request
from flask_sslify import SSLify
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

import config
import site_pages
from monitoring import alerts

if config.IS_HEROKU:
    log_handler = logging.StreamHandler(sys.stdout)
    log_handler.setFormatter(alerts.LogFormatter('%(asctime)s %(levelname)s: %(message)s'))
    logging.basicConfig(level=logging.INFO, handlers=[log_handler])
    # flask-limiter logs every refused request at INFO ("ratelimit ...
    # exceeded"), which the router line's status=429 already records. A
    # flood of them (638 in one hour on 2026-12-16) eats Papertrail's 10 MB
    # a day. Its warnings still come through. The admin login cap calls the
    # limiter directly and prints its own line, so it's unaffected.
    logging.getLogger('flask-limiter').setLevel(logging.WARNING)

# First, before data.py and pandas load: stops glibc holding freed memory,
# the cause of the dyno's +9-13 MB/hour staircase (helpers.py has the detail).
from helpers import (MemJumpLog, ValidationError, cgroup_cache_source, is_beta, is_new, pin_malloc_thresholds,
                     proc_status_mb, static_max_age, static_versioned)

pin_malloc_thresholds()

from extensions import (NOT_FOUND_LIMITS, cache, keep_admin_out_of_frames, limiter, log_page_visit,
                        show_ads)
from routes import (blossom, bongo, chainle, circuits, connections, contexto, cube_clear, dashboards,
                    doghorse, espresso, firsts, four_by_six, four_by_three, guess_the_phrase, misc, pulse,
                    ribbit, semantle, smush, spelltower, strands, typeshift, waffle, weaver, wordgames,
                    wordiply)

class JJFlask(Flask):
    def get_send_file_max_age(self, filename):
        # Flask asks this for every /static file: see helpers.static_max_age.
        return static_max_age(filename)


app = JJFlask(__name__)

app.secret_key = config.SESSION_KEY
app.permanent_session_lifetime = timedelta(hours=4)  # Sessions last 4 hours

# Cap request bodies app-wide: every endpoint's inputs (form fields, JSON
# search filters) are tiny, so anything larger is junk or abuse. Werkzeug
# rejects an over-limit body with a 413 before it's read into memory.
app.config['MAX_CONTENT_LENGTH'] = 64 * 1024  # 64 KB

##### extensions #####

limiter.init_app(app)
cache.init_app(app, config={'CACHE_TYPE': 'SimpleCache'}) # SimpleCache is fine for single-process environments

##### SSL #####

sslify = SSLify(app)
app.config['SESSION_COOKIE_SECURE'] = True
# Only Blossom uses the session, always from its own pages, so another site's
# form post or embedded request never needs to carry it.
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
# x_proto only: Heroku's router sets X-Forwarded-Proto. The Host header is
# left as it arrives, since Heroku picks the app by it, so it is always one of
# the site's own names. Neither Heroku nor Cloudflare sets X-Forwarded-Host,
# so trusting it would let anyone choose request.host: the www redirect
# below, the admin forms' same-site check and the ads all read it.
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1)

##### Redirect #####

@app.before_request
def redirect_non_www():
    host = request.host.split(':')[0]
    if host == 'jamesapplewhite.com':
        return redirect(request.url.replace('://jamesapplewhite.com', '://www.jamesapplewhite.com'), code=301)

app.after_request(keep_admin_out_of_frames)


@app.after_request
def no_type_sniffing(response):
    # A browser takes every response as the type it says it is, so a text or
    # JSON reply can never be run as a script. Safe here: every script and
    # style is inline, or served as what it is (routes/pulse.py), and nosniff
    # leaves images and fonts alone.
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    return response


@app.after_request
def versioned_static_is_immutable(response):
    # A font's URL changes with its content (helpers.static_versioned), so a
    # browser needn't revalidate it even on a reload.
    if request.endpoint == 'static' and static_versioned((request.view_args or {}).get('filename')):
        response.cache_control.immutable = True
    return response


##### memory logging #####

# A `mem_jump: ...` line when a request's memory rose by 20 MB or more
# (helpers.MemJumpLog), with the container's disk cache when a cgroup
# memory.stat is readable. Nothing happens without /proc (Windows).
_mem_cache = cgroup_cache_source()
mem_jumps = MemJumpLog(cache_source=_mem_cache)
if proc_status_mb() is not None:
    _found = 'cgroup %s %s' % _mem_cache[:2] if _mem_cache else 'no cgroup memory.stat readable'
    print(f'mem_probe: {_found}', flush=True)


@app.before_request
def mem_jump_start():
    g.mem_jump = mem_jumps.start()


@app.after_request
def mem_jump_check(response):
    mem_jumps.check(g.get('mem_jump'), request.method, request.path, response.status_code)
    return response


@app.teardown_request
def mem_jump_end(_exc):
    mem_jumps.end(g.pop('mem_jump', None))

##### blueprints #####

app.register_blueprint(misc.bp)
app.register_blueprint(wordgames.bp)
app.register_blueprint(blossom.bp)
app.register_blueprint(smush.bp)
app.register_blueprint(ribbit.bp)
app.register_blueprint(guess_the_phrase.bp)
app.register_blueprint(chainle.bp)
app.register_blueprint(circuits.bp)
app.register_blueprint(typeshift.bp)
app.register_blueprint(four_by_three.bp)
app.register_blueprint(four_by_six.bp)
app.register_blueprint(firsts.bp)
app.register_blueprint(cube_clear.bp)
app.register_blueprint(spelltower.bp)
app.register_blueprint(bongo.bp)
app.register_blueprint(semantle.bp)
app.register_blueprint(connections.bp)
app.register_blueprint(strands.bp)
app.register_blueprint(waffle.bp)
app.register_blueprint(contexto.bp)
app.register_blueprint(weaver.bp)
app.register_blueprint(wordiply.bp)
app.register_blueprint(doghorse.bp)
app.register_blueprint(espresso.bp)
app.register_blueprint(dashboards.bp)
app.register_blueprint(pulse.bp)

##### templates #####

# The solver links' NEW tag (templates/_related_solvers.html, index.html),
# and the Beta tag pages wear until James takes it off (helpers.BETA_PAGES).
app.add_template_global(is_new)
app.add_template_global(is_beta)
# The home page's cards and the menu (site_pages.py: one list for both).
app.add_template_global(site_pages.sections, 'site_sections')
# Whether a page loads AdSense (base.html).
app.add_template_global(show_ads)

##### error handlers #####

# Error handler for 404 Not Found
@app.errorhandler(404)
@limiter.limit(NOT_FOUND_LIMITS)
def page_not_found(e):
    # Deliberately does not log. Flask only invokes this when a 404 is
    # *raised*, and routes/misc.py's catch-all returns the status code
    # instead, so almost every 404 bypasses this handler entirely. The
    # logging that feeds vw_prod_errors lives in that catch-all.
    return render_template('error.html', return_type='404 - Page Not Found'), 404

# Bad user input (scanner junk in numeric/letter fields) -> clean 400, no
# traceback. Must be registered above the catch-all Exception handler's scope:
# Flask picks the most specific handler, so ValidationError never hits the 500.
@app.errorhandler(ValidationError)
def handle_validation_error(e):
    return jsonify(error=str(e)), 400

@app.errorhandler(429)
def ratelimit_handler(e):
    return render_template('error.html', return_type='Rate Limit Exceeded - Too Many Requests'), 429

@app.errorhandler(Exception)
def handle_exception(e):
    # A generic Exception handler also receives werkzeug's HTTPExceptions
    # (missing form key -> 400, wrong method -> 405, non-JSON body -> 415).
    # Those are the client's fault: keep their status code instead of logging
    # a traceback and converting them into a 500.
    if isinstance(e, HTTPException):
        return render_template('error.html', return_type=f'{e.code} - {e.name}'), e.code
    app.logger.exception("Unhandled exception: %s", e)
    # Reporting the 500 must never cost the visitor the branded error page.
    # This handler runs when things are already going wrong, which is exactly
    # when starting the drain thread or reaching Papertrail might also fail.
    try:
        log_page_visit(f'error.html (500: {e})')
        # Papertrail's existing rule needs five 500s in ten minutes; this
        # reports the first one. Throttled so a scanner walking a broken route
        # sends one email rather than a hundred.
        alerts.alert_throttled(
            'http_500', sev='crit', path=request.path, exc=type(e).__name__, msg=e
        )
    except Exception:
        app.logger.exception("Failed to report a 500")
    return render_template('error.html', return_type='500 - Error'), 500


if __name__ == "__main__":
    app.run(debug=True, load_dotenv=False)

