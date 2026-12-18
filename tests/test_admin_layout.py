"""James's layout of the admin hub (/jj_admin): admin_pages.py's outline,
kept in admin_settings, and the page's Edit layout box. Every card must stay
reachable whatever the outline says, and a bad outline must never be saved."""

import contextlib

import pytest

import admin_pages
import routes.misc as misc
from test_blossom import _admin_headers

ETL = [(1, 'Good Stuff', ['Traffic Today']), (2, 'Solvers', ['Use'])]
KNOWN = admin_pages.cards(ETL)


def _paths(groups):
    return [p for g in groups for s in g.subs for p in s.paths]


def test_the_built_in_layout_places_every_card_once():
    groups = admin_pages.parse_outline(admin_pages.default_outline(ETL), KNOWN, strict=True)
    assert sorted(_paths(groups)) == sorted(KNOWN)
    assert admin_pages.UNSORTED not in [g.name for g in admin_pages.layout(admin_pages.default_outline(ETL), KNOWN)]


@pytest.mark.parametrize("outline, problem", [
    ("# A\n/not_a_page", "no admin page /not_a_page"),
    ("# A\n/smush_admin\n/smush_admin", "listed twice"),
    ("/smush_admin\n# A", "before any # group"),
    ("## Sub\n# A", "sub group comes after"),
    ("# A\nsmush_admin", "start a line with"),
    ("#\n/smush_admin", "needs a name"),
])
def test_a_bad_line_refuses_the_save(outline, problem):
    with pytest.raises(admin_pages.OutlineError, match=problem):
        admin_pages.parse_outline(outline, KNOWN, strict=True)


def test_drawing_keeps_every_card_and_drops_what_cannot_be_shown():
    outline = "# Mine\n## Daily\n/smush_admin   Smush Admin\n/gone_admin\n# Empty\n## Nothing here\n"
    groups = admin_pages.layout(outline, KNOWN)
    assert groups[0].name == admin_pages.UNSORTED          # new or left-out pages, at the top
    assert groups[1] == admin_pages.Group("Mine", [admin_pages.Sub("Daily", ["/smush_admin"])])
    assert len(groups) == 2                                # the empty group isn't drawn
    assert sorted(_paths(groups)) == sorted(KNOWN)


def test_the_box_round_trips():
    groups = admin_pages.layout(admin_pages.default_outline(ETL), KNOWN)
    text = admin_pages.outline_text(groups, KNOWN)
    assert "/blossom_admin" in text and "Blossom Admin" in text
    assert admin_pages.layout(text, KNOWN) == groups


class _Settings:
    """A fake admin_settings table behind misc.db_cursor."""

    def __init__(self, value=None, down=False):
        self.value, self.down, self.writes = value, down, []

    @contextlib.contextmanager
    def __call__(self):
        if self.down:
            raise RuntimeError("database down")
        test = self

        class Cursor:
            def execute(self, sql, params):
                if sql.lstrip().upper().startswith("INSERT"):
                    test.writes.append((sql, params))
                self.row = None if test.value is None else (test.value,)

            def fetchone(self):
                return self.row

        class Conn:
            def commit(self):
                pass

        yield Conn(), Cursor()


def _hub(client, monkeypatch, settings):
    monkeypatch.setattr(misc, "db_cursor", settings)
    return client.get("/jj_admin", headers=_admin_headers(monkeypatch))


def test_the_hub_follows_the_saved_outline(client, monkeypatch):
    html = _hub(client, monkeypatch, _Settings("# Every morning\n/strands_admin/board\n/connections_admin/board\n")).get_data(as_text=True)
    first = html.index("Every morning")
    assert first < html.index('href="/strands_admin/board"') < html.index('href="/connections_admin/board"')
    assert html.index(admin_pages.UNSORTED) < first         # the rest, under Unsorted, still linked
    assert 'href="/espresso"' in html


def test_the_hub_falls_back_when_the_table_cannot_be_read(client, monkeypatch):
    response = _hub(client, monkeypatch, _Settings(down=True))
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "built-in one" in html
    assert html.index("Word lists and player reports") < html.index("Espresso")


def test_saving_a_good_outline(client, monkeypatch):
    settings = _Settings()
    monkeypatch.setattr(misc, "db_cursor", settings)
    response = client.post("/jj_admin/layout", data={"outline": "# Mine\n/smush_admin\n"},
                           headers=_admin_headers(monkeypatch))
    assert response.status_code == 302 and "saved=1" in response.headers["Location"]
    (sql, params), = settings.writes
    assert "ON DUPLICATE KEY UPDATE" in sql and "%s" in sql
    assert params[:2] == ("hub_layout", "# Mine\n/smush_admin")


def test_a_bad_outline_saves_nothing_and_keeps_the_box(client, monkeypatch):
    settings = _Settings()
    monkeypatch.setattr(misc, "db_cursor", settings)
    response = client.post("/jj_admin/layout", data={"outline": "# Mine\n/typo_admin\n"},
                           headers=_admin_headers(monkeypatch))
    assert response.status_code == 400
    assert not settings.writes
    html = response.get_data(as_text=True)
    assert "no admin page /typo_admin" in html
    assert "# Mine\n/typo_admin</textarea>" in html        # what was typed, kept
    assert "<details class=\"layout-edit\" open>" in html


def test_saving_needs_the_password(client):
    assert client.post("/jj_admin/layout", data={"outline": ""}).status_code == 401
