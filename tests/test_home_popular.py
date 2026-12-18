"""The home page: solvers first, and the row a first-time visitor sees, the
solvers the most people opened this week (routes/misc.py popular_paths). The
page never waits on MySQL for them, and a failed read keeps the last list."""

import contextlib
import re

import routes.misc as misc
from monitoring import alerts


class _Visits:
    """misc.db_cursor over a fake popular-solvers query."""

    def __init__(self, rows=(), down=False):
        self.rows, self.down, self.reads = list(rows), down, 0

    @contextlib.contextmanager
    def __call__(self):
        self.reads += 1
        if self.down:
            raise RuntimeError("database down")
        test = self

        class Cursor:
            def execute(self, sql, params=()):
                assert "FROM app_visits" in sql

            def fetchall(self):
                return test.rows

        yield None, Cursor()


def _chips(html):
    return re.findall(r'class="index-chip" href="([^"]+)"', html)


def test_the_page_never_waits_for_the_read(client, monkeypatch):
    visits, started = _Visits([("smush", 9)]), []
    monkeypatch.setattr(misc, "db_cursor", visits)
    monkeypatch.setattr(misc, "_spawn", started.append)
    html = client.get("/").get_data(as_text=True)
    assert _chips(html) == [] and visits.reads == 0
    # One read is started, however many pages draw meanwhile.
    client.get("/")
    assert started == [misc._read_popular]
    started[0]()
    assert _chips(client.get("/").get_data(as_text=True)) == ["/smush"]
    assert len(started) == 1


def test_the_most_opened_solvers_show_most_first(client, monkeypatch):
    rows = [("chainle", 90), ("not_a_page", 80), ("smush", 70), ("blossom", 60), ("ribbit", 50), ("4x3", 40)]
    monkeypatch.setattr(misc, "db_cursor", _Visits(rows))
    misc._read_popular()
    html = client.get("/").get_data(as_text=True)
    assert _chips(html) == ["/chainle", "/smush", "/blossom", "/ribbit"]
    assert ">Chainle</a>" in html   # "Solver" left off


def test_a_failed_read_keeps_the_last_list_and_tries_again_later(client, monkeypatch):
    monkeypatch.setattr(misc, "db_cursor", _Visits([("smush", 9)]))
    misc._read_popular()
    sent = []
    monkeypatch.setattr(alerts, "alert", lambda check, **fields: sent.append(check))
    monkeypatch.setattr(alerts, "_last_emit", {})
    monkeypatch.setattr(misc, "db_cursor", _Visits(down=True))
    misc._read_popular()
    assert sent == ["home_popular_read_failed"]
    assert _chips(client.get("/").get_data(as_text=True)) == ["/smush"]
    assert not misc._popular["reading"] and misc._popular["expires"] > 0


def test_solvers_come_first(client):
    html = client.get("/").get_data(as_text=True)
    cards = html.split('class="index-body"')[1]
    assert cards.index('class="section-label">Game Solvers') < cards.index('class="section-label">Games')
