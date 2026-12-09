"""Yesterday's solves per solver, copied from MySQL into Redis once a day.

Reads app_visits' '<page> (solve)' rows for yesterday (Pacific), with the same
human-only filters as the dashboard views, and writes them to the Redis hash
solves:<YYYY-MM-DD>: one field per solver plus total, kept 40 days. A rerun
rewrites the same day's hash, so running it twice does no harm.

The web app never touches Redis; this script is its only user.

No email when it works. Anything that goes wrong raises, which run_job turns
into an alert, so run it through monitoring.run_job (monitoring/README.md has
the Scheduler command).
"""

import os
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import mysql.connector
import redis

if 'IS_HEROKU' in os.environ:
    # Running on Heroku, load values from Heroku Config Vars
    db_config = {
        'user': os.environ.get('jawsdb_user'),
        'password': os.environ.get('jawsdb_pass'),
        'host': os.environ.get('jawsdb_host'),
        'database': os.environ.get('jawsdb_db'),
        'connection_timeout': 10,
        }
    REDIS_HOST = os.environ.get('REDIS_HOST')
    REDIS_PORT = os.environ.get('REDIS_PORT')
    REDIS_PASS = os.environ.get('REDIS_PASS')
else:
    # Running locally, load values from secret_pass.py
    import sys
    sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    import secret_pass
    db_config = {
        'user': secret_pass.mysql_user,
        'password': secret_pass.mysql_pass,
        'host': secret_pass.mysql_host,
        'database': secret_pass.mysql_db,
        'connection_timeout': 10,
        }
    REDIS_HOST = getattr(secret_pass, 'REDIS_HOST', None)
    REDIS_PORT = getattr(secret_pass, 'REDIS_PORT', None)
    REDIS_PASS = getattr(secret_pass, 'REDIS_PASS', None)

KEEP_DAYS = 40

# One row per solver: '<page> (solve)' rows are logged by a page load's first
# solve (extensions.log_solve). The filters match vw_prod_traffic_today. With
# parameters, a literal % is written %%.
SOLVES_SQL = """
SELECT REPLACE(REPLACE(REPLACE(page_name, ' (solve)', ''), '_revamp', ''), '.html', '') AS page
      ,COUNT(*) AS solves
FROM app_visits
WHERE submit_time >= %s
    AND submit_time < %s
    AND page_name LIKE '%% (solve)'
    AND user_agent <> 'jj-healthcheck'
    AND referrer NOT LIKE '%%127.0.0.1:5000%%'
    AND referrer NOT LIKE '%%apple-apps-staging%%'
    AND NOT (LOWER(user_agent) REGEXP 'bot|spider|crawl|slurp|headless|python|curl|wget|httpclient|facebookexternalhit|preview|monitor|lighthouse')
GROUP BY page
ORDER BY page
"""


def solves_on(day):
    """{page: solves} for one Pacific date."""
    connection = mysql.connector.connect(**db_config)
    try:
        cursor = connection.cursor()
        cursor.execute(SOLVES_SQL, (day.isoformat(), (day + timedelta(days=1)).isoformat()))
        return {page: int(n) for page, n in cursor.fetchall()}
    finally:
        connection.close()


if not REDIS_HOST:
    raise RuntimeError('REDIS_HOST is not set')

day = datetime.now(ZoneInfo('America/Los_Angeles')).date() - timedelta(days=1)
counts = solves_on(day)
counts['total'] = sum(counts.values())

# protocol=2: the Redis Cloud server doesn't speak RESP3, and redis-py 8
# otherwise tries it first and logs a warning on every run.
r = redis.Redis(host=REDIS_HOST, port=int(REDIS_PORT or 6379), password=REDIS_PASS, protocol=2,
                decode_responses=True, socket_connect_timeout=10, socket_timeout=10)
key = f'solves:{day.isoformat()}'
pipe = r.pipeline()
pipe.delete(key)
pipe.hset(key, mapping=counts)
pipe.expire(key, KEEP_DAYS * 24 * 60 * 60)
pipe.execute()

print(f"redis_solves: {key} total={counts['total']} pages={len(counts) - 1}")
