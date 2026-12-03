"""Blossom tests - the highest-traffic page.

Covers the real POST path, the session checkbox logic, and pins the solver's
output against the committed word list. No database required: the solver and
get_filtered_blossom_words fall back to the in-memory word list, and the route
tests stub the DB cursor so the path is hermetic.
"""

import re
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from data import words_blossom
from functions import all_words

# ---------------------------------------------------------------------------
# Pure solver / scoring, run against the committed dataset.
# Pinned values are for this fixed puzzle; they change only if the word list or
# the scoring logic changes (which is exactly what we want to catch).
# ---------------------------------------------------------------------------

# Puzzle: center 't', petals 'r a i n e', bonus petal 's'  ->  {t,r,a,i,n,e,s}
MUST, MAY, PETAL = "t", "raine", "s"
REQUIRED = set("traines")
FORBIDDEN = set("abcdefghijklmnopqrstuvwxyz") - REQUIRED

EXPECTED_TOTAL = 1114
EXPECTED_PANGRAMS = sorted([
    "anestri", "antisera", "antistress", "antsier", "arenites", "arsenite",
    "arsenites", "artiness", "artinesses", "attainers", "entertainers",
    "entertains", "entrainers", "entrains", "entreaties", "errantries",
    "inertias", "instanter", "intenerates", "interstate", "interstates",
    "interstrain", "interstrains", "intrastate", "intreats", "irateness",
    "iratenesses", "itinerants", "itineraries", "itinerates", "nastier",
    "nitrates", "rainiest", "ratanies", "ratines", "reattains", "reinitiates",
    "reinstate", "reinstates", "resinate", "resinates", "resistant",
    "resistants", "restrain", "restrainer", "restrainers", "restrains",
    "restraint", "restraints", "retainers", "retains", "retinas", "retirants",
    "retrains", "retsina", "retsinas", "sanitaries", "seatrain", "seatrains",
    "stainer", "stainers", "stannaries", "stearin", "stearine", "stearines",
    "stearins", "strainer", "strainers", "straiten", "straitens", "straitness",
    "straitnesses", "tanistries", "tanneries", "tearstain", "tearstains",
    "tenantries", "ternaries", "terrains", "tertians", "trainees", "trainers",
    "transient", "transients", "tristearin", "tristearins",
])


def _solve(list_len=25):
    return all_words.filter_words_blossom_revamp(
        MUST, MAY, PETAL, list_len, words_blossom
    )


def test_blossom_solver_pinned_output():
    _table, total, show_more, pangrams = _solve()
    assert total == EXPECTED_TOTAL
    assert show_more is True
    assert sorted(pangrams) == EXPECTED_PANGRAMS


def test_blossom_solver_filtering_invariants():
    table, _total, _show_more, pangrams = _solve()

    # Words shown in the rendered table must obey the puzzle rules.
    displayed = re.findall(r"/dictionary/([a-z]+)\"", table)
    assert displayed, "expected some words in the results table"
    for word in displayed:
        assert "t" in word, f"{word} missing the center letter"
        assert not (set(word) & FORBIDDEN), f"{word} contains a forbidden letter"
        assert len(word) >= 4

    # Every pangram must actually use all seven letters.
    for word in pangrams:
        assert REQUIRED.issubset(set(word)), f"{word} is not a real pangram"


def test_the_results_hold_only_words_made_of_the_boards_letters():
    # Whatever the list holds: a letter of another alphabet is not one of the
    # board's seven, however it looks.
    odd = ["t\u0435\u0430r", "t" + "\u0436" * 9, "tr\u00e4in"]
    table, total, _more, pangrams = all_words.filter_words_blossom_revamp(
        MUST, MAY, PETAL, 25, ["train", "strain"] + odd)
    assert re.findall(r"/dictionary/([^\"]+)\"", table) == ["strain", "train"]
    assert total == 2 and pangrams == []


def test_filter_words_for_blossom_keeps_only_valid():
    sample = {"tree", "abcdefgh", "cat", "Hello!", "mississippi", "AArdvark", "12ab"}
    # kept: tree (3 unique), mississippi (4 unique), aardvark (5 unique).
    # dropped: abcdefgh (8 unique > 7), cat (<4), Hello!/12ab (not alpha).
    assert sorted(all_words.filter_words_for_blossom(sample)) == [
        "aardvark", "mississippi", "tree",
    ]


# ---------------------------------------------------------------------------
# Route / session behaviour (the real user path).
# ---------------------------------------------------------------------------

class _FakeCursor:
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


def test_blossom_post_returns_results(blossom_client):
    resp = blossom_client.post(
        "/blossom",
        data={"must_have": "t", "may_have": "raine", "petal_letter": "s"},
    )
    assert resp.status_code == 200
    assert b"Showing" in resp.data and b"words" in resp.data


def test_blossom_post_missing_fields_returns_400(client):
    # The route explicitly guards against missing form fields -> 400, not 500.
    assert client.post("/blossom", data={}).status_code == 400


def test_blossom_post_sqli_current_count_returns_400(blossom_client):
    # Scanner payloads in the numeric field must 400 cleanly, not 500 with a
    # logged traceback (this is the exact probe seen in production logs).
    resp = blossom_client.post(
        "/blossom",
        data={
            "must_have": "t", "may_have": "raine", "petal_letter": "s",
            "current_count": "25AND EXTRACTVALUE(1337,CONCAT(0x5c,0x716b767071))",
        },
    )
    assert resp.status_code == 400
    assert "error" in resp.get_json()


def test_blossom_post_non_alpha_letters_returns_400(blossom_client):
    resp = blossom_client.post(
        "/blossom",
        data={"must_have": "t'--", "may_have": "raine", "petal_letter": "s"},
    )
    assert resp.status_code == 400


def test_blossom_post_blank_current_count_still_works(blossom_client):
    # Blank current_count + load_more used to hit int('') -> 500; now it
    # falls back to the default and renders normally.
    resp = blossom_client.post(
        "/blossom",
        data={
            "must_have": "t", "may_have": "raine", "petal_letter": "s",
            "current_count": "", "load_more": "1",
        },
    )
    assert resp.status_code == 200


def test_blossom_toggle_word_round_trips_in_session(client):
    r1 = client.post("/blossom", json={"action": "toggle_word", "word": "tree"})
    assert r1.status_code == 200
    assert r1.get_json()["used_words"] == ["tree"]

    # Toggling the same word again removes it.
    r2 = client.post("/blossom", json={"action": "toggle_word", "word": "tree"})
    assert r2.get_json()["used_words"] == []


def test_blossom_reset_clears_session(client):
    client.post("/blossom", json={"action": "toggle_word", "word": "tree"})
    resp = client.get("/blossom/reset")
    assert resp.status_code == 302
    with client.session_transaction() as sess:
        assert sess.get("used_words", []) == []


# ---------------------------------------------------------------------------
# Template JS wiring. There's no JS runtime here, so these are source-order
# assertions on templates/blossom.html. They exist because the page has a single
# point of failure: every control is an inline on* handler resolved off window,
# and clicking a petal is the only way to submit the form. If init throws before
# the exports run, letters still type in (native input behaviour) but nothing
# submits, which looks exactly like "no suggestions show up".
# ---------------------------------------------------------------------------

BLOSSOM_TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "blossom.html"

INLINE_HANDLERS = [
    "handleCenterInput", "handlePetalInput", "handleKeyDown", "handleBackspace",
    "selectPetal", "showResetConfirmation", "cancelReset", "confirmReset",
    "showLoadingOverlay",
]


@pytest.fixture(scope="module")
def blossom_template():
    return BLOSSOM_TEMPLATE.read_text(encoding="utf-8")


def test_inline_handlers_exported_before_init_can_throw(blossom_template):
    # initializeHelperMode() reads sessionStorage, which throws outright on
    # browsers that block site data. Keep the window exports above it.
    risky = blossom_template.index("initializeHelperMode();")
    for name in INLINE_HANDLERS:
        exported = blossom_template.index(f"window.{name} = {name};")
        assert exported < risky, f"window.{name} is assigned after init can throw"


# Keywords that look like calls inside an on* attribute, e.g. `if(...)`.
_JS_KEYWORDS = {"if", "for", "while", "switch", "catch", "return", "typeof",
                "function", "new", "delete", "void", "in", "of"}


def _enclosing_block_is_try(lines, idx, col):
    """Walk back from lines[idx][col] to the brace that opens its enclosing
    block, and report whether that brace belongs to a `try`.

    Proximity is not sufficient: an already-closed try block a few lines above
    would read as a guard while the access sits outside it.
    """
    depth = 0
    for i in range(idx, -1, -1):
        text = lines[idx][:col] if i == idx else lines[i]
        for ch in reversed(text):
            if ch == "}":
                depth += 1
            elif ch == "{":
                if depth == 0:
                    return re.search(r"\btry\b", lines[i]) is not None
                depth -= 1
    return False


def test_every_inline_handler_in_markup_is_exported(blossom_template):
    # Every call in the attribute, not just the first: the onkeydown attributes
    # chain handleKeyDown(...) and then handleBackspace(...).
    called = set()
    for attr in re.findall(r'\son\w+\s*=\s*"([^"]*)"', blossom_template):
        called.update(re.findall(r"\b([A-Za-z_$][\w$]*)\s*\(", attr))
    called -= _JS_KEYWORDS
    exported = set(re.findall(r"window\.(\w+)\s*=", blossom_template))
    assert called, "expected inline handlers in the markup"
    assert not called - exported, (
        f"inline handlers missing from window: {sorted(called - exported)}"
    )


def test_web_storage_access_is_guarded(blossom_template):
    # sessionStorage and localStorage throw rather than returning null when a
    # browser blocks site data, and a truncated write leaves unparseable JSON.
    # Helper mode and the Invalid-box explainer are optional, so neither may be
    # allowed to abort the rest of init.
    lines = blossom_template.splitlines()
    hits = [(i, m.start(), m.group(1))
            for i, line in enumerate(lines)
            for m in re.finditer(r"\b(sessionStorage|localStorage)\.", line)]
    assert {kind for _i, _col, kind in hits} == {"sessionStorage", "localStorage"}, (
        "expected both the helper-mode and Invalid-explainer storage code"
    )
    for i, col, kind in hits:
        assert _enclosing_block_is_try(lines, i, col), (
            f"unguarded {kind} at line {i + 1}: {lines[i].strip()}"
        )


def test_blossom_show_more_button_renders_below_word_list(blossom_client):
    # A user reported being unable to find the "show more" control. It now sits
    # directly under the results table next to the "Showing N of M" count,
    # not above the flower.
    resp = blossom_client.post(
        "/blossom",
        data={"must_have": "t", "may_have": "raine", "petal_letter": "s"},
    )
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)

    assert "Show 25 more words" in html
    table_pos = html.index('class="word-results-container"')
    count_pos = html.index('class="word-count-text"')
    button_pos = html.index("Show 25 more words")
    assert table_pos < count_pos < button_pos

    # The button must submit the enclosing form1, never its own nested <form>,
    # which the HTML parser would drop while closing form1 early.
    assert html.count("<form") == 1
    assert 'formaction="/blossom#words"' in html


def test_blossom_show_more_button_hidden_when_all_words_shown(blossom_client):
    resp = blossom_client.post(
        "/blossom",
        data={
            "must_have": "t", "may_have": "raine", "petal_letter": "s",
            "current_count": "10000",
        },
    )
    assert resp.status_code == 200
    assert "Show 25 more words" not in resp.get_data(as_text=True)


def test_blossom_lists_15_words_first_then_25_more(blossom_client):
    # A short first list keeps the end of the results within reach; each
    # Show more adds BLOSSOM_LIST_STEP, and the count rides along in form1.
    from routes.blossom import BLOSSOM_LIST_FIRST, BLOSSOM_LIST_STEP
    assert (BLOSSOM_LIST_FIRST, BLOSSOM_LIST_STEP) == (15, 25)

    def rows_shown(html):
        table = html.split('class="word-results-container"')[1].split('class="word-count-row"')[0]
        return table.split('<tbody>')[1].count('<tr')

    landing = blossom_client.get("/blossom").get_data(as_text=True)
    assert 'name="current_count" value="15"' in landing

    letters = {"must_have": "t", "may_have": "raine", "petal_letter": "s"}
    html = blossom_client.post("/blossom", data=letters).get_data(as_text=True)
    assert rows_shown(html) == 15
    assert "Showing 15 of" in html
    assert 'name="current_count" value="15"' in html
    assert "Show 25 more words" in html

    html = blossom_client.post("/blossom", data=dict(letters, current_count="15", load_more="true")).get_data(as_text=True)
    assert rows_shown(html) == 40
    assert "Showing 40 of" in html
    assert 'name="current_count" value="40"' in html


# ---------------------------------------------------------------------------
# Crowd corrections: the Invalid box, the missing-word box, and the vote
# counting behind them. Every database call goes to a scripted fake. These
# writes are inline, not on the write-behind queue, so conftest's drain stub
# does not cover them - and secret_pass points at the production JawsDB.
# ---------------------------------------------------------------------------

# A full board for the pinned puzzle: center t and all six petals.
CENTER, PETALS = "t", "raines"
# Fits that board but is not a word, so it can stand in for a missing one.
NOT_LISTED = "tseniar"
PUZZLE_TAG = "t:aeinrs"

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


def _votes(players, today=0, invalid_today=1):
    """Answers for the counts the vote path makes: this player's votes in the
    last 24 hours (the recording cap), their Invalid ticks today (the
    crossing-off limit), and the word's counting players in the window."""
    return {
        "WHERE voter_hash = %s AND created_at": (today,),
        "WHERE voter_hash = %s AND vote = 'invalid'": (invalid_today,),
        "FROM blossom_word_votes v WHERE v.word": (players,),
    }


def _needed(word):
    """Players Blossom needs to remove `word`. Not crowd.remove_votes_needed:
    nastier uses all seven of the test board's letters, and a pangram takes
    more."""
    from routes.blossom import BLOSSOM_CROWD
    return BLOSSOM_CROWD.threshold(word, "invalid")


@pytest.fixture
def crowd_db(monkeypatch):
    import crowd
    import routes.blossom as blossom

    def install(answers=None, rows=None, rowcount=1, fail=None):
        db = _ScriptedDB(answers, rows, rowcount, fail)
        # The vote and admin mechanics live in crowd.py, shared with /smush;
        # the word list and feedback reads stay in routes/blossom.py.
        monkeypatch.setattr(blossom, "db_cursor", db)
        monkeypatch.setattr(crowd, "db_cursor", db)
        return db

    return install


@pytest.fixture
def fresh_word_cache(monkeypatch):
    # The vote paths read the word list through its 12-hour module memo.
    # Start each test empty so the scripted DB builds it, and never leave a
    # fake behind (monkeypatch puts the real memo back). Yields the module.
    import routes.blossom as blossom
    monkeypatch.setattr(blossom, "_blossom_words", {"value": None, "expires": 0.0})
    return blossom


def _flag(client, word):
    return client.post("/blossom", json={
        "action": "toggle_invalid", "word": word, "center": CENTER, "petals": PETALS})


def _suggest(client, word):
    return client.post("/blossom", json={
        "action": "suggest_missing", "word": word, "center": CENTER, "petals": PETALS})


def _rows(table):
    """{word: its results row} for a rendered table."""
    return {re.search(r'data-word="([a-z]+)"', row).group(1): row
            for row in table.split("</tr>") if "data-word=" in row}


def _rare_rows(words, pop, known=()):
    table, *_ = all_words.filter_words_blossom_revamp(
        MUST, MAY, PETAL, 25, words, pop=pop, known=known)
    return _rows(table)


def test_a_word_missing_from_the_popularity_list_is_marked_rare():
    rows = _rare_rows({"retains", "stainer", "tarns"}, pop={"retains": 3.0, "tarns": 0.4})
    assert "rare-flag" in rows["stainer"]
    # Any listed word is unmarked, however low its popularity.
    assert "rare-flag" not in rows["retains"] and "rare-flag" not in rows["tarns"]


def test_a_word_blossom_is_known_to_take_is_never_marked_rare():
    rows = _rare_rows({"retains", "stainer"}, pop={}, known={"stainer"})
    assert "rare-flag" in rows["retains"] and "rare-flag" not in rows["stainer"]


def test_a_rare_pangram_keeps_its_flower_and_its_row_style():
    rows = _rare_rows({"retains", "tarns"}, pop={})
    assert "<td>🌸" in rows["retains"] and "rare-flag" in rows["retains"]
    assert 'class="pangram-row"' in rows["retains"]
    assert "🌸" not in rows["tarns"] and "pangram-row" not in rows["tarns"]
    for row in rows.values():
        assert ">Yes" not in row and ">No" not in row


def test_the_rare_mark_never_names_the_word():
    # Helper Mode masks the words, and leaves this cell alone.
    assert "{" not in all_words.BLOSSOM_RARE_FLAG
    for word, row in _rare_rows({"retains", "stainer"}, pop={}).items():
        flag = re.search(r'<button[^>]*class="rare-flag".*?</button>', row).group(0)
        assert flag == all_words.BLOSSOM_RARE_FLAG and word not in flag.lower()
        # Inside form1: anything but type="button" would submit it.
        assert 'type="button"' in flag


def test_without_popularity_nothing_is_marked():
    table, *_ = all_words.filter_words_blossom_revamp(MUST, MAY, PETAL, 25, {"stainer"})
    assert "rare-flag" not in table


def test_the_page_marks_rare_words_but_not_added_ones(client, monkeypatch, fresh_word_cache):
    # "tserins" isn't a word at all, so it can only be on the page because it
    # was added, and "stainer" is made unlisted here.
    import crowd

    class Cursor(_FakeCursor):
        def execute(self, sql, params=None):
            self.sql = sql

        def fetchall(self):
            return [("tserins",)] if "_added_words" in self.sql else []

    @contextmanager
    def db():
        yield _FakeConn(), Cursor()

    monkeypatch.setattr(fresh_word_cache, "db_cursor", _fake_db_cursor)
    monkeypatch.setattr(crowd, "db_cursor", db)
    monkeypatch.setattr(fresh_word_cache, "words_blossom", {"stainer", "retains"})
    monkeypatch.setattr(fresh_word_cache, "word_pop", {"retains": 3.0})
    html = client.post("/blossom", data={
        "must_have": "t", "may_have": "raine", "petal_letter": "s"}).get_data(as_text=True)
    rows = _rows(html[html.index("<table"):html.index("</table>")])
    assert {w: "rare-flag" in row for w, row in rows.items()} == {
        "stainer": True, "retains": False, "tserins": False}
    assert "⚠ marks rare words" in html


def test_results_table_has_an_invalid_box_on_every_row(blossom_client):
    resp = blossom_client.post(
        "/blossom",
        data={"must_have": "t", "may_have": "raine", "petal_letter": "s"},
    )
    from routes.blossom import BLOSSOM_LIST_FIRST
    html = resp.get_data(as_text=True)
    assert "<th>Invalid</th>" in html
    assert html.count('class="word-checkbox"') == BLOSSOM_LIST_FIRST
    assert html.count('class="invalid-checkbox"') == BLOSSOM_LIST_FIRST
    # The hint sits above the table, so it is read before the first tap.
    assert html.index('class="invalid-hint"') < html.index('<table')
    assert "Tried a word and Blossom rejected it? Tick its Invalid box." in html
    # Votes carry the letters this table was built from, not the live petals.
    assert 'data-center="t" data-petals="raine"' in html


def test_words_this_player_flagged_render_ticked(blossom_client):
    with blossom_client.session_transaction() as sess:
        sess["invalid_words"] = ["nastier"]
    resp = blossom_client.post(
        "/blossom",
        data={"must_have": "t", "may_have": "raine", "petal_letter": "s",
              "current_count": "10000"},
    )
    html = resp.get_data(as_text=True)
    assert 'data-word="nastier" aria-label="Blossom rejected nastier" checked>' in html
    assert 'data-word="retains" aria-label="Blossom rejected retains" >' in html


def test_toggle_invalid_round_trips_in_session(client, crowd_db, fresh_word_cache):
    db = crowd_db(_votes(players=1))
    first = _flag(client, "nastier")
    assert first.status_code == 200
    assert first.get_json() == {"status": "success", "invalid_words": ["nastier"]}
    assert db.statements("INSERT INTO blossom_word_votes")

    second = _flag(client, "nastier")
    assert second.get_json()["invalid_words"] == []
    assert db.statements("DELETE FROM blossom_word_votes WHERE word = %s AND vote = %s AND voter_hash")


def test_one_player_short_changes_nothing(client, crowd_db, fresh_word_cache):
    db = crowd_db(_votes(players=_needed("nastier") - 1))
    assert _flag(client, "nastier").status_code == 200
    assert not db.statements("INSERT INTO blossom_invalid_words")


def test_the_deciding_player_removes_the_word_for_everyone(client, crowd_db, fresh_word_cache):
    db = crowd_db(_votes(players=_needed("nastier")))
    resp = _flag(client, "nastier")
    # The deciding vote gets exactly the reply any other vote gets: players
    # are never told the threshold, or that theirs was the one that tipped it.
    assert resp.get_json() == {"status": "success", "invalid_words": ["nastier"]}

    [(sql, params)] = db.statements("INSERT INTO blossom_invalid_words")
    assert "'crowd'" in sql and params[0] == "nastier"
    # Votes the other way are cleared, so one more can't flip it straight back.
    assert ("DELETE FROM blossom_word_votes WHERE word = %s AND vote = %s",
            ("nastier", "missing")) in db.executed
    # The next solve rebuilds the list rather than serving the cached one.
    assert fresh_word_cache._blossom_words["expires"] == 0.0


def test_a_pangram_needs_five_players_however_rare(client, crowd_db, fresh_word_cache, monkeypatch):
    # James's call, 2026-10-28, as on Smush: pangrams top the results and
    # draw the most stray ticks, so the rare-word discount skips them.
    import crowd
    from routes.blossom import BLOSSOM_CROWD
    assert set("nastier") == set(CENTER + PETALS)
    monkeypatch.setattr(crowd, "word_pop", {"nastier": 1.2})
    assert crowd.remove_votes_needed("nastier") == 3
    assert BLOSSOM_CROWD.threshold("nastier", "invalid") == crowd.CROWD_REMOVE_VOTES == 5
    db = crowd_db(_votes(players=4))
    _flag(client, "nastier")
    assert not db.statements("INSERT INTO blossom_invalid_words")

    with client.session_transaction() as sess:
        sess["invalid_words"] = []
    db = crowd_db(_votes(players=5))
    _flag(client, "nastier")
    assert db.statements("INSERT INTO blossom_invalid_words")
    vote, applied = db.log_rows("blossom")
    assert vote["needed"] == applied["needed"] == 5

    # Unticking counts the same way: 4 left puts it back.
    db = crowd_db(_votes(players=4))
    _flag(client, "nastier")
    assert db.statements("DELETE FROM blossom_invalid_words WHERE word = %s AND source = 'crowd'")


def test_only_a_pangram_skips_the_rare_word_discount(monkeypatch):
    import crowd
    from routes.blossom import BLOSSOM_CROWD
    monkeypatch.setattr(crowd, "word_pop", {"nastier": 1.2, "tisane": 1.2})
    # tisane fits the same board but leaves out its R.
    assert BLOSSOM_CROWD.threshold("tisane", "invalid") == 3
    assert BLOSSOM_CROWD.threshold("nastier", "invalid") == 5
    # Adding a word doesn't depend on either.
    assert BLOSSOM_CROWD.threshold("nastier", "missing") == crowd.CROWD_ADD_VOTES


def test_solves_share_one_word_list(fresh_word_cache, monkeypatch):
    # The memo hands every solve the same set: no per-request copy (the
    # SimpleCache it replaced unpickled ~9 MB of strings per solve). With no
    # corrections that set is data.py's list itself.
    import crowd
    import data
    monkeypatch.setattr(crowd, "db_cursor", _fake_db_cursor)
    first = fresh_word_cache.get_filtered_blossom_words()
    assert fresh_word_cache.get_filtered_blossom_words() is first
    assert first is data.words_blossom


def test_a_db_blip_keeps_the_last_good_list(fresh_word_cache, monkeypatch):
    good = {"corrected"}
    fresh_word_cache._blossom_words.update(value=good, expires=0.0)   # due a refresh

    @contextmanager
    def down():
        raise RuntimeError("db down")
        yield  # pragma: no cover

    monkeypatch.setattr("crowd.db_cursor", down)
    assert fresh_word_cache.get_filtered_blossom_words() is good
    # ...and retries in 5 minutes, not 12 hours.
    assert fresh_word_cache._blossom_words["expires"] < time.time() + 301


def test_the_crowd_never_reverses_your_own_entry(client, crowd_db, fresh_word_cache):
    answers = _votes(players=9)
    answers["SELECT source FROM blossom_added_words"] = ("admin",)
    db = crowd_db(answers)
    _flag(client, "nastier")
    assert not db.statements("INSERT INTO blossom_invalid_words")


def test_the_crowd_can_reverse_its_own_change(client, crowd_db, fresh_word_cache):
    answers = _votes(players=_needed("nastier"))
    answers["SELECT source FROM blossom_added_words"] = ("crowd",)
    db = crowd_db(answers)
    _flag(client, "nastier")
    assert db.statements("DELETE FROM blossom_added_words WHERE word = %s AND source = 'crowd'")
    assert db.statements("INSERT INTO blossom_invalid_words")


def test_votes_past_the_daily_cap_are_ignored(client, crowd_db, fresh_word_cache):
    from crowd import CROWD_MAX_VOTES_PER_DAY
    db = crowd_db(_votes(players=99, today=CROWD_MAX_VOTES_PER_DAY))
    resp = _flag(client, "nastier")
    # The player's own row still strikes out; the vote just isn't counted.
    assert resp.get_json()["invalid_words"] == ["nastier"]
    assert not db.statements("INSERT INTO blossom_word_votes")
    assert not db.statements("INSERT INTO blossom_invalid_words")


def test_only_a_result_on_this_board_gets_a_vote(client, crowd_db, fresh_word_cache):
    db = crowd_db(_votes(players=99))
    # zebra can't be made from these letters, so no one could have been shown it.
    assert _flag(client, "zebra").get_json()["invalid_words"] == ["zebra"]
    assert not db.statements("INSERT INTO blossom_word_votes")


def test_unticking_the_deciding_vote_puts_the_word_back(client, crowd_db, fresh_word_cache):
    with client.session_transaction() as sess:
        sess["invalid_words"] = ["nastier"]
    fresh_word_cache._blossom_words.update(value={"stale"}, expires=time.time() + 3600)
    db = crowd_db(_votes(players=_needed("nastier") - 1))     # what's left once this vote is gone
    _flag(client, "nastier")
    assert db.statements("DELETE FROM blossom_invalid_words WHERE word = %s AND source = 'crowd'")
    assert fresh_word_cache._blossom_words["expires"] == 0.0


def test_a_player_crossing_words_off_does_not_count(client, crowd_db, fresh_word_cache):
    # More than CROWD_MAX_INVALID_PER_DAY ticks in a day reads as using
    # Invalid like Used. The vote is still recorded, for calibrating the limit
    # later, but changes nothing however many other players agree.
    from crowd import CROWD_MAX_INVALID_PER_DAY
    db = crowd_db(_votes(players=99, invalid_today=CROWD_MAX_INVALID_PER_DAY + 1))
    assert _flag(client, "nastier").status_code == 200
    assert db.statements("INSERT INTO blossom_word_votes")
    assert not db.statements("INSERT INTO blossom_invalid_words")


def test_passing_the_limit_puts_back_what_their_earlier_ticks_removed(
        client, crowd_db, fresh_word_cache):
    # Their earlier ticks today may have helped remove words before they
    # passed the limit. Once they do, any of those words left without enough
    # counting players goes back on the list.
    from crowd import CROWD_MAX_INVALID_PER_DAY
    db = crowd_db(
        _votes(players=_needed("nastier") - 1, invalid_today=CROWD_MAX_INVALID_PER_DAY + 1),
        rows={"SELECT word FROM blossom_word_votes WHERE voter_hash": [("retains",), ("nastier",)]},
    )
    _flag(client, "nastier")
    put_back = db.statements("DELETE FROM blossom_invalid_words WHERE word = %s AND source = 'crowd'")
    assert sorted(params[0] for _sql, params in put_back) == ["nastier", "retains"]
    assert not db.statements("INSERT INTO blossom_invalid_words")
    # The list the next solve sees is rebuilt, not the cached one.
    assert fresh_word_cache._blossom_words["expires"] == 0.0


def test_only_invalid_counts_apply_the_daily_limit(client, crowd_db, fresh_word_cache):
    # The fake can't run SQL, so pin the shape: Invalid counts skip any vote
    # whose player went over the limit that day; missing-word counts don't.
    from crowd import CROWD_MAX_INVALID_PER_DAY
    db = crowd_db(_votes(players=1))
    _flag(client, "nastier")
    _suggest(client, NOT_LISTED)
    invalid_count, missing_count = db.statements("FROM blossom_word_votes v WHERE v.word")
    assert "DATE(v.created_at)" in invalid_count[0]
    assert invalid_count[1][-1] == CROWD_MAX_INVALID_PER_DAY
    assert "DATE(v.created_at)" not in missing_count[0]


def test_unticking_a_vote_that_never_counted_changes_nothing(client, crowd_db, fresh_word_cache):
    with client.session_transaction() as sess:
        sess["invalid_words"] = ["nastier"]
    db = crowd_db(_votes(players=0), rowcount=0)     # no vote of theirs to delete
    _flag(client, "nastier")
    assert not db.statements("DELETE FROM blossom_invalid_words")


@pytest.mark.parametrize("word, players, expected, adds", [
    ("tazzt", 0, "not_in_puzzle", False),     # z isn't on this board
    ("rain", 0, "not_in_puzzle", False),      # no center letter
    ("nastier", 0, "already_listed", False),
    (NOT_LISTED, 2, "recorded", False),
    # The vote that adds the word gets the same reply as one that doesn't.
    (NOT_LISTED, 3, "recorded", True),
])
def test_suggest_missing_outcomes(client, crowd_db, fresh_word_cache, word, players, expected, adds):
    assert NOT_LISTED not in words_blossom
    db = crowd_db(_votes(players=players))
    resp = _suggest(client, word)
    assert resp.status_code == 200
    assert resp.get_json() == {"status": "success", "result": expected}
    assert bool(db.statements("INSERT INTO blossom_added_words")) == adds


def test_third_player_adds_a_missing_word(client, crowd_db, fresh_word_cache):
    db = crowd_db(_votes(players=3))
    assert _suggest(client, NOT_LISTED).get_json()["result"] == "recorded"
    [(sql, params)] = db.statements("INSERT INTO blossom_added_words")
    assert "'crowd'" in sql and params[0] == NOT_LISTED
    assert ("DELETE FROM blossom_word_votes WHERE word = %s AND vote = %s",
            (NOT_LISTED, "invalid")) in db.executed


def test_a_word_you_removed_is_never_added_back_by_players(client, crowd_db, fresh_word_cache):
    answers = _votes(players=9)
    answers["SELECT source FROM blossom_invalid_words"] = ("admin",)
    db = crowd_db(answers)
    assert _suggest(client, NOT_LISTED).get_json()["result"] == "recorded"
    assert not db.statements("INSERT INTO blossom_added_words")


def test_json_that_is_not_an_object_is_a_400_not_a_500(client):
    # get_json() used to raise BadRequest inside the route's broad except,
    # which logged a traceback and answered 500.
    assert client.post("/blossom", data="{not json",
                       content_type="application/json").status_code == 400
    assert client.post("/blossom", json=["toggle_word"]).status_code == 400


@pytest.mark.parametrize("payload", [
    {"action": "toggle_invalid", "word": "nastier", "center": "t", "petals": "rai"},
    {"action": "toggle_invalid", "word": "nas", "center": "t", "petals": "raines"},
    {"action": "toggle_invalid", "word": "nastier", "center": 7, "petals": "raines"},
    {"action": "suggest_missing", "word": "nast1er", "center": "t", "petals": "raines"},
    {"action": "suggest_missing", "word": ["nastier"], "center": "t", "petals": "raines"},
    # Letters of other alphabets: in the word, the petals or the center.
    {"action": "suggest_missing", "word": "t\u0436\u0436\u0436", "center": "t",
     "petals": "\u0436\u0437\u0438\u0439\u043a\u043b"},
    {"action": "suggest_missing", "word": "nasti\u00e9r", "center": "t", "petals": "raines"},
    {"action": "toggle_invalid", "word": "nastier", "center": "\u0442", "petals": "raines"},
    {"action": "toggle_invalid", "word": "nastier", "center": "t", "petals": "raine\u0455"},
])
def test_malformed_votes_are_a_400_and_touch_nothing(client, crowd_db, payload):
    db = crowd_db()
    assert client.post("/blossom", json=payload).status_code == 400
    assert not db.executed


def _admin_headers(monkeypatch):
    import base64
    import config
    monkeypatch.setattr(config, "ADMIN_USERNAME", "test-user")
    monkeypatch.setattr(config, "GOOGLE_FORM_PASS", "test-pass")
    token = base64.b64encode(b"test-user:test-pass").decode()
    return {"Authorization": f"Basic {token}"}


def test_your_add_is_final(client, crowd_db, monkeypatch):
    db = crowd_db()
    resp = client.post("/add_word", data={"word": "Nastier", "word_type": "invalid"},
                       headers=_admin_headers(monkeypatch))
    assert resp.status_code == 302
    [(sql, _params)] = db.statements("INSERT INTO blossom_invalid_words")
    assert "ON DUPLICATE KEY UPDATE source = 'admin'" in sql
    assert ("DELETE FROM blossom_added_words WHERE word = %s", ("nastier",)) in db.executed
    assert ("DELETE FROM blossom_word_votes WHERE word = %s", ("nastier",)) in db.executed


def test_remove_is_a_clean_undo(client, crowd_db, monkeypatch):
    db = crowd_db()
    resp = client.post("/remove_word", data={"word": "figuline", "word_type": "invalid"},
                       headers=_admin_headers(monkeypatch))
    assert resp.status_code == 302
    assert ("DELETE FROM blossom_invalid_words WHERE word = %s", ("figuline",)) in db.executed
    assert ("DELETE FROM blossom_word_votes WHERE word = %s", ("figuline",)) in db.executed


def test_admin_page_shows_who_made_each_change(client, crowd_db, monkeypatch):
    from datetime import datetime
    when = datetime(2026, 9, 30, 8, 0)
    crowd_db(rows={
        "FROM blossom_invalid_words": [("figuline", when, "crowd"), ("yatagan", when, "admin")],
    })
    resp = client.get("/blossom_admin", headers=_admin_headers(monkeypatch))
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert '<td class="by-crowd">crowd</td>' in html
    assert '<td class="by-admin">you</td>' in html


def test_admin_page_shows_word_popularity(client, crowd_db, monkeypatch):
    from datetime import datetime
    when = datetime(2026, 9, 30, 8, 0)
    monkeypatch.setattr("crowd.word_pop", {"figuline": 0.84, "nastier": 3.4})
    crowd_db(rows={
        "FROM blossom_invalid_words": [("figuline", when, "crowd"), ("yatagan", when, "admin")],
        "FROM blossom_word_votes v": [("nastier", "invalid", 3, when, "waiting", when, None)],
    })
    html = client.get("/blossom_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "<th>Popularity</th>" in html
    assert '<td class="">3.4</td>' in html
    assert '<td class="pop-rare">0.8</td>' in html
    assert '<td class="pop-none">none</td>' in html


def test_admin_needed_column_counts_a_pangram_at_five(client, crowd_db, monkeypatch):
    from datetime import datetime
    when = datetime(2026, 10, 28, 8, 0)
    monkeypatch.setattr("crowd.word_pop", {"nastier": 1.2, "tisane": 1.2})
    crowd_db(rows={
        "FROM blossom_word_votes v": [("nastier", "invalid", 3, when, "waiting", when, PUZZLE_TAG),
                                      ("tisane", "invalid", 2, when, "waiting", when, PUZZLE_TAG)],
    })
    html = client.get("/blossom_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert re.search(r"<td>3</td>\s*<td>5</td>", html)     # nastier, a rare pangram
    assert re.search(r"<td>2</td>\s*<td>3</td>", html)     # tisane, just rare
    assert "A pangram (all seven letters) takes 5, however rare." in html


def test_admin_needs_the_password(client, crowd_db):
    crowd_db()
    assert client.get("/blossom_admin").status_code == 401
    assert client.post("/add_word", data={"word": "figuline"}).status_code == 401
    assert client.post("/remove_word", data={"word": "figuline"}).status_code == 401


def test_admin_page_shows_player_reports(client, crowd_db, monkeypatch):
    from datetime import datetime
    when = datetime(2026, 10, 4, 8, 0)
    crowd_db(rows={
        "FROM blossom_word_votes v": [("nastier", "invalid", 3, when, "waiting", when, "f:egilnu"),
                                      (NOT_LISTED, "missing", 1, when, "waiting", when, "f:egilnu"),
                                      ("figuline", "invalid", 5, when, "removed (crowd)", when, "f:egilnu")],
        "FROM feedback_blossom": [(1, when, "missing", "yatagan")],
    })
    resp = client.get("/blossom_admin", headers=_admin_headers(monkeypatch))
    html = resp.get_data(as_text=True)
    assert resp.status_code == 200
    assert "Player Reports, last 7 days" in html
    # Each open report gets both buttons; the settled one is hidden by default.
    assert html.count("Remove now") == 2
    assert html.count("Add now") == 2
    assert "removed (crowd)" not in html
    assert "1 settled report hidden" in html
    # The old report form's submissions are still there.
    assert "yatagan" in html


def test_admin_page_has_game_links_and_no_dropdown(client, crowd_db, monkeypatch):
    crowd_db()
    html = client.get("/blossom_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "<select" not in html
    assert 'data-choice="missing"' in html and "Add missing word" in html
    assert 'id="word-submit" disabled' in html
    assert 'target="_blank"' in html and "Open Blossom Game" in html


def test_admin_add_without_a_choice_changes_nothing(client, crowd_db, monkeypatch):
    db = crowd_db()
    resp = client.post("/add_word", data={"word": "nastier"}, headers=_admin_headers(monkeypatch))
    assert resp.status_code == 302 and "error=Choose" in resp.headers["Location"]
    assert not db.executed


def test_admin_rejects_a_non_word(client, crowd_db, monkeypatch):
    db = crowd_db()
    resp = client.post("/add_word", data={"word": "drop table", "word_type": "invalid"},
                       headers=_admin_headers(monkeypatch))
    assert resp.status_code == 302 and "error=" in resp.headers["Location"]
    assert not db.executed


def test_admin_board_search_and_green_reports(client, crowd_db, monkeypatch):
    # The shared mechanics are tested in full in test_smush_crowd.py; this
    # pins Blossom's wiring of them.
    from datetime import datetime
    when = datetime(2026, 10, 4, 8, 0)
    crowd_db(rows={
        "FROM blossom_word_votes v": [("nastier", "invalid", 3, when, "waiting", when, "f:egilnu"),
                                      (NOT_LISTED, "missing", 1, when, "waiting", when, "f:egilnu"),
                                      ("tisane", "invalid", 1, when, "waiting", when, "t:aeinrs")],
    })
    html = client.get("/blossom_admin?q=f:egilnu", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "<strong>nastier</strong>" in html and "<strong>tisane</strong>" not in html
    assert '<td class="report-missing">missing</td>' in html
    assert '<td class="">invalid</td>' in html
    # The word form, Today's Board's Approve form, the 2 rows, and the Bulk
    # Words form.
    assert html.count('<input type="hidden" name="q" value="f:egilnu">') == 5


def test_admin_actions_keep_the_search(client, crowd_db, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    crowd_db()
    resp = client.post("/add_word", headers=_admin_headers(monkeypatch),
                       data={"word": "nastier", "word_type": "invalid", "q": "f:egilnu", "tab": "reports"})
    assert resp.status_code == 302
    location = urlsplit(resp.headers["Location"])
    assert location.path == "/blossom_admin"
    assert parse_qs(location.query) == {"q": ["f:egilnu"], "tab": ["reports"],
                                        "success": ["nastier removed from the word list"]}


# The vote log. The mechanics are crowd.py's, shared with /smush and tested
# in full in test_smush_crowd.py; these pin Blossom's own wiring.

def _flag_from(client, word, mode):
    return client.post("/blossom", json={
        "action": "toggle_invalid", "word": word, "center": CENTER, "petals": PETALS, "mode": mode})


def test_an_invalid_tick_is_logged_with_its_mode(client, crowd_db, fresh_word_cache):
    db = crowd_db(_votes(players=1))
    _flag_from(client, "nastier", "helper")
    [row] = db.log_rows("blossom")
    assert (row["event"], row["word"], row["vote"], row["puzzle"], row["mode"]) == (
        "vote", "nastier", "invalid", PUZZLE_TAG, "helper")
    assert row["voter_hash"] and row["players"] == 1


def test_unticking_logs_the_retract_with_its_mode(client, crowd_db, fresh_word_cache):
    with client.session_transaction() as sess:
        sess["invalid_words"] = ["nastier"]
    db = crowd_db(_votes(players=99))
    _flag_from(client, "nastier", "normal")
    [row] = db.log_rows("blossom")
    assert (row["event"], row["puzzle"], row["mode"]) == ("retract", PUZZLE_TAG, "normal")


@pytest.mark.parametrize("sent, logged", [
    ("normal", "normal"), ("helper", "helper"),
    (None, None),           # a page loaded before it started saying
    ("all8", None),
])
def test_a_missing_word_is_logged_with_its_mode_never_refused(client, crowd_db, fresh_word_cache,
                                                              sent, logged):
    db = crowd_db(_votes(players=1))
    body = {"action": "suggest_missing", "word": NOT_LISTED, "center": CENTER, "petals": PETALS}
    if sent is not None:
        body["mode"] = sent
    assert client.post("/blossom", json=body).get_json() == {"status": "success", "result": "recorded"}
    [row] = db.log_rows("blossom")
    assert (row["vote"], row["mode"]) == ("missing", logged)


def test_admin_changes_are_logged_with_the_votes_they_cleared(client, crowd_db, monkeypatch):
    db = crowd_db(rowcount=2)
    client.post("/add_word", data={"word": "Nastier", "word_type": "invalid"},
                headers=_admin_headers(monkeypatch))
    client.post("/remove_word", data={"word": "figuline", "word_type": "missing"},
                headers=_admin_headers(monkeypatch))
    assert [(r["event"], r["word"], r["vote"], r["detail"]) for r in db.log_rows("blossom")] == [
        ("admin_set", "nastier", "invalid", "2"), ("admin_remove", "figuline", "missing", "2")]


def test_a_failing_log_costs_neither_the_vote_nor_the_admin_change(
        client, crowd_db, fresh_word_cache, monkeypatch, capsys):
    from monitoring import alerts
    alerts.reset_throttle()
    db = crowd_db(_votes(players=1), fail="INSERT INTO blossom_vote_log")
    assert _flag(client, "nastier").get_json()["invalid_words"] == ["nastier"]
    assert db.statements("INSERT INTO blossom_word_votes") and db.commits == 1
    resp = client.post("/remove_word", data={"word": "figuline", "word_type": "invalid"},
                       headers=_admin_headers(monkeypatch))
    assert resp.status_code == 302 and "error=" not in resp.headers["Location"]
    assert db.commits == 2
    out = capsys.readouterr().out
    assert "check=blossom_vote_log_failed" in out
    assert "check=blossom_vote_failed" not in out


def test_votes_say_which_mode_they_came_from(blossom_template):
    # Helper Mode masks the words but keeps the Invalid box.
    assert blossom_template.count("mode: voteMode() })") == 2
    assert "return isHelperMode ? 'helper' : 'normal';" in blossom_template


def test_an_invalid_tick_asks_before_it_reports(blossom_template):
    # James, 2026-10-28, as on Smush: Used and Invalid both strike a row, so
    # players ticked Invalid on words they had played. A tick reports only
    # once the player says Blossom rejected the word; unticking stays one tap.
    wiring = re.search(r"querySelectorAll\('\.invalid-checkbox'\)\.forEach\(checkbox => \{(.*?)\n  \}\);",
                       blossom_template, re.S).group(1)
    assert re.search(r"addEventListener\('click', function\(e\) \{\s*if \(this\.checked\) \{\s*"
                     r"e\.preventDefault\(\);\s*askInvalid\(this\);", wiring)
    assert re.search(r"addEventListener\('change', function\(\) \{\s*handleInvalidChange\(this\);", wiring)
    for answer in ("Did Blossom reject ' + named + '?",
                   '<button type="button" class="confirm-refused">✗ Blossom rejected it</button>',
                   '<button type="button" class="confirm-played">✓ I played it</button>',
                   '<button type="button" class="confirm-cancel">Cancel</button>'):
        assert answer in blossom_template
    # Helper Mode masks the words, so the question can't spell one out.
    assert "const named = isHelperMode ? 'this word' : word.toUpperCase();" in blossom_template


def test_players_are_never_told_the_vote_counts(client, blossom_client):
    # James's call: knowing how many votes a change takes is the first thing
    # anyone gaming this would want, so no player-facing page says it - not
    # the FAQ, not the toast and box messages, not a JS constant in the source.
    import json
    pages = [
        client.get("/blossom").get_data(as_text=True),
        blossom_client.post(
            "/blossom", data={"must_have": "t", "may_have": "raine", "petal_letter": "s"},
        ).get_data(as_text=True),
    ]
    for html in pages:
        lowered = html.lower()
        for hint in ("crowd_remove_votes", "crowd_add_votes", "different players",
                     "another player", "players flag", "players agreed",
                     "for everyone"):
            assert hint not in lowered, f"page hints at the threshold: {hint!r}"
        assert "take every report into account" in html
        blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        parsed = [json.loads(block) for block in blocks]
        assert any(block.get("@type") == "FAQPage" for block in parsed)


# client_ip: whose address a vote belongs to.
CF_EDGE_V4 = "162.158.10.20"         # inside Cloudflare's 162.158.0.0/15
CF_EDGE_V6 = "2400:cb00:2048::1"     # inside 2400:cb00::/32


@pytest.mark.parametrize("headers, remote, expected", [
    # Through Cloudflare: Heroku appends the edge; the visitor is in CF-Connecting-IP.
    ({"X-Forwarded-For": f"198.51.100.7, {CF_EDGE_V4}", "CF-Connecting-IP": "198.51.100.7"},
     "10.0.0.1", "198.51.100.7"),
    ({"X-Forwarded-For": CF_EDGE_V6, "CF-Connecting-IP": "2001:db8:1:2::5"},
     "10.0.0.1", "2001:db8:1:2::5"),
    # Straight to the herokuapp.com origin: CF-Connecting-IP is whatever the
    # caller typed, so the hop Heroku saw is the answer.
    ({"X-Forwarded-For": "1.2.3.4, 203.0.113.9", "CF-Connecting-IP": "198.51.100.7"},
     "10.0.0.1", "203.0.113.9"),
    # Local runs and tests: no proxy headers at all.
    ({}, "127.0.0.1", "127.0.0.1"),
    # A Cloudflare hop with no usable visitor header falls back to the hop.
    ({"X-Forwarded-For": CF_EDGE_V4, "CF-Connecting-IP": "garbage"}, "10.0.0.1", CF_EDGE_V4),
    ({"X-Forwarded-For": "not-an-ip"}, "10.0.0.1", ""),
])
def test_client_ip(flask_app, headers, remote, expected):
    from helpers import client_ip
    with flask_app.test_request_context("/", headers=headers,
                                        environ_base={"REMOTE_ADDR": remote}):
        assert client_ip() == expected


def _voter(flask_app, ip):
    from routes.blossom import voter_hash
    with flask_app.test_request_context("/", environ_base={"REMOTE_ADDR": ip}):
        return voter_hash()


def test_voter_hash_counts_one_ipv6_64_as_one_player(flask_app):
    # Privacy extensions rotate the low 64 bits, so a phone on IPv6 would
    # otherwise count as a new player every day.
    one = _voter(flask_app, "2001:db8:1:2::5")
    assert _voter(flask_app, "2001:db8:1:2:aaaa:bbbb:cccc:dddd") == one
    assert _voter(flask_app, "2001:db8:1:3::5") != one
    assert _voter(flask_app, "::ffff:198.51.100.7") == _voter(flask_app, "198.51.100.7")
    assert _voter(flask_app, "198.51.100.7") != _voter(flask_app, "198.51.100.8")
    assert "198.51.100.7" not in _voter(flask_app, "198.51.100.7")


# /blossom_admin's Bulk Words tab: the mechanics are crowd.py's, tested with
# Smush's in tests/test_smush_crowd.py; here, that Blossom's own tables get
# them.

def test_bulk_words_change_blossoms_own_tables(client, crowd_db, monkeypatch):
    db = crowd_db()
    resp = client.post("/blossom_admin/bulk_words", headers=_admin_headers(monkeypatch),
                       data={"words": "FIGULINE|YATAGAN", "word_type": "missing", "tab": "bulk"})
    assert resp.status_code == 302
    assert "success=2+words+added+to+the+word+list" in resp.headers["Location"]
    [(_sql, params)] = db.statements("INSERT INTO blossom_added_words")
    assert params == ["figuline", "yatagan"]
    assert db.statements("DELETE FROM blossom_invalid_words WHERE word IN")
    assert db.statements("DELETE FROM blossom_word_votes WHERE word IN")
    assert not db.statements("smush_")


def test_bulk_words_needs_the_password(client, crowd_db):
    db = crowd_db()
    assert client.post("/blossom_admin/bulk_words",
                       data={"words": "FIGULINE", "word_type": "invalid"}).status_code == 401
    assert not db.executed


def test_the_bulk_tab_is_blossoms_last(client, crowd_db, monkeypatch):
    crowd_db()
    html = client.get("/blossom_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert re.findall(r"showTab\(event, '(\w+)'\)", html)[-3:] == ["feedback", "words", "bulk"]
    assert 'action="/blossom_admin/bulk_words"' in html
    assert "the Blossom word list" in html
