"""/etl_dash: named rounds, readable tables, and every panel shown - even a
broken one, which used to vanish from the page without a word."""

import contextlib
import importlib
import re
from decimal import Decimal
from pathlib import Path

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
        view = re.search(r'FROM\s+`?([\w.]+)', sql).group(1)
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
        [(attrs, text)] = re.findall(r'<a\b([^>]*\baria-current="page"[^>]*)>([^<]*)</a>', html)
        assert re.search(rf'\bhref="/etl_dash/{r}"', attrs) and text == ETL_ROUND_NAMES[r]
        assert html.count('aria-current="page"') == 1


def test_a_broken_panel_says_so_instead_of_vanishing(client, monkeypatch, dash_db):
    dash_db(broken=('vw_prod_traffic_today',))
    status, html = _get(client, monkeypatch, '/etl_dash/1')
    assert status == 200
    assert 'Traffic Today' in html
    assert "This panel didn't load: RuntimeError: Table &#39;vw_prod_traffic_today&#39;" in html
    # The rest of the round still renders.
    assert 'Games Today' in html
    assert html.count('class="table-wrap"') == 2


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


def test_pivot_makes_a_column_per_page():
    from routes.dashboards import pivot_table
    columns = ['date', 'page', 'landings', 'total']
    rows = [('12-08', 'smush', 5, 7), ('12-08', 'chainle', 2, 7),
            ('12-07', 'chainle', 9, 9)]
    # Busiest page first, a day without a page reads 0, the extras follow.
    assert pivot_table(columns, rows, 'page', 'landings') == (
        ['date', 'chainle', 'smush', 'total'],
        [('12-08', 2, 5, 7), ('12-07', 9, 0, 9)])
    # A view still in its old wide shape is shown as it is.
    wide = (['date', 'smush', 'total'], [('12-08', 5, 5)])
    assert pivot_table(*wide, 'page', 'landings') == wide


def test_scratch_lists_each_scratch_view(client, monkeypatch, dash_db):
    dash_db({'information_schema.VIEWS': (['TABLE_NAME'], [('vw_scratch_crowd_changes',), ('vw_scratch_x;DROP',)]),
             'vw_scratch_crowd_changes': (['word', 'votes'], [('cat', 3)])})
    status, html = _get(client, monkeypatch, '/etl_dash/6')
    assert status == 200
    assert 'Crowd changes' in html and 'vw_scratch_crowd_changes' in html
    # Only a plain view name ever reaches the SQL.
    assert 'DROP' not in html
    assert html.count('class="table-wrap"') == 1

    dash_db({'information_schema.VIEWS': (['TABLE_NAME'], [])})
    status, html = _get(client, monkeypatch, '/etl_dash/6')
    assert 'No scratch views yet' in html


def test_every_solver_and_game_has_a_dash_pages_row():
    # The dashboard views count the pages in dash_pages, so a solver or game
    # without its row there is missing from every panel.
    root = Path(__file__).resolve().parents[1]
    solvers = set()
    for path in sorted((root / 'routes').glob('*.py')):
        for literal in re.findall(r"log_solve\(\s*(?:'([^']+)'|PAGE\b)", path.read_text(encoding='utf-8')):
            solvers.add(literal or importlib.import_module(f'routes.{path.stem}').PAGE)
    from routes.doghorse import PAGE as DOGHORSE
    from routes.misc import GAME_PAGES
    games = set(GAME_PAGES.values()) | {DOGHORSE}
    seed = (root / 'mysql_tables' / 'dash_pages.sql').read_text(encoding='utf-8')
    rows = {name: kind for name, kind in
            re.findall(r"\('([^']+)',\s*'[^']+',\s*'[^']+',\s*'(solver|game)',\s*(?:'[^']+'|NULL)\)", seed)}
    assert len(solvers) >= 16 and len(games) >= 5
    missing = {page: 'solver' for page in solvers if rows.get(page) != 'solver'}
    missing.update({page: 'game' for page in games if rows.get(page) != 'game'})
    assert not missing, f'add these to mysql_tables/dash_pages.sql: {missing}'
