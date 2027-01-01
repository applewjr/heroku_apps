"""Helpers shared by the test files: the admin login, a scripted database,
Blossom's hermetic client, a simulated player, and the page lists more than
one suite walks.

Only what several files use the same way lives here. The guards every test
gets (no database, no network) stay in conftest.py, and each game's own data
and fixtures stay next to its tests.
"""

import os
from contextlib import contextmanager

import pytest


# ---------------------------------------------------------------------------
# The admin login and simulated players
# ---------------------------------------------------------------------------

def _admin_headers(monkeypatch):
    """The admin login for one test: sets it in config and returns the
    Basic Auth header that sends it."""
    import base64
    import config
    monkeypatch.setattr(config, "ADMIN_USERNAME", "test-user")
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "test-pass")
    token = base64.b64encode(b"test-user:test-pass").decode()
    return {"Authorization": f"Basic {token}"}


def _player(n):
    """A simulated player: a number is an IPv4 address of their own, a
    string an address as given (IPv6 too)."""
    return {"X-Forwarded-For": f"198.51.100.{n}" if isinstance(n, int) else n}


# ---------------------------------------------------------------------------
# Databases
# ---------------------------------------------------------------------------

# crowd.CrowdList._log's columns, in its INSERT's order.
VOTE_LOG_FIELDS = ("event", "word", "vote", "voter_hash", "puzzle", "players", "needed",
                   "popularity", "mode", "detail", "created_at")


class _ScriptedDB:
    """Stands in for extensions.db_cursor.

    fetchone()/fetchall() answer by matching a fragment of the statement just
    run; every statement is recorded with whitespace collapsed. A statement
    containing `fail` is recorded and then raises, like a missing table:
    `error` if given (one with a MySQL errno, say), else a RuntimeError.
    """

    def __init__(self, answers=None, rows=None, rowcount=1, fail=None, error=None):
        self.answers = answers or {}
        self.rows = rows or {}
        self.rowcount = rowcount
        self.fail = fail
        self.error = error
        self.executed = []
        self.commits = 0

    def statements(self, fragment):
        return [(sql, params) for sql, params in self.executed if fragment in sql]

    def log_rows(self, game):
        """The rows written to <game>_vote_log, as dicts, in order."""
        return [dict(zip(VOTE_LOG_FIELDS, params))
                for _sql, params in self.statements(f"INSERT INTO {game}_vote_log")]

    @contextmanager
    def __call__(self):
        db = self

        class Cursor:
            rowcount = 0
            last = ""
            description = ()

            def execute(self, sql, params=None):
                self.last = " ".join(sql.split())
                self.rowcount = db.rowcount
                db.executed.append((self.last, params))
                if db.fail and db.fail in self.last:
                    raise db.error or RuntimeError(f"scripted failure: {db.fail}")

            def fetchone(self):
                return next((v for f, v in db.answers.items() if f in self.last), None)

            def fetchall(self):
                return next((v for f, v in db.rows.items() if f in self.last), [])

        class Conn:
            def commit(self):
                db.commits += 1

        yield Conn(), Cursor()


class _FakeCursor:
    """An empty database's cursor: every read finds nothing."""
    description = []
    lastrowid = 0

    def execute(self, *a, **k):
        pass

    def fetchall(self):
        return []

    def fetchone(self):
        return None

    def close(self):
        pass


class _FakeConn:
    def cursor(self):
        return _FakeCursor()

    def commit(self):
        pass

    def is_connected(self):
        return True

    def close(self):
        pass


@contextmanager
def _fake_db_cursor():
    conn = _FakeConn()
    yield conn, conn.cursor()


@pytest.fixture
def blossom_client(client, monkeypatch):
    """The test client, with Blossom's database empty. A file that uses it
    imports it from here (pytest finds a fixture by name in the module)."""
    # Stub the DB so the POST path is hermetic (no real MySQL): invalid/added
    # word lists (read through crowd.py) come back empty and the solver runs
    # on the in-memory list. The word-list memo starts empty, so no other
    # test's list leaks in.
    import crowd
    import routes.blossom as blossom
    monkeypatch.setattr(blossom, "db_cursor", _fake_db_cursor)
    monkeypatch.setattr(crowd, "db_cursor", _fake_db_cursor)
    monkeypatch.setattr(blossom, "_blossom_words", {"value": None, "expires": 0.0})
    return client


# ---------------------------------------------------------------------------
# Pages and routes: the lists and walks more than one suite uses
# ---------------------------------------------------------------------------

# Pages that render straight from code/static data (no DB required).
# tests/test_routes.py loads each one, and its route inventory test keeps
# this list and NOT_SMOKED complete between them.
GET_OK = [
    "/",
    "/wordle",
    "/antiwordle",
    "/quordle",
    "/wordiply",
    "/smush",
    "/ribbit",
    "/guess_the_phrase",
    "/chainle",
    "/circuits",
    "/typeshift",
    "/4x3",
    "/4x6",
    "/firsts",
    "/cube_clear",
    "/spelltower",
    "/bongo",
    "/semantle",
    "/connections",
    "/strands",
    "/waffle",
    "/contexto",
    "/weaver",
    "/any_word",
    "/fixer",
    "/blossom",
    "/umbra",
    "/tiltconnect4",
    "/kintsugi",
    "/thread",
    "/doghorse",
    "/dogs",
    "/about",
    "/privacy-policy",
    "/feedback",
    "/blossom_feedback",
    "/feedback_received",
    "/robots.txt",
    "/sitemap.xml",
    "/ads.txt",
]

# Public GET pages that aren't in GET_OK, each with where it is tested instead.
NOT_SMOKED = {
    "/youtube_trending": "reads the database on every load; tests/test_youtube.py",
    "/mtg": "fetches its price file on a cold load; tests/test_mtg.py",
    "/doghorse/puzzle": "the page's data call, it needs ?day=; tests/test_doghorse.py",
    "/pulse": "has a sign-in of its own; tests/test_pulse.py",
    "/pulse/state": "401 without Pulse's sign-in; tests/test_pulse.py",
    "/pulse/download": "401 without Pulse's sign-in; tests/test_pulse.py",
    "/pulse/checked": "401 without Pulse's sign-in; tests/test_pulse.py",
    "/pulse/calendar": "401 without Pulse's sign-in; tests/test_pulse.py",
    "/pulse/notes": "401 without Pulse's sign-in; tests/test_pulse.py",
    "/pulse/sw.js": "Pulse's service worker; tests/test_pulse.py",
}

# The live site, and the AdSense loader a page on it requests (tests/test_ads.py).
LIVE = "https://www.jamesapplewhite.com"
LOADER = "pagead/js/adsbygoogle.js?client="


def _needs_password(view):
    """Is this view wrapped by extensions.auth.login_required? Its wrapper
    closes over the auth object; walk the functools.wraps chain to it."""
    from extensions import auth
    fn = view
    while fn is not None:
        for cell in getattr(fn, "__closure__", None) or ():
            try:
                if cell.cell_contents is auth:
                    return True
            except ValueError:      # an empty cell
                pass
        fn = getattr(fn, "__wrapped__", None)
    return False


def _password_pages(flask_app):
    """Every GET page behind the admin password, found from the app's own
    routes the way test_routes' /jj_admin check finds them, so a new admin
    page is covered without anyone listing it. Each ETL round is filled in."""
    from data import etl_dash_queries
    rounds = sorted({d["round"] for d in etl_dash_queries.values() if "round" in d})
    pages = set()
    for rule in flask_app.url_map.iter_rules():
        if "GET" not in rule.methods or not _needs_password(flask_app.view_functions[rule.endpoint]):
            continue
        if rule.arguments == {"round"}:
            pages |= {rule.rule.replace("<int:round>", str(r)) for r in rounds}
        else:
            assert not rule.arguments, f"no way to fill in {rule.rule}"
            pages.add(rule.rule)
    return sorted(pages)


# ---------------------------------------------------------------------------
# The offensive-word list (datasets/phrase_blocklist.txt)
# ---------------------------------------------------------------------------

def listed_words():
    """The words of Weaver's list that are on the offensive-word list, lower
    case, found as the tests run: the repo is public and never spells one
    out. Hashed here on its own, not by the code under test: the list holds
    each term in upper case."""
    import hashlib
    from data import data_folder
    with open(os.path.join(data_folder, 'phrase_blocklist.txt'), encoding='utf-8') as fh:
        listed = {line.strip() for line in fh}
    with open(os.path.join(data_folder, 'weaver_words.txt'), encoding='ascii') as fh:
        words = [line.strip() for line in fh if not line.startswith('#')]
    found = [w for w in words if hashlib.sha256(w.upper().encode()).hexdigest()[:16] in listed]
    assert found, "no word matches the offensive-word list"
    return found


# ---------------------------------------------------------------------------
# The admin paste box (templates/_paste_board.html)
# ---------------------------------------------------------------------------

def assert_paste_box(client, headers, admin_path, public_path, prefix, admin_also=(), players_never=()):
    """James pastes a whole board on a board entry page and taps Fill the
    board; the public page has none of it. `prefix` is the page's id prefix
    ('cc' for Circuits); `admin_also` and `players_never` add a page's own
    hooks."""
    html = client.get(admin_path, headers=headers).get_data(as_text=True)
    for hook in (f'id="{prefix}-paste-text"', f'id="{prefix}-paste-fill"', '>Fill the board</button>',
                 '.jj-paste .jj-paste-text', 'function boardFromText(', f"wirePaste('{prefix}', boardFromText",
                 'function pasteDay(', *admin_also):
        assert hook in html, f"the board entry lost {hook}"
    html = client.get(public_path).get_data(as_text=True)
    for hook in (f'{prefix}-paste-board', f'{prefix}-paste-text', 'jj-paste', 'wirePaste', 'pasteDay',
                 'boardFromText', *players_never):
        assert hook not in html, f"players got {hook}"
