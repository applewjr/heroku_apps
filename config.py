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
        # 5 covers the 8-thread worker's realistic concurrency while keeping
        # prod + staging + Workbench under the 15-connection JawsDB cap.
        "pool_size": 5,
        "pool_reset_session": True,
        "autocommit": True
    }
    # The admin password, for every password-only page. Not the Google Form it
    # was named for, which is gone: don't remove it.
    GOOGLE_FORM_PASS = os.environ.get('GOOGLE_FORM_PASS')
    ADMIN_USERNAME = os.environ.get('ADMIN_USERNAME')
    MTG_PATH = os.environ.get('MTG_PATH')
    SESSION_KEY = os.environ.get('SESSION_KEY')
    GMAIL_PASS = os.environ.get('GMAIL_PASS')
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
    GOOGLE_FORM_PASS = _secret('GOOGLE_FORM_PASS')
    ADMIN_USERNAME = _secret('ADMIN_USERNAME')
    MTG_PATH = _secret('MTG_PATH')
    SESSION_KEY = _secret('SESSION_KEY')
    GMAIL_PASS = _secret('GMAIL_PASS')

GMAIL_SENDER_EMAIL = 'james.r.applewhite@gmail.com'
GMAIL_RECEIVER_EMAIL = 'james.r.applewhite@gmail.com'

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
