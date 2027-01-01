"""Environment / secret loading. All values come from Heroku config vars in
production or secret_pass.py locally."""

import os
import secrets

from mysql.connector.constants import ClientFlag

IS_HEROKU = 'IS_HEROKU' in os.environ

# One statement per query. The driver's default lets MySQL run several, so a
# "SELECT ...; DELETE ..." would get past a check that a query starts with
# SELECT (the health checks, and the /etl_dash panels). With this off MySQL
# refuses the whole text as a syntax error; a closing semicolon is still fine.
MYSQL_CLIENT_FLAGS = [-ClientFlag.MULTI_STATEMENTS]

# JawsDB allows 15 connections in all: prod, staging, MySQL Workbench and the
# scheduled jobs share them. A pool opens all of its own at once and holds them,
# and Heroku starts a new dyno while the old one is still shutting down, so a
# restart can hold two pools. 5 is the most that fits: two of prod's, staging's
# 3 (once its DB_POOL_MAX config var is set; 5 until then) and Workbench's 2
# come to 15. With all of those up, a scheduled job finds no connection left
# until the old dyno is gone. So DB_POOL_MAX can only make a pool smaller. A
# request that finds every connection out waits its turn
# (extensions._pooled_connection).
POOL_SIZE = 5


def pool_size(value):
    """The pool's size from the DB_POOL_MAX config var; POOL_SIZE when it's
    unset. A value that isn't a whole number from 1 to POOL_SIZE is
    ignored, with a log line: a typo there must not take the site down, or
    use up JawsDB's connections."""
    if not value:
        return POOL_SIZE
    if value.strip() in {str(n) for n in range(1, POOL_SIZE + 1)}:
        return int(value)
    print(f"db_pool: DB_POOL_MAX must be a whole number from 1 to {POOL_SIZE}; using {POOL_SIZE}", flush=True)
    return POOL_SIZE


if IS_HEROKU:
    # Running on Heroku, load values from Heroku Config Vars
    MYSQL_POOL_CONFIG = {
        "database": os.environ.get('jawsdb_db'),
        "user": os.environ.get('jawsdb_user'),
        "password": os.environ.get('jawsdb_pass'),
        "host": os.environ.get('jawsdb_host'),
        # Fail fast rather than hang. Without this, a JawsDB outage that drops
        # packets (as opposed to refusing connections) blocks on TCP connect
        # for the OS default of ~2 minutes. With only 8 gunicorn threads, every
        # one of them parked there means requests queue behind a pool that is
        # never going to answer, and they age out at Heroku's 30s router limit
        # as H12s - including pages that need no database at all.
        # extensions._POOL_RETRY_SECONDS is the other half of this: it stops
        # each request paying the 5s again once the pool is known to be down.
        "connection_timeout": 5,
        "client_flags": MYSQL_CLIENT_FLAGS,
        "pool_name": "mypool",
        "pool_size": pool_size(os.environ.get('DB_POOL_MAX')),
        "pool_reset_session": True,
        "autocommit": True
    }
    # The admin password, for every password-only page.
    ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD')
    ADMIN_USERNAME = os.environ.get('ADMIN_USERNAME')
    MTG_PATH = os.environ.get('MTG_PATH')
    SESSION_KEY = os.environ.get('SESSION_KEY')
    GMAIL_PASS = os.environ.get('GMAIL_PASS')
    # The alert emails' addresses: config vars, not code, so the address
    # isn't in the public repo for scrapers to find.
    GMAIL_SENDER_EMAIL = os.environ.get('GMAIL_SENDER_EMAIL')
    GMAIL_RECEIVER_EMAIL = os.environ.get('GMAIL_RECEIVER_EMAIL')
    # Pulse's calendar (functions/pulse_calendar.py). Without both there's none.
    GCAL_KEY_JSON = os.environ.get('GCAL_KEY_JSON')
    GCAL_CALENDARS = os.environ.get('GCAL_CALENDARS')
    # The key of Pulse's sign-in code (functions/pulse_code.py). Without it nobody new gets in to the real list.
    PULSE_CODE_KEY = os.environ.get('PULSE_CODE_KEY')
    # What the PC that reads the espresso scale sends its pours with (routes/espresso.py). Without it none are taken.
    SCALE_KEY = os.environ.get('SCALE_KEY')
else:
    # Running locally or in CI. Prefer secret_pass.py on a developer machine; if
    # it is absent (e.g. CI), fall back to environment variables so the app can be
    # imported for tests without real credentials.
    try:
        import secret_pass
    except ModuleNotFoundError:
        secret_pass = None

    def _secret(name, default=None):
        if secret_pass is not None and hasattr(secret_pass, name):
            return getattr(secret_pass, name)
        return os.environ.get(name, default)

    MYSQL_CONFIG = {
        "database": _secret('mysql_db'),
        "user": _secret('mysql_user'),
        "password": _secret('mysql_pass'),
        "host": _secret('mysql_host'),
        "connection_timeout": 5,
        "client_flags": MYSQL_CLIENT_FLAGS,
    }
    ADMIN_PASSWORD = _secret('ADMIN_PASSWORD')
    ADMIN_USERNAME = _secret('ADMIN_USERNAME')
    MTG_PATH = _secret('MTG_PATH')
    SESSION_KEY = _secret('SESSION_KEY')
    GMAIL_PASS = _secret('GMAIL_PASS')
    GMAIL_SENDER_EMAIL = _secret('GMAIL_SENDER_EMAIL')
    GMAIL_RECEIVER_EMAIL = _secret('GMAIL_RECEIVER_EMAIL')
    GCAL_KEY_JSON = _secret('GCAL_KEY_JSON')
    GCAL_CALENDARS = _secret('GCAL_CALENDARS')
    PULSE_CODE_KEY = _secret('PULSE_CODE_KEY')
    SCALE_KEY = _secret('SCALE_KEY')

##### monitoring #####

# Check thresholds themselves live in datasets/health_checks.yaml, not here -
# changing one is a deploy, not a `heroku config:set`.
#
# Checked by the health runner from a one-off dyno, so it exercises the real
# routing path (Cloudflare included) rather than localhost.
HEALTH_WEB_URL = os.environ.get('HEALTH_WEB_URL', 'https://www.jamesapplewhite.com/')

if not SESSION_KEY:
    if IS_HEROKU:
        # Production environment missing session key - this is an error
        raise ValueError("SESSION_KEY environment variable must be set in production")
    else:
        # Development environment - use a fixed dev key
        SESSION_KEY = 'dev-key-change-for-production-' + secrets.token_hex(16)
        print(f"Using development session key. Set SESSION_KEY env var for production.")
