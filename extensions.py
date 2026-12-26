"""Shared app services: cache, rate limiter, basic auth, MySQL pool.

cache and limiter use the init_app pattern; app.py binds them to the Flask app.
"""

import atexit
import hashlib
import hmac
import queue
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from urllib.parse import urlsplit

import mysql.connector
import mysql.connector.pooling
from mysql.connector import Error, PoolError
from flask import Response, abort, after_this_request, current_app, has_request_context, request
from flask_caching import Cache
from flask_httpauth import HTTPBasicAuth
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from itsdangerous import BadData, URLSafeTimedSerializer
from limits import parse_many

import config
from helpers import PACIFIC, hashable_ip, visitor_hash
from monitoring import alerts

##### cache / rate limiter #####

cache = Cache()  # SimpleCache is fine for single-process environments

# How much of an IPv6 address the limits count as one visitor: a /56, about
# one home. A home is often handed one whole, and every /64 in it (what a
# phone or one home network uses) would otherwise have budgets of its own.
LIMIT_V6_BITS = 56
# The same for wrong admin passwords: a /48, the widest block one person is
# usually handed. Nobody else needs to log in from James's network.
LOGIN_V6_BITS = 48


def visitor_key(v6_bits=LIMIT_V6_BITS):
    """Whose budget a request counts against: the visitor's own address
    (helpers.client_ip), or whoever connected if that can't be read. Kept in
    memory only."""
    return hashable_ip(v6_bits) or get_remote_address()


limiter = Limiter(
    key_func=visitor_key,
    default_limits=["2000 per day", "500 per hour"],
    storage_uri="memory://"  # Use in-memory storage
)

# Every limit counts each visitor on their own (visitor_key). Until 2026-11-25
# it counted the Cloudflare edge they came through, so everyone in a region
# shared each budget, and these numbers were sized for that.
#
# The solver pages POST once per keystroke (~45/min for one active player),
# which the 500/hour default can't cover. Note flask-limiter's
# override_defaults is True by default: a decorated limit replaces the defaults
# rather than adding to them, so these strings carry their own daily backstop.
INTERACTIVE_LIMITS = "120 per minute; 1500 per hour; 6000 per day"

# 404s are mostly scanner traffic. Loose all the same: answering a search
# engine's crawl with 429 instead of 404 keeps dead URLs alive in its index.
NOT_FOUND_LIMITS = "60 per minute; 600 per hour"

# POSTs to the two feedback forms. The busiest genuine minute on record had 2
# submissions.
FEEDBACK_POST_LIMITS = "3 per minute; 10 per day"

# Error reports from a page's script (POST /js-error, routes/misc.py). A page
# sends at most 3 a load.
JS_ERROR_LIMITS = "10 per minute; 60 per hour; 200 per day"

##### logins #####

auth = HTTPBasicAuth()

# Wrong admin logins, per visitor. Every protected page shares one login, so
# without a cap a guesser had each route's default budget to spend - roughly
# 80,000 tries a day across the ~40 protected routes. Counted per visitor, so
# a scanner locks out only itself (LOGIN_V6_BITS: not once per address it can
# pick from). Past the cap even the right login is refused, so further
# guesses learn nothing. 30 a day is far more than anyone mistypes.
ADMIN_LOGIN_FAILURE_LIMITS = parse_many("10 per minute; 30 per day")


def _same(value, expected):
    """Constant-time equality, and False whenever either side is missing or
    empty, so a missing config var can't open the door."""
    if not expected or not value:
        return False
    return hmac.compare_digest(value.encode('utf-8'), expected.encode('utf-8'))


def password_matches(value):
    """Is `value` the admin password?"""
    return _same(value, config.ADMIN_PASSWORD)


def login_matches(username, password):
    """Are these the admin login's username and password? Both are always
    compared, so the time taken doesn't say which one was wrong."""
    user_ok = _same(username, config.ADMIN_USERNAME)
    password_ok = password_matches(password)
    return user_ok and password_ok


def _login_locked(key):
    return not all(limiter.limiter.test(item, 'admin_login', key)
                   for item in ADMIN_LOGIN_FAILURE_LIMITS)


# Staying logged in. A browser keeps a Basic Auth login in memory only, and a
# phone's browser lets go of it whenever it unloads a tab or itself in the
# background, which can be minutes. So the right login also sets this cookie,
# and for the next 18 hours a password-only page takes it instead. Only that
# response ever sets it: public pages never do, so no visitor is given it.
# It is signed with the app secret and holds a mark of the login, never the
# login itself: a new password (or app secret) ends every cookie at once.
ADMIN_COOKIE = 'jj_admin'
ADMIN_COOKIE_SECONDS = 18 * 60 * 60
# Who auth.current_user() says is in, for a page opened by the cookie.
COOKIE_USER = 'admin'


def _login_serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='admin-login',
                                  signer_kwargs={'digest_method': hashlib.sha256})


def login_mark():
    """A keyed hash of the admin login: it changes whenever the login does.
    None when the login or the app secret is unset, so nothing opens."""
    if not (config.ADMIN_USERNAME and config.ADMIN_PASSWORD and current_app.secret_key):
        return None
    # 'admin-login' first, so no other keyed hash of the app secret (crowd
    # votes, visitor ids) can ever come out the same.
    login = f'admin-login\0{config.ADMIN_USERNAME}\0{config.ADMIN_PASSWORD}'.encode('utf-8')
    return hmac.new(str(current_app.secret_key).encode('utf-8'), login, 'sha256').hexdigest()


def remembered_login():
    """Does this request carry a login cookie that is under 18 hours old and
    from the current login?"""
    token = request.cookies.get(ADMIN_COOKIE)
    mark = login_mark()
    if not token or not mark:
        return False
    try:
        signed = _login_serializer().loads(token, max_age=ADMIN_COOKIE_SECONDS)
    except BadData:
        return False
    return isinstance(signed, str) and _same(signed, mark)


def _remember_login():
    """Set the login cookie on this response: 18 hours from now, never sent
    with a request from another site, and out of the page's scripts' reach."""
    mark = login_mark()
    if not mark:
        return

    @after_this_request
    def set_cookie(response):
        response.set_cookie(ADMIN_COOKIE, _login_serializer().dumps(mark), max_age=ADMIN_COOKIE_SECONDS,
                            secure=True, httponly=True, samesite='Strict')
        return response


@auth.verify_password
def verify_password(username, password):
    # Before the password: a browser sends the saved one with a form another
    # site posts here, so the password alone doesn't say James sent it. Not
    # counted as a wrong password. Covers every password-only route.
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and from_another_site():
        abort(403)
    if not password:
        # The browser's first request carries no credentials. That's what
        # brings up the login prompt, not a guess, so it isn't counted. A
        # login cookie (above) opens the page instead. Returned as a name,
        # not True: with no credentials sent, True would leave
        # auth.current_user() empty, and that is what keeps ads off and
        # X-Frame-Options on for these pages.
        return COOKIE_USER if remembered_login() else False
    if not try_login(username, password):
        return False
    if not remembered_login():
        _remember_login()
    return True


def try_login(username, password):
    """Is this the admin login? A wrong one counts towards the visitor's cap,
    and past the cap even the right one is refused. Used by every
    password-only page and by Pulse's own sign-in (routes/pulse.py), so a
    guesser has one budget for all of them."""
    if limiter.enabled and _login_locked(visitor_key(LOGIN_V6_BITS)):       # off in the test suite (conftest.py)
        return False
    if login_matches(username, password):
        return True
    count_wrong_login()
    return False


def count_wrong_login():
    """One wrong try towards the visitor's cap. Also for the right password with
    a wrong code (routes/pulse.py)."""
    if not limiter.enabled:
        return
    key = visitor_key(LOGIN_V6_BITS)
    for item in ADMIN_LOGIN_FAILURE_LIMITS:
        limiter.limiter.hit(item, 'admin_login', key)
    if _login_locked(key):
        # Once per lockout: later attempts are refused without counting.
        # A log line, not an alert - the cap doing its job needs no action.
        # The log goes to a third party, so it names the day's visitor id
        # (as in app_visits), never the address.
        visitor = visitor_hash(datetime.now(PACIFIC).date(),
                               (request.user_agent.string or 'No User-Agent')[:250])
        print(f"admin login locked for visitor {visitor} after repeated wrong logins", flush=True)


def from_another_site():
    """Did a browser send this request from another site's page? Browsers say
    so themselves: Sec-Fetch-Site, or the Origin they put on every post. A
    page can't set either. False when neither is there (not a browser)."""
    site = request.headers.get('Sec-Fetch-Site')
    if site:
        return site not in ('same-origin', 'none')
    origin = request.headers.get('Origin')
    if not origin:
        return False
    try:
        return urlsplit(origin).netloc.lower() != request.host.lower()
    except ValueError:      # no browser sends one urlsplit can't read ('http://[::1')
        return True


def keep_admin_out_of_frames(response):
    """After a request (app.py): a password-only page can't be shown inside
    another site's page, where it could be dressed up for James to click on.
    Public pages can: ad previews show the site in a frame.

    Nor may any cache keep a copy. A request that logs in by cookie carries no
    Authorization header, which is what keeps a shared cache (Cloudflare) from
    storing a page on its own, so the page has to say so itself."""
    if auth.current_user() is not None:
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['Cache-Control'] = 'private, no-store'
    return response


@auth.error_handler
def custom_error():
    return Response(
    'Could not verify your access level for that URL.\n'
    'You have to login with proper credentials', 401,
    {'WWW-Authenticate': 'Basic realm="Login Required"'})

##### ads #####

def real_site():
    """Is this request for the live site, jamesapplewhite.com or a subdomain
    of it? Local runs, tests and staging are not."""
    host = request.host.split(':')[0].lower()
    return host == 'jamesapplewhite.com' or host.endswith('.jamesapplewhite.com')


def show_ads():
    """Whether a page loads AdSense at all (templates/base.html): only on the
    live site, so local runs, tests and staging never request ads, and never
    on a password-only page, which only James sees. Which public pages show
    Auto ads is set in AdSense itself."""
    return has_request_context() and real_site() and auth.current_user() is None


##### MySQL #####

# The pool is built on first use, not at import. MySQLConnectionPool's
# constructor eagerly opens pool_size connections, so building it at import
# meant a JawsDB outage during a dyno boot took the entire app down rather
# than just the database-backed pages - and Heroku restarts the web dyno at
# least daily and on every deploy, so that window is real. Lazily, a failed
# build leaves _cnxpool None and the next request retries, so a blip
# self-heals.
_cnxpool = None
_cnxpool_lock = threading.Lock()

# How long a failed build suppresses the next attempt. Without it, every
# request during an outage retries the whole build, and because the retries
# serialise on the lock the eighth waiting thread is eight connection_timeouts
# behind - past Heroku's 30s router limit. One attempt per window instead, so
# a database page fails in ~5s rather than queueing, and a blip still
# self-heals within the window.
_POOL_RETRY_SECONDS = 20
_cnxpool_failed_at = None


def _get_pool():
    """Return the connection pool, building it on first use.

    Built here rather than at import because MySQLConnectionPool's constructor
    eagerly opens pool_size connections: building it at import meant a JawsDB
    outage during a dyno boot took the whole app down rather than just the
    database-backed pages.
    """
    global _cnxpool, _cnxpool_failed_at
    pool = _cnxpool
    if pool is not None:
        return pool

    # Checked before the lock as well as inside it, so during an outage the
    # waiting threads fail fast instead of each taking a turn at a 5s connect.
    failed_at = _cnxpool_failed_at
    if failed_at is not None and (time.monotonic() - failed_at) < _POOL_RETRY_SECONDS:
        raise mysql.connector.PoolError("connection pool unavailable; retry pending")

    with _cnxpool_lock:
        if _cnxpool is not None:
            return _cnxpool
        if (_cnxpool_failed_at is not None
                and (time.monotonic() - _cnxpool_failed_at) < _POOL_RETRY_SECONDS):
            raise mysql.connector.PoolError("connection pool unavailable; retry pending")
        try:
            _cnxpool = mysql.connector.pooling.MySQLConnectionPool(**config.MYSQL_POOL_CONFIG)
        except Exception as e:
            _cnxpool_failed_at = time.monotonic()
            alerts.alert_throttled('db_pool_init', sev='crit', exc=type(e).__name__, msg=e)
            raise
        _cnxpool_failed_at = None
        return _cnxpool


# How long a request waits for a connection when all of the pool's are out. The
# driver itself never waits: it raises the moment the pool is empty. But up to
# 11 threads share these connections (8 for requests, 3 in the background) and
# each holds one for milliseconds, so the sixth thread in the same instant only
# has to wait its turn. Failing it instead cost Smush its board on 2026-12-09,
# at light traffic.
_POOL_WAIT_SECONDS = 3.0
_POOL_POLL_SECONDS = 0.025
# When any thread last got a connection (time.monotonic()). With the pool empty,
# this tells a busy pool, where connections keep changing hands, from a stuck
# one, where every connection has been held for longer than the wait.
_pool_last_checkout = 0.0


def _pooled_connection():
    """A connection from the pool, waiting up to _POOL_WAIT_SECONDS for one to
    come back when all are out. Then the driver's own PoolError, as before.

    A request also stops waiting once nobody has got a connection for that
    long. Every one is then stuck, and more waiting would only park the 8
    request threads and slow the pages that need no database. So a stuck pool
    costs its first few requests the wait, and later ones fail almost at once.

    Only an empty pool waits. JawsDB being down adds no wait here: a pool that
    can't be built raises from _get_pool(), and a connection that can't be
    reopened raises the driver's InterfaceError.
    """
    global _pool_last_checkout
    pool = _get_pool()
    start = time.monotonic()
    looked_again = False
    while True:
        try:
            connection = pool.get_connection()
        except PoolError:                   # from here, only ever "pool exhausted"
            now = time.monotonic()
            # Never on the first look: after a quiet spell the threads that
            # just emptied the pool may not have noted their checkouts yet.
            if looked_again and now - min(start, _pool_last_checkout) >= _POOL_WAIT_SECONDS:
                print(f"db_pool: gave up after {(now - start) * 1000:.0f} ms", flush=True)
                raise
            looked_again = True
            time.sleep(_POOL_POLL_SECONDS)
            continue
        _pool_last_checkout = time.monotonic()
        if looked_again:
            print(f"db_pool: waited {(_pool_last_checkout - start) * 1000:.0f} ms", flush=True)
        return connection


if config.IS_HEROKU:
    get_db_connection = _pooled_connection
else:
    def get_db_connection():
        try:
            connection = mysql.connector.connect(**config.MYSQL_CONFIG)
            if connection.is_connected():
                return connection
        except Error as e:
            print(f"Error connecting to MySQL: {e}")
            return None

# Ceiling on any single SELECT issued through db_cursor. The danger is not the
# slow page, it is what a slow page does to every other one: with a single
# gunicorn worker, a query that never returns parks one of eight threads until
# gunicorn's --timeout 60 kills the *worker*, taking every in-flight request
# with it and turning one bad query into a site-wide run of H12s. Ten seconds
# is far longer than any real page needs and far shorter than that.
#
# Set per checkout rather than once on the pool: pool_reset_session is True, so
# a session variable is cleared when the connection goes back. Costs one extra
# round-trip on the minority of requests that touch MySQL at all - the solver
# pages do not on GET, except those that read today's board, at most once a
# minute, memoized and fail-safe (memo.py).
#
# MySQL applies max_execution_time to read-only SELECTs only, so the write-
# behind drain's INSERTs below are unaffected.
QUERY_TIMEOUT_MS = 10000


def _close_quietly(thing, what):
    """Close a cursor or connection, never raising.

    For a pooled connection, close() is what hands it back to the pool, so it
    has to run even when the connection died mid-request (a JawsDB restart, a
    dropped network). The pool takes it back even though its session reset
    then fails, and the next checkout pings it and reconnects, as it does for
    any connection JawsDB drops while it sits idle. Until 2026-10-24 close()
    ran only after an is_connected() ping, and the driver has no other
    cleanup, so each such connection was lost for good: the pool has five,
    and with none left every query failed with "pool exhausted" until the
    dyno restarted, long after the database was back.

    Never raising matters as much: an error here would replace the caller's
    own exception, or turn work already committed into a reported failure.
    A log line, not an alert: the connection is repaired at its next
    checkout, and an outage that broke it is reported by the requests that
    hit it.
    """
    if thing is None:
        return
    try:
        thing.close()
    except Exception as e:
        print(f"db_cursor: closing the {what} failed ({type(e).__name__}: {alerts.scrub(e)})",
              flush=True)


@contextmanager
def db_cursor():
    """Yield (conn, cursor), guaranteeing both are closed afterwards.

    Exceptions (including PoolError when the pool is still empty after the
    wait, see _pooled_connection) propagate to the caller, which decides
    whether the operation is best-effort or fatal. Never open a second one
    inside the block: a request waiting for a connection while it holds one
    is how a pool locks up.
    Closing never raises (see _close_quietly).
    """
    conn = get_db_connection()
    cursor = None
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SET SESSION max_execution_time = {}".format(QUERY_TIMEOUT_MS))
        except Exception as e:
            # Never fatal. An unbounded query is how this behaved before, so a
            # server that rejects the setting costs the protection, not the page.
            alerts.alert_throttled('db_query_timeout_unset',
                                   exc=type(e).__name__, msg=e)
        yield conn, cursor
    finally:
        # Both, whatever the other did, and the connection without a ping
        # first (see _close_quietly).
        _close_quietly(cursor, 'cursor')
        _close_quietly(conn, 'connection')


@contextmanager
def transaction(conn, cursor):
    """The statements inside are one change: all of them happen, or none do.

    The Heroku pool runs with autocommit on (config.py), so several writes
    need a transaction of their own. Commits at the end of the block; any
    error inside rolls back and carries on to the caller, and a rollback that
    fails too never hides it.
    """
    cursor.execute("START TRANSACTION")
    try:
        yield
        conn.commit()
    except Exception:
        try:
            cursor.execute("ROLLBACK")
        except Exception:
            pass
        raise


@contextmanager
def named_lock(cursor, name, seconds):
    """Hold a database lock by name, for writes that count or look for rows
    before they insert: there may be no row yet to lock, and a named lock
    holds whatever the isolation level.

    The name says whose rows, as 'game:voter:date' (64 characters at most).
    Every write to them must use the same name, on the old and the new dyno
    alike during a deploy. Raises if another request keeps it `seconds`.
    Closing the connection, or its reset on going back to the pool, lets go
    of the lock too, so a failed release is harmless.

    List it before transaction() in a with line: the commit then happens
    while the lock is still held.
    """
    cursor.execute("SELECT GET_LOCK(%s, %s)", (name, seconds))
    got = cursor.fetchone()
    if not got or got[0] != 1:
        raise RuntimeError('another write for the same voter and date is still running')
    try:
        yield
    finally:
        try:
            cursor.execute("SELECT RELEASE_LOCK(%s)", (name,))
            cursor.fetchone()
        except Exception:
            pass


##### write-behind logging #####

# Visit and click logging used to run inline: an INSERT, an explicit COMMIT
# (mysql-connector sends one even under autocommit), and a session reset when
# the pooled connection is returned - roughly three round trips to JawsDB in
# front of the response. On /blossom, which POSTs per keystroke, that sat
# between the user typing and the solver answering.
#
# Rows now go onto a bounded queue that one drain thread batches, so the
# request path never waits on the database to log anything, and a database
# outage can no longer slow down pages that merely log a visit.

_LOG_QUEUE_MAX = 2000
_LOG_BATCH_MAX = 50
_LOG_BATCH_SECONDS = 2.0

_log_queue = queue.Queue(maxsize=_LOG_QUEUE_MAX)
_drain_thread = None
_drain_lock = threading.Lock()

# The table is mysql_tables/app_visits.sql: without it, or its visitor_hash
# column, every app_visits row fails to write (log_drain_failed), though no
# page notices. Rows from before 2026-10-31 are NULL in visitor_hash.
APP_VISITS_SQL = """
INSERT INTO app_visits (submit_time, page_name, referrer, user_agent, visitor_hash)
VALUES (%s, %s, %s, %s, %s);
"""


def pst_now_str(now=None):
    """PST timestamp in the format MySQL DATETIME expects, of `now` (an aware
    datetime) or of this moment.

    Callers stamp rows at enqueue time rather than letting the INSERT use
    CONVERT_TZ(NOW(), ...). If the drain backs up behind a slow database,
    server-side NOW() would stamp a burst of queued rows with the flush time -
    distorting the dashboard's by-time-of-day counts (vw_prod_traffic_today's
    usual_by_now) and potentially masking the very outage that caused the
    backup.
    """
    return (now or datetime.now(PACIFIC)).strftime('%Y-%m-%d %H:%M:%S')


def _drain_batch(batch):
    """Write one batch, grouped by statement so each becomes one executemany."""
    by_sql = {}
    for sql, params in batch:
        by_sql.setdefault(sql, []).append(params)
    with db_cursor() as (conn, cursor):
        for sql, rows in by_sql.items():
            try:
                cursor.executemany(sql, rows)
            except Exception:
                # Batching means one unwritable row - an over-long referrer,
                # say - would otherwise take the other 49 down with it. Retry
                # individually and drop only what genuinely cannot be written.
                written = 0
                for row in rows:
                    try:
                        cursor.execute(sql, row)
                        written += 1
                    except Exception:
                        pass
                if written == 0:
                    # not one bad row: the connection or table is gone
                    raise
            # Committed per group rather than once at the end. The Heroku pool
            # sets autocommit, so a later group raising costs nothing there -
            # but the local config does not, and losing an already-written
            # group to an unrelated statement failure would be surprising.
            conn.commit()


def _drain_loop():
    while True:
        batch = [_log_queue.get()]
        deadline = time.monotonic() + _LOG_BATCH_SECONDS
        while len(batch) < _LOG_BATCH_MAX:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                batch.append(_log_queue.get(timeout=remaining))
            except queue.Empty:
                break
        try:
            _drain_batch(batch)
        except Exception as e:
            # Losing best-effort analytics must never kill this thread. If it
            # died the queue would fill in silence and every later row would
            # be dropped, so swallow, report, and keep draining.
            alerts.alert_throttled('log_drain_failed', exc=type(e).__name__, msg=e, rows=len(batch))


def _ensure_drain():
    """Start the drain thread on first use, and restart it if it ever died."""
    global _drain_thread
    thread = _drain_thread
    if thread is not None and thread.is_alive():
        return
    with _drain_lock:
        if _drain_thread is None or not _drain_thread.is_alive():
            _drain_thread = threading.Thread(target=_drain_loop, name='db-log-drain', daemon=True)
            _drain_thread.start()


def enqueue_write(sql, params):
    """Queue one best-effort row. Never blocks, never raises.

    Callers include app.py's 500 handler, so this has to hold even when the
    process is in trouble: Thread.start() raises if no thread can be created,
    and that is exactly the moment a 500 is being served.
    """
    try:
        _ensure_drain()
        _log_queue.put_nowait((sql, params))
    except queue.Full:
        # Rarer than it looks, and not the usual outage signal. During a
        # database outage the drain keeps pulling batches and discarding them
        # on failure, so rows are dropped as they arrive and the queue never
        # fills - you get log_drain_failed instead. This fires only when rows
        # are enqueued faster than the drain can write them.
        #
        # Dropping is the right call either way, but say so: silent data loss
        # is worse than loud data loss.
        alerts.alert_throttled('log_queue_full', queued=_LOG_QUEUE_MAX)
    except Exception as e:
        alerts.alert_throttled('log_enqueue_failed', exc=type(e).__name__, msg=e)


def flush_log_queue(timeout=3.0):
    """Drain whatever is queued now. For atexit and for tests.

    Bounded, because a dyno shutdown must not wait on a slow database. Returns
    True if the queue was emptied.
    """
    deadline = time.monotonic() + timeout
    while True:
        # Checked before pulling a batch, not after writing one. _drain_batch
        # can block on connect() for connection_timeout seconds, so testing
        # only afterwards lets a shutdown overshoot the budget by a whole
        # attempt - and Heroku allows 30s after SIGTERM, which it sends at
        # least daily. Checking first also means a batch is never
        # pulled off the queue and then abandoned unwritten.
        if time.monotonic() >= deadline:
            return _log_queue.empty()
        batch = []
        while len(batch) < _LOG_BATCH_MAX:
            try:
                batch.append(_log_queue.get_nowait())
            except queue.Empty:
                break
        if not batch:
            return True
        try:
            _drain_batch(batch)
        except Exception:
            return False


# A dyno restart (Heroku's daily cycling, deploys, config changes) would
# otherwise discard whatever the daemon thread still held.
atexit.register(flush_log_queue)


def log_page_visit(page_name):
    """Record a page view. Best-effort and off the request path.

    The request context is read here, on the request thread: the drain thread
    runs outside the request and has no context to read it from. That goes
    for visitor_hash too (helpers.visitor_hash), the same-day id that lets the
    dashboard views count people as well as page loads. The stamp and the
    hash's day come from one clock reading, so DATE(submit_time) is always
    the day the hash was salted with.
    """
    now = datetime.now(PACIFIC)
    referrer = request.headers.get('Referer')
    if referrer is None:
        # Off the live site (a local run, staging) a typed URL has no Referer,
        # and the views would count it as a real visit. The host instead puts
        # it under their 127.0.0.1:5000 and apple-apps-staging filters with the
        # rest of that traffic. Live rows keep 'No referrer'.
        referrer = 'No referrer' if real_site() else request.host_url
    # Truncate before queueing. Callers now pass formatted exception text, and
    # referrers and user agents are attacker-controlled; an over-long value
    # would be rejected by the column and cost a retry pass in the drain.
    user_agent = (request.user_agent.string or 'No User-Agent')[:250]
    try:
        visitor = visitor_hash(now.date(), user_agent)
    except Exception as e:
        # Never at the cost of the row: this runs in app.py's 500 handler too.
        # The exception's type only, since its message could carry the address.
        alerts.alert_throttled('visitor_hash_failed', exc=type(e).__name__)
        visitor = None
    enqueue_write(APP_VISITS_SQL, (
        pst_now_str(now), str(page_name)[:200], referrer[:250], user_agent, visitor,
    ))


def log_solve(page_name, data):
    """Record that a page load ran its solver: a '<page_name> (solve)' row
    next to the page's own visit rows, the way 404s are 'error.html (404: ...)'.

    The page's script marks the first solve request of each page load with
    first_solve: true, so a page that solves on every keystroke still logs
    once. Blossom, where every solve is a form post and a new page, sends a
    first_solve=1 field that only its GET render carries. `data` is the JSON
    body, or Blossom's form. Call this after the solve, so a rejected request
    never counts.
    """
    if isinstance(data, dict) and data.get('first_solve') in (True, '1'):
        log_page_visit(f'{page_name} (solve)')
