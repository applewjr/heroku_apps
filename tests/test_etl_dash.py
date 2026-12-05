"""/etl_dash: named rounds, readable tables, and every panel shown - even a
broken one, which used to vanish from the page without a word."""

import contextlib
from decimal import Decimal

import pytest

from test_blossom import _admin_headers


class _Cursor:
    """Answers each panel's `SELECT * FROM <view>` with canned (columns,
    rows). A view named in `broken` raises, the way a view that hasn't been
    created yet does."""

    def __init__(self, tables, broken=()):
        self.tables, self.broken = tables, broken
        self.description, self._rows = None, []

    def execute(self, sql, params=None):
        view = sql.split('FROM')[-1].strip(' ;')
        if view in self.broken:
            raise RuntimeError(f"Table '{view}' doesn't exist")
        columns, self._rows = self.tables.get(view, (['n'], [(1,)]))
        self.description = [(c,) for c in columns]

    def fetchall(self):
        return self._rows


@pytest.fixture
def dash_db(monkeypatch):
    import routes.dashboards as dashboards

    def install(tables=None, broken=()):
        cursor = _Cursor(tables or {}, broken)

        @contextlib.contextmanager
        def fake_cursor():
            yield None, cursor

        monkeypatch.setattr(dashboards, 'db_cursor', fake_cursor)
        return cursor
    return install


def _get(client, monkeypatch, path):
    resp = client.get(path, headers=_admin_headers(monkeypatch))
    return resp.status_code, resp.get_data(as_text=True)


def test_every_round_renders_under_its_name(client, monkeypatch, dash_db):
    from data import ETL_ROUND_NAMES
    from routes.dashboards import get_valid_rounds
    dash_db()
    rounds = sorted(get_valid_rounds())
    assert rounds == sorted(ETL_ROUND_NAMES), 'every round in the YAML should have a name'
    for r in rounds:
        status, html = _get(client, monkeypatch, f'/etl_dash/{r}')
        assert status == 200
        # Every round is one tap away, and the one in view is marked.
        for other, name in ETL_ROUND_NAMES.items():
            assert f'href="/etl_dash/{other}"' in html
            assert name in html
        assert f'class="round-pill current" aria-current="page">{ETL_ROUND_NAMES[r]}</a>' in html


def test_a_broken_panel_says_so_instead_of_vanishing(client, monkeypatch, dash_db):
    dash_db(broken=('vw_prod_traffic_today',))
    status, html = _get(client, monkeypatch, '/etl_dash/1')
    assert status == 200
    assert 'Traffic Today' in html
    assert "This panel didn't load: RuntimeError: Table &#39;vw_prod_traffic_today&#39;" in html
    # The rest of the round still renders.
    assert 'Landings (14 Days)' in html
    assert html.count('class="table-wrap"') == 4


def test_shipped_panels_are_read_only():
    # One SELECT each. A connection takes one statement a query
    # (test_a_connection_takes_one_statement_a_query in test_monitoring.py), so
    # one that starts with SELECT can't write anything after it either.
    from data import etl_dash_queries
    assert etl_dash_queries
    for name, details in etl_dash_queries.items():
        sql = (details.get('query') or '').strip()
        assert sql.upper().startswith('SELECT'), name
        assert ';' not in sql.rstrip(';'), name


def test_unknown_round_is_refused(client, monkeypatch, dash_db):
    dash_db()
    status, _ = _get(client, monkeypatch, '/etl_dash/99')
    assert status == 400


def test_run_panel_column_flags():
    from routes.dashboards import run_panel
    cursor = _Cursor({'v': (
        ['label', 'count', 'google_change', 'flag', 'note'],
        [('a', 1, Decimal('-3'), True, None), ('b', None, Decimal('2.5'), False, 'x' * 41)],
    )})
    panel = run_panel(cursor, 'SELECT * FROM v')
    assert panel['error'] is None
    assert panel['numeric'] == [False, True, True, False, False]
    assert panel['signed'] == [False, False, True, False, False]
    assert panel['wide'] == [False, False, False, False, True]
