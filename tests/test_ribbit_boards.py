"""Ribbit's shared boards (routes/ribbit.py): early players' boards, served
to the players after them.

Nothing here reaches a real database: secret_pass points at the production
JawsDB. Most tests swap the module's table functions for an in-memory
stand-in (MemoryBoards); the SQL itself is checked against test_blossom's
scripted fake. Each simulated player is a different X-Forwarded-For, which
is what helpers.client_ip reads: an IPv4 address each, or IPv6 ones where a
test needs players on one network.
"""

import json
import re
from datetime import date, datetime, timedelta

import pytest

from support import _admin_headers, _ScriptedDB, _player, assert_paste_box

DAY = date(2026, 10, 17)

# A board with no symmetry: 16 letters, row by row, cell = row * 4 + col.
LETTERS = "ribbitfrogslilyp"
# A snake through every cell, plus two diagonals: every tile linked.
SNAKE = [(0, 1), (1, 2), (2, 3), (3, 7), (6, 7), (5, 6), (4, 5), (4, 8), (8, 9),
         (9, 10), (10, 11), (11, 15), (14, 15), (13, 14), (12, 13)]
LINKS = sorted(SNAKE + [(0, 5), (10, 15)])


def _turned(letters, links, times=1):
    """The board as the page's Rotate leaves it: (r, c) -> (c, 3 - r)."""
    for _ in range(times):
        move = [c * 4 + (3 - r) for r, c in (divmod(i, 4) for i in range(16))]
        out = [""] * 16
        for i, ch in enumerate(letters):
            out[move[i]] = ch
        letters = "".join(out)
        links = sorted(tuple(sorted((move[a], move[b]))) for a, b in links)
    return letters, links


class MemoryBoards:
    """Stands in for ribbit_boards: store_board and the approvals write here,
    and the two readers read back, rows in routes.ribbit._COLUMNS order."""

    def __init__(self):
        self.rows = {}
        self.sites = {}             # (letters, day): an approval's site, as store_approval leaves it
        self.clock = datetime(2026, 10, 17, 6, 0)

    def store(self, day, voter, prefix, letters, links, orientation, source):
        import routes.ribbit as ribbit
        self.clock += timedelta(minutes=1)
        self.rows[(letters, voter, day)] = (letters, ribbit._links_text(links), orientation,
                                            source, voter, day, self.clock, prefix)

    def approve(self, day, letters, links, orientation, site=None):
        import routes.ribbit as ribbit
        self.store(day, ribbit.APPROVAL, None, letters, links, orientation, ribbit.APPROVAL)
        if site:                    # None leaves the column alone
            self.sites[(letters, day)] = site

    def unapprove(self, letters, day):
        gone = [key for key, row in self.rows.items()
                if row[0] == letters and row[5] == day and self._approval(row)]
        for key in gone:
            del self.rows[key]
            self.sites.pop((letters, day), None)
        return len(gone)

    def set_site(self, letters, day, site):
        if (letters, "admin", day) not in self.rows or self.sites.get((letters, day)) == site:
            return 0
        self.sites[(letters, day)] = site
        return 1

    def board_sites(self, day):
        return {letters: site for (letters, on), site in self.sites.items() if on == day}

    def read_approvals(self):
        """routes.ribbit.approvals: each approval with its site after it."""
        return [row + (self.sites.get((row[0], row[5])),) for row in self.approvals()], True

    def approvals(self):
        return [row for row in self.rows.values() if self._approval(row)]

    @staticmethod
    def _approval(row):
        import routes.ribbit as ribbit
        return row[ribbit.SOURCE] == ribbit.APPROVAL

    def with_letters(self, letters):
        return [row for row in self.rows.values() if row[0] == letters]

    def logged_between(self, first, last):
        seen = {row[0] for row in self.rows.values() if first <= row[5] <= last}
        return [row for row in self.rows.values() if row[0] in seen]



@pytest.fixture
def boards(monkeypatch):
    """The in-memory table, with shared boards live on /ribbit, so these
    tests exercise the serve rules; the dark launch has tests of its own."""
    import crowd
    import routes.ribbit as ribbit
    # /ribbit_admin's word-list half reads through crowd.py: an empty fake,
    # never the real tables.
    monkeypatch.setattr(crowd, "db_cursor", _ScriptedDB())
    memory = MemoryBoards()
    monkeypatch.setattr(ribbit, "store_board", memory.store)
    monkeypatch.setattr(ribbit, "store_approval", memory.approve)
    monkeypatch.setattr(ribbit, "remove_approval", memory.unapprove)
    monkeypatch.setattr(ribbit, "rows_with_letters", memory.with_letters)
    monkeypatch.setattr(ribbit, "rows_logged_between", memory.logged_between)
    monkeypatch.setattr(ribbit, "approvals", memory.read_approvals)
    monkeypatch.setattr(ribbit, "set_site", memory.set_site)
    monkeypatch.setattr(ribbit, "_pacific_today", lambda: DAY)
    monkeypatch.setattr(ribbit, "SHARED_BOARDS_LIVE", True)
    monkeypatch.setattr(ribbit, "board_sites", memory.board_sites)
    # The boards are read on every lookup; the memo has a test of its own.
    monkeypatch.setattr(ribbit._offers, "fresh", 0)
    # A word LETTERS can trace, so hints never read the corrections or the whole list.
    monkeypatch.setattr(ribbit, "get_ribbit_words", lambda: {"trib"})
    return memory


def _nodes(letters):
    return [{"id": i, "letter": ch} for i, ch in enumerate(letters)]


def _log(client, player, letters=LETTERS, links=LINKS, source="typed", played_on=DAY):
    resp = client.post("/ribbit", headers=_player(player), json={
        "action": "log_board", "nodes": _nodes(letters), "edges": [list(p) for p in links],
        "played_on": played_on.isoformat(), "source": source})
    assert resp.status_code == 200 and resp.get_json() == {"status": "success"}
    return resp


def _todays(client, player=99, played_on=DAY):
    return client.post("/ribbit", headers=_player(player), json={
        "action": "shared_board", "played_on": played_on.isoformat()}).get_json()["boards"]


def _links_for(client, letters, player=99):
    return client.post("/ribbit", headers=_player(player), json={
        "action": "board_links", "nodes": _nodes(letters)}).get_json()["edges"]


def _as_board(letters, links):
    return {"letters": list(letters), "edges": [list(p) for p in sorted(links)]}


# ---------------------------------------------------------------------------
# A day of players, through the real route
# ---------------------------------------------------------------------------

def test_a_day_of_players(client, boards):
    # Player 1 enters today's board: one board settles nothing.
    _log(client, 1)
    assert _todays(client) == []

    # Player 2 enters it with a slip - one diagonal missed, one link too many.
    slipped = [p for p in LINKS if p != (0, 5)] + [(5, 10)]
    _log(client, 2, links=slipped)
    assert _todays(client) == []          # two boards that differ: wait for a third

    # Player 3 enters it turned a quarter (the page's Rotate): the same board.
    _log(client, 3, *_turned(LETTERS, LINKS))
    # Served, links by majority: the diagonal 2 of 3 drew is in, the extra
    # link only player 2 drew is out. Shown the way most players entered it.
    assert _todays(client) == [_as_board(LETTERS, LINKS)]

    # Player 4 opens an empty board and is offered exactly that.
    assert _todays(client, player=4) == [_as_board(LETTERS, LINKS)]

    # Player 5 plays an archive puzzle today. Two players entered that board
    # on its own day, three days ago...
    import routes.ribbit as ribbit
    old = "zebracowsdognewt"
    old_letters, old_links, t = ribbit.canonical(old, tuple(LINKS))
    for voter in ("then-a", "then-b"):
        boards.store(DAY - timedelta(days=3), voter, None, old_letters, old_links, t, "typed")
    # ...but only today's entries count toward today's boards, and one
    # player replaying it is one board: it isn't served today.
    _log(client, 5, letters=old)
    assert _todays(client) == [_as_board(LETTERS, LINKS)]
    # ...but typing that older board's letters fills in its links, in the
    # player's own view.
    view_letters, view_links = _turned(old, LINKS, times=2)
    assert _links_for(client, view_letters) == [list(p) for p in view_links]


def test_two_identical_boards_serve_at_once(client, boards):
    _log(client, 1)
    _log(client, 2)
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def test_a_typo_is_its_own_board_and_blocks_nothing(client, boards):
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, letters="ribbitfrogslilyq")     # last letter mistyped
    assert _todays(client) == [_as_board(LETTERS, LINKS)]
    assert _links_for(client, "ribbitfrogslilyq") is None


def test_two_settled_boards_are_both_served_most_players_first(client, boards):
    # More than one board can be real on one day: the player picks theirs.
    other = "abcdefghijklmnop"
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, letters=other)
    _log(client, 4, letters=other)
    assert _todays(client) == [_as_board(other, LINKS), _as_board(LETTERS, LINKS)]
    _log(client, 5)
    assert _todays(client) == [_as_board(LETTERS, LINKS), _as_board(other, LINKS)]


def test_an_unsettled_board_with_more_players_blocks_nothing(client, boards):
    # Three players whose links leave tile 12 stranded: not settled, however
    # many they are, and a smaller settled board is still served.
    base = [p for p in SNAKE if p != (12, 13)]
    for p, corner in zip((1, 2, 3), ((12, 13), (8, 12), (9, 12))):
        _log(client, p, links=base + [corner])
    _log(client, 4, letters="abcdefghijklmnop")
    _log(client, 5, letters="abcdefghijklmnop")
    assert _todays(client) == [_as_board("abcdefghijklmnop", LINKS)]


def test_a_half_drawn_board_does_not_count(client, boards):
    _log(client, 1)
    _log(client, 2, links=[p for p in LINKS if 12 not in p])    # tile 12 still unlinked
    assert _todays(client) == []
    _log(client, 3)
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def test_loading_then_fixing_a_board_counts(client, boards):
    # The only way a loaded board is logged is after the player changed it.
    _log(client, 1)
    _log(client, 2, links=LINKS + [(5, 10)])
    _log(client, 3, source="edited")
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def _stored(boards, letters=LETTERS):
    """The links of the board stored last, in the view `letters` is in."""
    import routes.ribbit as ribbit
    canon_letters, _none, t = ribbit.canonical(letters)
    row = max(boards.rows.values(), key=lambda row: row[ribbit.UPDATED])
    return sorted(tuple(p) for p in ribbit.in_view(
        canon_letters, ribbit._parse_links(row[ribbit.LINKS]), t)["edges"])


# Players keep the page in step with their game, and some do it by erasing
# links as tiles clear: the board they log after that is not the board.
PRUNED = [p for p in LINKS if p != (0, 5)]          # every tile still linked


def test_a_players_board_only_gains_links(client, boards):
    _log(client, 1)
    _log(client, 1, links=PRUNED)                   # erased one as they played
    assert _stored(boards) == LINKS
    _log(client, 1, links=PRUNED + [(5, 10)])       # drew one they had missed
    assert _stored(boards) == sorted(LINKS + [(5, 10)])
    assert len(boards.rows) == 1


def test_pruning_a_loaded_board_logs_nothing(client, boards):
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, links=PRUNED, source="edited")
    assert len(boards.rows) == 2
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def test_fixing_a_loaded_board_keeps_what_was_served(client, boards):
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, links=PRUNED + [(5, 10)], source="edited")
    assert _stored(boards) == sorted(LINKS + [(5, 10)])


def test_one_player_is_one_board_whatever_they_resend(client, boards):
    for _ in range(3):
        _log(client, 1)
    assert _todays(client) == []
    assert len(boards.rows) == 1


def test_a_player_whose_date_is_far_off_is_not_stored(client, boards):
    _log(client, 1, played_on=DAY + timedelta(days=3))
    _log(client, 2, played_on=DAY - timedelta(days=2))
    assert boards.rows == {}
    assert _todays(client, played_on=DAY + timedelta(days=3)) == []


def test_a_board_with_no_links_is_not_stored(client, boards):
    _log(client, 1, links=[])
    assert boards.rows == {}


@pytest.mark.parametrize("patch", [
    {"nodes": _nodes(LETTERS)[:15]},                                  # a cell missing
    {"nodes": _nodes(LETTERS)[:15] + [{"id": 16, "letter": "p"}]},    # off the grid
    {"edges": [[0, 2]]},                                              # not neighbours
    {"source": "shared"},                                             # never logged
    {"source": "admin"},                                              # an approval's source
    {"source": None},
    {"played_on": "10/17/2026"},
    {"played_on": "2026-02-30"},
    {"nodes": _nodes("ribbitfrogslily1")},
], ids=["15cells", "offgrid", "farlink", "shared", "admin", "nosource", "usdate", "nodate",
        "digit"])
def test_malformed_boards_are_a_400_and_store_nothing(client, boards, patch):
    body = {"action": "log_board", "nodes": _nodes(LETTERS), "edges": [list(p) for p in LINKS],
            "played_on": DAY.isoformat(), "source": "typed"}
    body.update(patch)
    assert client.post("/ribbit", headers=_player(1), json=body).status_code == 400
    assert boards.rows == {}


def test_an_unknown_action_is_a_400(client, boards):
    assert client.post("/ribbit", json={"action": "drop_table"}).status_code == 400


# ---------------------------------------------------------------------------
# The canonical form and the serve rules, directly
# ---------------------------------------------------------------------------

def test_all_eight_turns_and_flips_are_one_board():
    import routes.ribbit as ribbit
    assert len(set(ribbit.TRANSFORMS)) == 8
    forms = set()
    for perm in ribbit.TRANSFORMS:
        letters, links = ribbit._apply(perm, LETTERS, LINKS)
        canon_letters, canon_links, t = ribbit.canonical(letters, links)
        forms.add((canon_letters, canon_links))
        # ...and the canonical board comes back exactly as this view saw it.
        assert ribbit.in_view(canon_letters, canon_links, t) == _as_board(letters, links)
    assert len(forms) == 1


def test_every_link_the_grid_can_draw_fits_the_column():
    import routes.ribbit as ribbit
    every = sorted({tuple(sorted((a, b))) for a in range(16) for b in range(16)
                    if ribbit._adjacent(a, b)})
    assert len(every) == 42
    assert len(ribbit._links_text(every)) <= 255          # links VARCHAR(255)
    assert ribbit._parse_links(ribbit._links_text(every)) == tuple(every)


def _row(voter, links=LINKS, orientation=0, played_on=DAY, minute=0, letters=LETTERS,
         prefix=None, source="typed"):
    """A ribbit_boards row. No prefix is a board from before prefix_hash."""
    import routes.ribbit as ribbit
    return (letters, ribbit._links_text(links), orientation, source, voter, played_on,
            datetime(2026, 10, 17, 8, minute), prefix)


def test_a_tied_link_is_left_out_until_the_next_board():
    import routes.ribbit as ribbit
    extra = LINKS + [(5, 10)]
    rows = [_row("a"), _row("b"), _row("c", extra), _row("d", extra)]
    result = ribbit.consensus(rows)
    assert result["players"] == 4 and result["tied"] == 1
    assert result["links"] == tuple(LINKS)
    rows.append(_row("e", extra))
    assert ribbit.consensus(rows)["links"] == tuple(sorted(extra))


def test_each_players_latest_board_is_the_one_that_counts():
    import routes.ribbit as ribbit
    fixed = [p for p in LINKS if p != (10, 15)]
    rows = [_row("a", LINKS, minute=1), _row("a", fixed, minute=5, played_on=DAY - timedelta(days=1)),
            _row("b", fixed)]
    result = ribbit.consensus(rows)
    assert result["players"] == 2 and result["links"] == tuple(fixed)


def test_the_board_is_shown_the_way_most_players_entered_it():
    import routes.ribbit as ribbit
    rows = [_row("a", orientation=3), _row("b", orientation=3), _row("c", orientation=1)]
    boards, _groups = ribbit.todays_boards(rows, DAY)
    assert boards == [ribbit.in_view(LETTERS, tuple(LINKS), 3)]


def _letters(n):
    """A board's letters of its own: the n-th of a few made-up ones."""
    return "abcdefghijklmnop"[n:] + "abcdefghijklmnop"[:n]


def test_a_day_offers_at_most_a_few_boards():
    import routes.ribbit as ribbit
    rows = [_row(f"{n}-{voter}", letters=_letters(n))
            for n in range(ribbit.TODAYS_BOARDS_MAX + 1) for voter in "ab"]
    rows += [_row("0-c", letters=_letters(0))]          # the most players: first
    boards, groups = ribbit.todays_boards(rows, DAY)
    assert len(boards) == ribbit.TODAYS_BOARDS_MAX
    assert boards[0]["letters"] == list(_letters(0))
    assert [g["why"] for g in groups if not g["served"]] == ["past the limit of boards a day"]


def test_every_approval_of_the_day_is_served_in_the_order_approved():
    # James can play Puzzmo's board and Yahoo's, and approve both.
    import routes.ribbit as ribbit
    rows = [_row("admin", letters=_letters(1), source="admin", minute=1),
            _row("admin", letters=_letters(0), source="admin", minute=5),
            _row("a", letters=_letters(2)), _row("b", letters=_letters(2))]
    boards, groups = ribbit.todays_boards(rows, DAY)
    assert [b["letters"] for b in boards] == [list(_letters(n)) for n in (1, 0, 2)]
    assert all(g["served"] for g in groups)


def test_why_a_board_is_not_served_yet():
    import routes.ribbit as ribbit
    differ = LINKS + [(5, 10)]
    assert ribbit.consensus([_row("a")])["why"] == "needs 1 more matching board"
    assert ribbit.consensus([_row("a"), _row("b", differ)])["why"] == "links differ, needs a 3rd board"
    half = [p for p in LINKS if 12 not in p]
    assert ribbit.consensus([_row("a", half)])["why"] == "no finished board yet"
    # Three finished boards that each link the corner tile 12 differently:
    # no link to it has a majority, so the result would strand it.
    base = [p for p in SNAKE if p != (12, 13)]
    rows = [_row("a", base + [(12, 13)]), _row("b", base + [(8, 12)]), _row("c", base + [(9, 12)])]
    result = ribbit.consensus(rows)
    assert result["players"] == 3 and result["links"] is None
    assert result["why"] == "links disagree, needs another board"


# ---------------------------------------------------------------------------
# Players on one network count once
# ---------------------------------------------------------------------------

def test_many_64s_inside_one_48_count_as_one_player(client, boards):
    # Each /64 is a player hash of its own, and one /48 holds 65,536 of them.
    for subnet in range(1, 6):
        _log(client, f"2001:db8:a:{subnet}::1")
    assert len(boards.rows) == 5            # every board is logged...
    assert _todays(client) == []          # ...but the network is one player
    _log(client, "2001:db8:b:1::1")         # a second network agrees
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def test_distinct_48s_count_separately(client, boards):
    _log(client, "2001:db8:a:1::1")
    _log(client, "2001:db8:b:1::1")
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def test_one_network_cannot_outvote_the_real_board(client, boards):
    _log(client, 1)
    _log(client, 2)
    for subnet in range(1, 6):
        _log(client, f"2001:db8:a:{subnet}::1", letters="abcdefghijklmnop")
    assert _todays(client) == [_as_board(LETTERS, LINKS)]
    # ...nor take over the links of today's letters.
    for subnet in range(6, 11):
        _log(client, f"2001:db8:a:{subnet}::1", links=LINKS + [(5, 10)])
    assert _links_for(client, LETTERS) == [list(p) for p in LINKS]


def test_boards_from_before_the_network_column_count_by_player():
    import routes.ribbit as ribbit
    # Two players logged before prefix_hash existed: two players, as ever.
    result = ribbit.consensus([_row("a"), _row("b")])
    assert result["players"] == 2 and result["links"] == tuple(LINKS)
    # One player's board from before and one since: still one player.
    rows = [_row("a", minute=1),
            _row("a", minute=5, prefix="net-1", played_on=DAY + timedelta(days=1))]
    assert ribbit.consensus(rows)["players"] == 1
    # Old and new side by side: b and c share a network, a is its own.
    rows = [_row("a"), _row("b", prefix="net-1", minute=1), _row("c", prefix="net-1", minute=2)]
    assert ribbit.consensus(rows)["players"] == 2


def _keys(flask_app, ip):
    """(prefix_hash, player_hash) for a visitor at `ip`."""
    import crowd
    with flask_app.test_request_context("/", environ_base={"REMOTE_ADDR": ip}):
        return crowd.prefix_hash("ribbit"), crowd.player_hash("ribbit")


def test_prefix_hash_is_the_48_or_the_whole_ipv4_address(flask_app):
    network, player = _keys(flask_app, "2001:db8:a:1::5")
    assert _keys(flask_app, "2001:db8:a:ffff:1:2:3:4")[0] == network    # same /48
    assert _keys(flask_app, "2001:db8:b:1::5")[0] != network            # another /48
    assert _keys(flask_app, "::ffff:198.51.100.7")[0] == _keys(flask_app, "198.51.100.7")[0]
    assert _keys(flask_app, "198.51.100.7")[0] != _keys(flask_app, "198.51.100.8")[0]
    assert re.fullmatch(r"[0-9a-f]{32}", network) and network != player
    assert "198.51.100.7" not in _keys(flask_app, "198.51.100.7")[0]


def test_player_hash_is_unchanged_by_the_network_key(flask_app):
    # Every vote and board already stored is keyed on this exact value.
    import hashlib
    import hmac
    key = str(flask_app.secret_key).encode()
    expected = hmac.new(key, b"ribbit-vote|2001:db8:a:1::", hashlib.sha256).hexdigest()[:32]
    assert _keys(flask_app, "2001:db8:a:1::5")[1] == expected


# ---------------------------------------------------------------------------
# The SQL, against the scripted fake
# ---------------------------------------------------------------------------

@pytest.fixture
def board_db(monkeypatch):
    import crowd
    import routes.ribbit as ribbit
    monkeypatch.setattr(crowd, "db_cursor", _ScriptedDB())     # as in `boards`
    monkeypatch.setattr(ribbit, "_pacific_today", lambda: DAY)
    monkeypatch.setattr(ribbit, "SHARED_BOARDS_LIVE", True)

    def install(answers=None, rows=None, rowcount=1, fail=None, error=None):
        db = _ScriptedDB(answers, rows, rowcount, fail, error)
        monkeypatch.setattr(ribbit, "db_cursor", db)
        return db

    return install


def test_a_board_is_stored_canonical_with_its_view(client, board_db):
    import routes.ribbit as ribbit
    db = board_db({"SELECT COUNT(*) FROM ribbit_boards": (0,)})
    letters, links = _turned(LETTERS, LINKS)
    _log(client, 1, letters, links)
    [(sql, params)] = db.statements("INSERT INTO ribbit_boards")
    canon_letters, canon_links, t = ribbit.canonical(letters, tuple(links))
    assert params[0] == DAY and re.fullmatch(r"[0-9a-f]{32}", params[1])
    assert params[2:6] == (canon_letters, ribbit._links_text(canon_links), t, "typed")
    # The network: an HMAC too, never the address, and not the player hash.
    assert re.fullmatch(r"[0-9a-f]{32}", params[8]) and params[8] != params[1]
    assert not any("198.51.100" in str(p) for p in params)
    assert "ON DUPLICATE KEY UPDATE" in sql and "prefix_hash = new.prefix_hash" in sql
    assert db.commits == 1


def test_the_daily_cap_stops_a_flood(client, board_db):
    import routes.ribbit as ribbit
    db = board_db({"SELECT COUNT(*) FROM ribbit_boards": (ribbit.BOARDS_PER_PLAYER_PER_DAY,)})
    _log(client, 1)
    assert not db.statements("INSERT INTO ribbit_boards")


def test_a_missing_table_costs_the_board_never_the_request(client, board_db, capsys):
    from monitoring import alerts
    alerts.reset_throttle()
    board_db(fail="ribbit_boards")
    _log(client, 1)
    assert _todays(client) == []
    assert _links_for(client, LETTERS) is None
    out = capsys.readouterr().out
    assert "check=ribbit_board_log_failed" in out and "check=ribbit_board_read_failed" in out


def test_the_readers_ask_for_the_right_rows(client, board_db):
    import routes.ribbit as ribbit
    db = board_db()
    _todays(client)
    _links_for(client, LETTERS)
    (today_sql, today_params), (letters_sql, letters_params) = db.executed
    assert "WHERE letters IN (SELECT letters FROM ribbit_boards WHERE played_on BETWEEN" in today_sql
    assert today_params == (DAY - timedelta(days=1), DAY + timedelta(days=1))
    assert letters_sql.endswith("FROM ribbit_boards WHERE letters = %s")
    assert letters_params == (ribbit.canonical(LETTERS)[0],)


# ---------------------------------------------------------------------------
# /ribbit_admin
# ---------------------------------------------------------------------------

def test_admin_shows_each_board_and_why(client, boards, monkeypatch):
    _log(client, 1)
    _log(client, 2)
    _log(client, 3, letters="ribbitfrogslilyq")
    html = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "2026-10-17" in html
    assert "RIBB<br>ITFR<br>OGSL<br>ILYP<br>" in html        # shown as entered
    assert '<td class="status-served">Served</td>' in html
    assert "needs 1 more matching board" in html
    assert html.count('action="/ribbit_admin/remove_board"') == 2


def test_admin_says_when_the_table_is_missing(client, board_db, monkeypatch):
    board_db(fail="ribbit_boards")
    resp = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch))
    assert resp.status_code == 200
    assert ("Has mysql_tables/ribbit_boards.sql been run?"
            in resp.get_data(as_text=True))


def test_admin_remove_deletes_that_days_entries(client, board_db, monkeypatch):
    import routes.ribbit as ribbit
    db = board_db(rowcount=2)
    letters = ribbit.canonical(LETTERS, tuple(LINKS))[0]
    resp = client.post("/ribbit_admin/remove_board", headers=_admin_headers(monkeypatch),
                       data={"letters": letters, "played_on": "2026-10-17"})
    assert resp.status_code == 302 and "success=Removed+2+entries" in resp.headers["Location"]
    assert db.statements("DELETE FROM ribbit_boards") == [
        ("DELETE FROM ribbit_boards WHERE letters = %s AND played_on = %s", (letters, DAY))]


@pytest.mark.parametrize("form", [
    {"letters": "short", "played_on": "2026-10-17"},
    {"letters": "RIBBITFROGSLILYP", "played_on": "2026-10-17"},
    {"letters": "ribbitfrogslilyp", "played_on": "yesterday"},
])
def test_admin_remove_refuses_anything_but_a_board(client, board_db, monkeypatch, form):
    db = board_db()
    resp = client.post("/ribbit_admin/remove_board", headers=_admin_headers(monkeypatch), data=form)
    assert resp.status_code == 302 and "error=" in resp.headers["Location"]
    assert not db.executed


# ---------------------------------------------------------------------------
# Approve: James serves a board he entered himself
# ---------------------------------------------------------------------------

def _latest(boards, letters=LETTERS):
    """The time of the latest player board for these letters, as the
    Shared boards tab sends it back with Add."""
    import routes.ribbit as ribbit
    canon = ribbit.canonical(letters)[0]
    return max(row[ribbit.UPDATED] for row in boards.rows.values()
               if row[0] == canon and not boards._approval(row)).strftime("%Y-%m-%d %H:%M:%S")


def _approve(client, monkeypatch, boards, letters=LETTERS, latest=None):
    import routes.ribbit as ribbit
    return client.post("/ribbit_admin/approve_board", headers=_admin_headers(monkeypatch), data={
        "letters": ribbit.canonical(letters)[0], "played_on": DAY.isoformat(),
        "latest": latest if latest is not None else _latest(boards, letters)})


def test_approving_your_board_serves_it_at_once(client, boards, monkeypatch):
    _log(client, 1)                         # one board settles nothing...
    assert _todays(client) == []
    resp = _approve(client, monkeypatch, boards)
    assert resp.status_code == 302 and "success=Approved" in resp.headers["Location"]
    # ...until it's approved: then it's today's board, and typing its
    # letters fills in its links.
    assert _todays(client) == [_as_board(LETTERS, LINKS)]
    assert _links_for(client, LETTERS) == [list(p) for p in LINKS]


def test_an_approved_board_comes_first_and_the_players_board_stays(client, boards, monkeypatch):
    # James's game shows him one board; players settled another on their own.
    for p in (1, 2, 3):
        _log(client, p, letters="abcdefghijklmnop")
    _log(client, 4)
    _approve(client, monkeypatch, boards)
    assert _todays(client) == [_as_board(LETTERS, LINKS), _as_board("abcdefghijklmnop", LINKS)]


def test_next_to_an_approval_one_player_is_still_not_enough(client, boards, monkeypatch):
    _log(client, 1)
    _log(client, 2, letters="abcdefghijklmnop")
    _approve(client, monkeypatch, boards)
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def test_an_approval_copies_the_latest_board_and_is_never_a_player(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    _log(client, 1, links=LINKS + [(5, 10)])        # earlier, with a slip
    _log(client, 2)                                  # the latest: yours
    _approve(client, monkeypatch, boards)
    canon_letters, canon_links, _t = ribbit.canonical(LETTERS, tuple(LINKS))
    result = ribbit.consensus(boards.with_letters(canon_letters))
    assert result["approved"] and result["players"] == 2 and result["half_drawn"] == 0
    assert result["links"] == canon_links


def test_approving_two_boards_on_one_day_serves_both(client, boards, monkeypatch):
    # James plays Puzzmo's board and Yahoo's, enters each, and approves each.
    other = "abcdefghijklmnop"
    _log(client, 1)
    _approve(client, monkeypatch, boards)
    _log(client, 1, letters=other)
    resp = _approve(client, monkeypatch, boards, letters=other)
    assert "success=Approved" in resp.headers["Location"]
    assert _todays(client) == [_as_board(LETTERS, LINKS), _as_board(other, LINKS)]
    html = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert html.count('<span class="status-served">Approved</span>') == 2
    assert html.count('action="/ribbit_admin/unapprove_board"') == 2


def test_approve_refuses_once_a_newer_board_came_in(client, boards, monkeypatch):
    _log(client, 1)
    seen = _latest(boards)                           # what the page showed
    _log(client, 2, links=LINKS + [(5, 10)])         # someone else's, since
    resp = _approve(client, monkeypatch, boards, latest=seen)
    assert "error=A+newer+board" in resp.headers["Location"]
    assert boards.approvals() == []


def test_approve_refuses_a_half_drawn_board(client, boards, monkeypatch):
    _log(client, 1, links=[p for p in LINKS if 12 not in p])
    resp = _approve(client, monkeypatch, boards)
    assert "error=" in resp.headers["Location"] and boards.approvals() == []


@pytest.mark.parametrize("form", [
    {"letters": "short", "played_on": "2026-10-17", "latest": "x"},
    {"letters": "RIBBITFROGSLILYP", "played_on": "2026-10-17", "latest": "x"},
    {"letters": "ribbitfrogslilyp", "played_on": "2026-02-30", "latest": "x"},
])
def test_approve_refuses_anything_but_a_board(client, boards, monkeypatch, form):
    resp = client.post("/ribbit_admin/approve_board", headers=_admin_headers(monkeypatch), data=form)
    assert resp.status_code == 302 and "error=Not+a+board" in resp.headers["Location"]


def test_undo_hands_the_board_back_to_the_players(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    _log(client, 1)
    _approve(client, monkeypatch, boards)
    resp = client.post("/ribbit_admin/unapprove_board", headers=_admin_headers(monkeypatch),
                       data={"letters": ribbit.canonical(LETTERS)[0], "played_on": DAY.isoformat()})
    assert resp.status_code == 302 and "success=Approval+undone" in resp.headers["Location"]
    assert _todays(client) == []                   # one player's board again
    assert len(boards.rows) == 1                     # and that board is still there
    again = client.post("/ribbit_admin/unapprove_board", headers=_admin_headers(monkeypatch),
                        data={"letters": ribbit.canonical(LETTERS)[0], "played_on": DAY.isoformat()})
    assert "error=" in again.headers["Location"]


def test_admin_approve_column(client, boards, monkeypatch):
    _log(client, 1)
    _log(client, 2, letters="abcdefghijklmnop", links=[p for p in LINKS if 12 not in p])
    headers = _admin_headers(monkeypatch)
    html = client.get("/ribbit_admin", headers=headers).get_data(as_text=True)
    assert "<th>Approve</th>" in html
    assert html.count('action="/ribbit_admin/approve_board"') == 1
    assert f'name="latest" value="{_latest(boards)}"' in html
    assert "latest board half-drawn" in html
    _approve(client, monkeypatch, boards)
    html = client.get("/ribbit_admin", headers=headers).get_data(as_text=True)
    assert '<span class="status-served">Approved</span>' in html
    assert 'action="/ribbit_admin/unapprove_board"' in html
    assert 'action="/ribbit_admin/approve_board"' not in html


def test_the_approval_sql(client, board_db, monkeypatch):
    import routes.ribbit as ribbit
    canon_letters, canon_links, t = ribbit.canonical(LETTERS, tuple(LINKS))
    newest = (canon_letters, ribbit._links_text(canon_links), t, "typed", "f" * 32, DAY,
              datetime(2026, 10, 17, 7, 30), "e" * 32)
    db = board_db(rows={"FROM ribbit_boards WHERE letters = %s": [newest]})
    resp = client.post("/ribbit_admin/approve_board", headers=_admin_headers(monkeypatch), data={
        "letters": canon_letters, "played_on": "2026-10-17", "latest": "2026-10-17 07:30:00"})
    assert "success=Approved" in resp.headers["Location"]
    [(sql, params)] = db.statements("INSERT INTO ribbit_boards")
    assert params[:6] == (DAY, "admin", canon_letters, ribbit._links_text(canon_links), t, "admin")
    assert "ON DUPLICATE KEY UPDATE" in sql and db.commits == 1
    client.post("/ribbit_admin/unapprove_board", headers=_admin_headers(monkeypatch),
                data={"letters": canon_letters, "played_on": "2026-10-17"})
    assert db.statements("DELETE FROM ribbit_boards") == [
        ("DELETE FROM ribbit_boards WHERE letters = %s AND source = %s AND played_on = %s",
         (canon_letters, "admin", DAY))]


# ---------------------------------------------------------------------------
# Approve your game's board: typed into /ribbit_admin itself
# ---------------------------------------------------------------------------

def _text(links):
    """Links as the form sends them (routes.ribbit._links_text)."""
    return links if isinstance(links, str) else ",".join(f"{a}-{b}" for a, b in links)


def _typed(client, monkeypatch, cells=LETTERS, links=LINKS, played_on=DAY.isoformat(), site=None):
    return client.post("/ribbit_admin/approve_typed_board", headers=_admin_headers(monkeypatch),
                       data={"cells": cells, "links": _text(links), "played_on": played_on,
                             "tab": "boards", **({"site": site} if site else {})})


def test_a_board_you_type_in_is_served_at_once(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    # No player has entered it: the approval alone makes it the day's board.
    resp = _typed(client, monkeypatch)
    assert resp.status_code == 302
    assert "success=Approved+your+board+for+10-17" in resp.headers["Location"]
    assert _todays(client) == [_as_board(LETTERS, LINKS)]
    assert _links_for(client, LETTERS) == [list(p) for p in LINKS]
    result = ribbit.consensus(boards.with_letters(ribbit.canonical(LETTERS)[0]))
    assert result["approved"] and result["players"] == 0     # never a player


def test_a_typed_board_turned_is_the_same_board_shown_as_typed(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    letters, links = _turned(LETTERS, LINKS)
    _typed(client, monkeypatch, cells=letters, links=links)
    [row] = boards.approvals()
    canon_letters, canon_links, _t = ribbit.canonical(LETTERS, tuple(LINKS))
    assert (row[ribbit.LETTERS], row[ribbit.LINKS]) == (canon_letters, ribbit._links_text(canon_links))
    # With no player boards it's offered the way it was typed, and anyone
    # who types it the other way round still gets its links.
    assert _todays(client) == [_as_board(letters, links)]
    assert _links_for(client, LETTERS) == [list(p) for p in LINKS]


def test_a_typed_board_comes_first_next_to_the_players_board(client, boards, monkeypatch):
    for p in (1, 2, 3):
        _log(client, p, letters="abcdefghijklmnop")
    _typed(client, monkeypatch)
    assert _todays(client) == [_as_board(LETTERS, LINKS), _as_board("abcdefghijklmnop", LINKS)]


@pytest.mark.parametrize("form, error", [
    ({"cells": LETTERS[:15]}, "Not+a+board"),
    ({"cells": LETTERS[:15] + "1"}, "Not+a+board"),
    ({"cells": LETTERS[:15] + "é"}, "Not+a+board"),
    ({"links": LINKS + [(0, 2)]}, "Not+a+board"),                # not neighbours
    ({"links": LINKS + [(5, 5)]}, "Not+a+board"),
    ({"links": "a-b"}, "Not+a+board"),
    ({"links": "1-2-3"}, "Not+a+board"),
    ({"links": "40-41"}, "Not+a+board"),
    ({"links": [p for p in LINKS if 12 not in p]}, "Every+tile+needs+a+link"),
    ({"links": ""}, "Every+tile+needs+a+link"),
    ({"played_on": "2026-02-30"}, "Not+a+board"),
    ({"played_on": "yesterday"}, "Not+a+board"),
])
def test_typed_approve_refuses_anything_but_a_finished_board(client, boards, monkeypatch,
                                                              form, error):
    resp = _typed(client, monkeypatch, **form)
    assert resp.status_code == 302 and f"error={error}" in resp.headers["Location"]
    assert "tab=boards" in resp.headers["Location"]
    assert boards.approvals() == []


def test_admin_links_to_the_board_entry(client, boards, monkeypatch):
    _log(client, 1)
    html = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert re.search(r'<a href="/ribbit_admin/board"[^>]*>Enter your board</a>', html)


def _entry_page(client, monkeypatch):
    return client.get("/ribbit_admin/board",
                      headers=_admin_headers(monkeypatch)).get_data(as_text=True)


def test_board_entry_is_the_ribbit_editor_with_an_approve_bar(client, boards, monkeypatch):
    html = _entry_page(client, monkeypatch)
    # /ribbit's own editor: tools, the board, Rotate, Clear, and today's boards to load.
    for hook in ('id="rb-tools"', 'data-tool="link"', 'data-tool="erase"', 'id="rb-board-wrap"',
                 'id="rotate-btn"', 'id="clear-btn"', 'id="rb-shared"',
                 "const SHARED_BOARDS = true;", 'const POST_URL = "/ribbit_admin/board";',
                 "const STORAGE_KEY = 'ribbitApproveState_v1';", "function renderApprove() {"):
        assert hook in html, f"the board entry lost {hook}"
    form = re.search(r'<form method="POST" action="/ribbit_admin/approve_typed_board".*?</form>',
                     html, re.S).group(0)
    assert 'name="played_on" id="rb-approve-date" value="2026-10-17"' in form   # Pacific today
    assert 'name="cells"' in form and 'name="links"' in form
    assert 'name="tab" value="boards"' in form
    # One Approve per game, so saying which game takes no extra tap.
    assert re.findall(r'name="site" value="(\w+)"[^>]*disabled>Approve for (\w+)<', form) == [
        ("puzzmo", "Puzzmo"), ("yahoo", "Yahoo")]
    # Edit only: no Solve, and none of the solver's page around it.
    assert 'id="phase-solve" hidden>' in html and 'id="phase-edit" hidden>' in html
    # A board picked here stays in the editor to check and approve.
    assert "Solved straight away" not in html and "Not the board in your game?" not in html
    assert "then approve it, or ↩ Not my board if it doesn't." in html
    for gone in ("Frequently Asked Questions", "💬 Give Feedback",
                 "Ribbit Solver: Today's Answers", "usually in by 9 AM Eastern. You", 'id="rb-hints"'):
        assert gone not in html, f"the board entry shows {gone!r}"
    assert "<title>Approve your Ribbit board</title>" in html


def test_board_entry_loads_todays_boards_and_fills_in_links(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    monkeypatch.setattr(ribbit, "SHARED_BOARDS_LIVE", False)           # even while dark
    _log(client, 1)
    _log(client, 2)
    headers = {**_player(9), **_admin_headers(monkeypatch)}
    served = client.post("/ribbit_admin/board", headers=headers, json={
        "action": "shared_board", "played_on": DAY.isoformat()}).get_json()["boards"]
    assert served == [_as_board(LETTERS, LINKS)]
    edges = client.post("/ribbit_admin/board", headers=headers, json={
        "action": "board_links", "nodes": _nodes(LETTERS)}).get_json()["edges"]
    assert edges == [list(p) for p in LINKS]


@pytest.mark.parametrize("body", [
    {"action": "log_board", "nodes": _nodes(LETTERS), "edges": [list(p) for p in LINKS],
     "played_on": DAY.isoformat(), "source": "typed"},
    {"nodes": _nodes(LETTERS), "edges": [list(p) for p in LINKS]},           # a solve
    {"action": "reject", "word": "frog", "nodes": _nodes(LETTERS), "edges": []},
])
def test_board_entry_never_logs_solves_or_votes(client, boards, monkeypatch, body):
    resp = client.post("/ribbit_admin/board", headers=_admin_headers(monkeypatch), json=body)
    assert resp.status_code == 400
    assert boards.rows == {}


def test_ribbit_has_no_approve_bar(client):
    # The public page keeps its own saved game, its Solve, and no trace of
    # the board entry. Shared code calls renderApprove() and preloaded() on
    # every load, so the public page still has to define both (CI's script
    # check only catches syntax, not a missing function).
    html = client.get("/ribbit").get_data(as_text=True)
    assert "const STORAGE_KEY = 'ribbitSolverState_v2';" in html
    assert re.search(r"function renderApprove\s*\(", html) and re.search(r"function preloaded\s*\(", html)
    assert 'id="rb-approve"' not in html and "/ribbit_admin" not in html
    assert "PRELOAD" not in html
    assert 'id="phase-solve">▶ Solve</button>' in html


# ---------------------------------------------------------------------------
# Ribbit reuses boards: an older board counts only that day's entries
# (James, 2026-11-18)
# ---------------------------------------------------------------------------

def test_a_reused_board_two_players_enter_today_is_served(client, boards):
    import routes.ribbit as ribbit
    old = "zebracowsdognewt"
    old_letters, old_links, t = ribbit.canonical(old, tuple(LINKS))
    boards.store(DAY - timedelta(days=3), "then-a", None, old_letters, old_links, t, "typed")
    for p in (1, 2, 3):
        _log(client, p)
    _log(client, 4, letters=old)
    _log(client, 5, letters=old)
    # Two of today's players agree on it, so it's one of today's boards,
    # after the one more of today's players entered.
    assert _todays(client) == [_as_board(LETTERS, LINKS), _as_board(old, LINKS)]


def test_an_old_board_you_approve_today_is_served(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    # One player entered this board weeks ago; Ribbit brings it back today
    # and James approves his game's board for today.
    old_day = DAY - timedelta(days=25)
    canon_letters, canon_links, t = ribbit.canonical(LETTERS, tuple(LINKS))
    boards.store(old_day, "then-a", None, canon_letters, canon_links, t, "typed")
    letters, links = _turned(LETTERS, LINKS)
    _typed(client, monkeypatch, cells=letters, links=links)
    assert _todays(client) == [_as_board(letters, links)]          # as he typed it
    html = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert '<td class="status-served">Served</td>' in html
    assert f"{old_day:%m-%d}<br>" in html                         # still shows when it was first seen


def test_an_old_approval_does_not_serve_an_archive_replay(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    old_day = DAY - timedelta(days=3)
    canon_letters, canon_links, t = ribbit.canonical(LETTERS, tuple(LINKS))
    boards.approve(old_day, canon_letters, canon_links, t)          # approved on its own day
    _log(client, 1)                                                # replayed today
    assert _todays(client) == []
    assert _links_for(client, LETTERS) == [list(p) for p in LINKS]   # its links still fill in
    html = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert f"first seen {old_day:%m-%d}; needs 1 more matching board" in html
    assert 'action="/ribbit_admin/approve_board"' in html           # Add can approve it for today


# ---------------------------------------------------------------------------
# The Yahoo repeat: a board approved 25 days before comes back, and the
# Shared boards tab offers last month's boards for today, one tap each
# (James, 2026-11-26)
# ---------------------------------------------------------------------------

OTHER = "abcdefghijklmnop"
THIRD = "zebracowsdognewt"


def _ago(days):
    return DAY - timedelta(days=days)


def _lag():
    import routes.ribbit as ribbit
    return ribbit.REPEAT_LAG_DAYS


def _admin_html(client, monkeypatch):
    return client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)


def _approve_repeat(client, monkeypatch, letters, played_on=DAY):
    import routes.ribbit as ribbit
    return client.post("/ribbit_admin/approve_repeat", headers=_admin_headers(monkeypatch),
                       data={"letters": ribbit.canonical(letters)[0],
                             "played_on": played_on.isoformat(), "tab": "boards"})


def _pattern_holds(client, monkeypatch, day=_ago(1)):
    """A board approved on `day` that was approved 25 days before it too."""
    _typed(client, monkeypatch, cells=THIRD, played_on=(day - timedelta(days=_lag())).isoformat())
    _typed(client, monkeypatch, cells=THIRD, played_on=day.isoformat())


def test_the_record_counts_the_days_a_board_came_back():
    import routes.ribbit as ribbit
    lag = timedelta(days=ribbit.REPEAT_LAG_DAYS)
    approval = dict(voter="admin", source="admin")
    rows = [_row(played_on=_ago(2) - lag, **approval), _row(played_on=_ago(2), **approval),
            _row(played_on=_ago(3) - lag, letters=OTHER, **approval),      # never came back
            _row(played_on=DAY - lag, letters=THIRD, **approval),          # today's: not yet counted
            _row(played_on=DAY, letters=THIRD, **approval),
            _row(played_on=_ago(8) - lag, letters=THIRD, **approval),      # past the window
            _row(played_on=_ago(8), letters=THIRD, **approval)]
    assert ribbit.repeat_record(ribbit.approved_by_day(rows), DAY) == 1


def test_the_card_offers_last_months_boards_for_today(client, boards, monkeypatch):
    _pattern_holds(client, monkeypatch)
    _typed(client, monkeypatch, cells=LETTERS, played_on=_ago(_lag()).isoformat())
    _typed(client, monkeypatch, cells=OTHER, played_on=_ago(_lag()).isoformat())
    html = _admin_html(client, monkeypatch)
    assert "Likely Yahoo board for 10-17:" in html
    assert f"one of the boards you approved on {_ago(_lag()):%m-%d}" in html
    assert "came back 1 of the last 7 days" in html
    assert html.count('action="/ribbit_admin/approve_repeat"') == 2
    assert html.count("Approve for 10-17") == 2
    # Oldest approval first, each the way it was approved.
    assert html.index("RIBB<br>ITFR<br>OGSL<br>ILYP<br>") < html.index("ABCD<br>EFGH<br>IJKL<br>MNOP<br>")
    # Yesterday's repeat says where it's listed when it was approved before.
    assert f"Approved {_ago(1) - timedelta(days=_lag()):%m-%d}, {_lag()} days before" in html
    # Nothing is served until James picks one.
    assert _todays(client) == []


def test_without_a_recent_repeat_there_is_no_card(client, boards, monkeypatch):
    _typed(client, monkeypatch, cells=LETTERS, played_on=_ago(_lag()).isoformat())
    assert "Likely Yahoo board" not in _admin_html(client, monkeypatch)
    # A repeat a week and more ago is past the window: the pattern stopped.
    _pattern_holds(client, monkeypatch, day=_ago(8))
    assert "Likely Yahoo board" not in _admin_html(client, monkeypatch)
    _pattern_holds(client, monkeypatch, day=_ago(7))
    assert "Likely Yahoo board" in _admin_html(client, monkeypatch)


def test_approving_a_repeat_serves_it_as_approved_then(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    _pattern_holds(client, monkeypatch)
    letters, links = _turned(LETTERS, LINKS)                    # James had it turned
    _typed(client, monkeypatch, cells=letters, links=links, played_on=_ago(_lag()).isoformat())
    _typed(client, monkeypatch, cells=OTHER, played_on=_ago(_lag()).isoformat())
    resp = _approve_repeat(client, monkeypatch, LETTERS)
    assert resp.status_code == 302
    assert f"success=Approved+the+{_ago(_lag()):%m-%d}+board+for+Yahoo+on+10-17" in resp.headers["Location"]
    assert _todays(client) == [dict(_as_board(letters, links), site="yahoo")]
    html = _admin_html(client, monkeypatch)
    assert "Likely Yahoo board for 10-17" not in html              # only one comes back a day
    assert f"Approved {_ago(_lag()):%m-%d}, {_lag()} days before" in html
    # It comes back on Yahoo.
    assert boards.sites[(ribbit.canonical(LETTERS)[0], DAY)] == "yahoo"



def test_a_repeat_must_have_been_approved_25_days_before(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    _typed(client, monkeypatch, cells=LETTERS, played_on=_ago(_lag() - 1).isoformat())
    canon_letters, canon_links, t = ribbit.canonical(LETTERS, tuple(LINKS))
    boards.store(_ago(_lag()), "then-a", None, canon_letters, canon_links, t, "typed")  # a player's
    before = len(boards.approvals())
    resp = _approve_repeat(client, monkeypatch, LETTERS)
    assert f"error=That+board+was+not+approved+on+{_ago(_lag()):%m-%d}" in resp.headers["Location"]
    assert len(boards.approvals()) == before
    for form in ({"letters": "short", "played_on": "2026-10-17"},
                 {"letters": "ribbitfrogslilyp", "played_on": "2026-02-30"}):
        resp = client.post("/ribbit_admin/approve_repeat", headers=_admin_headers(monkeypatch), data=form)
        assert "error=Not+a+board" in resp.headers["Location"]


def test_undo_takes_back_only_that_days_approval(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    _typed(client, monkeypatch, cells=LETTERS, played_on=_ago(_lag()).isoformat())
    _approve_repeat(client, monkeypatch, LETTERS)
    resp = client.post("/ribbit_admin/unapprove_board", headers=_admin_headers(monkeypatch),
                       data={"letters": ribbit.canonical(LETTERS)[0], "played_on": DAY.isoformat()})
    assert "success=Approval+undone" in resp.headers["Location"]
    assert _todays(client) == []
    [kept] = boards.approvals()                                     # last month's stays
    assert kept[ribbit.PLAYED_ON] == _ago(_lag())
    missing = client.post("/ribbit_admin/unapprove_board", headers=_admin_headers(monkeypatch),
                          data={"letters": ribbit.canonical(LETTERS)[0]})
    assert "error=Not+a+board" in missing.headers["Location"]


def test_the_approvals_sql(client, board_db, monkeypatch):
    # Every approval, any day (about two a day), with its site.
    db = board_db()
    assert "Likely Yahoo board" not in _admin_html(client, monkeypatch)
    [(sql, params)] = [(s, p) for s, p in db.executed if "WHERE source = %s" in s]
    assert sql.endswith(", site FROM ribbit_boards WHERE source = %s") and params == ("admin",)


def test_the_tab_still_loads_when_the_approvals_cannot_be_read(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    _log(client, 1)

    def broken():
        raise RuntimeError("gone")

    monkeypatch.setattr(ribbit, "approvals", broken)
    html = _admin_html(client, monkeypatch)
    assert "RIBB<br>ITFR<br>OGSL<br>ILYP<br>" in html and "Likely Yahoo board" not in html


# ---------------------------------------------------------------------------
# Which game an approved board is from: Puzzmo or Yahoo, said per approval
# (a board on a day), since one board can be both on different days
# (James asked, 2026-12-15)
# ---------------------------------------------------------------------------

def _site_of(boards, letters=LETTERS, day=DAY):
    import routes.ribbit as ribbit
    return boards.sites.get((ribbit.canonical(letters)[0], day))


def _set_site(client, monkeypatch, site, letters=LETTERS, played_on=DAY.isoformat()):
    import routes.ribbit as ribbit
    return client.post("/ribbit_admin/board_site", headers=_admin_headers(monkeypatch),
                       data={"letters": ribbit.canonical(letters)[0], "played_on": played_on,
                             "site": site, "tab": "boards"})


def test_approve_for_puzzmo_or_yahoo_says_which_game(client, boards, monkeypatch):
    resp = _typed(client, monkeypatch, site="puzzmo")
    assert "success=Approved+your+Puzzmo+board+for+10-17" in resp.headers["Location"]
    _typed(client, monkeypatch, cells=OTHER, site="yahoo")
    assert (_site_of(boards), _site_of(boards, OTHER)) == ("puzzmo", "yahoo")
    html = _admin_html(client, monkeypatch)
    assert html.count('<span class="site-name">Puzzmo</span>') == 1 and "Change to Yahoo" in html
    assert html.count('<span class="site-name">Yahoo</span>') == 1 and "Change to Puzzmo" in html
    # Anything else is an approval all the same, with no game said.
    _typed(client, monkeypatch, cells=THIRD, site="theribbitgame")
    assert _site_of(boards, THIRD) is None and len(boards.approvals()) == 3


def test_add_says_no_game_and_keeps_one_already_said(client, boards, monkeypatch):
    _log(client, 1)
    _approve(client, monkeypatch, boards)
    assert _site_of(boards) is None
    html = _admin_html(client, monkeypatch)
    assert re.search(r'Game:</span>\s*<button[^>]*value="puzzmo"[^>]*>Puzzmo</button>'
                     r'\s*<button[^>]*value="yahoo"[^>]*>Yahoo</button>', html)
    resp = _set_site(client, monkeypatch, "yahoo")
    assert "success=That+10-17+board+is+Yahoo" in resp.headers["Location"]
    _approve(client, monkeypatch, boards)          # Add again: the game stays
    assert _site_of(boards) == "yahoo"


def test_saying_the_game_needs_an_approval_and_a_game(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    _typed(client, monkeypatch, site="puzzmo")
    assert "success=" in _set_site(client, monkeypatch, "yahoo").headers["Location"]
    assert _site_of(boards) == "yahoo"
    assert "says+Yahoo+already" in _set_site(client, monkeypatch, "yahoo").headers["Location"]
    assert "error=That+board+was+not+approved" in _set_site(client, monkeypatch, "puzzmo", OTHER).headers["Location"]
    for form in ({"site": "theribbitgame"}, {"site": ""}, {"letters": "short"}, {"played_on": "2026-02-30"}):
        data = {"letters": ribbit.canonical(LETTERS)[0], "played_on": DAY.isoformat(), "site": "puzzmo", **form}
        resp = client.post("/ribbit_admin/board_site", headers=_admin_headers(monkeypatch), data=data)
        assert "error=Not+a+board+and+a+site" in resp.headers["Location"], form
    assert _site_of(boards) == "yahoo"


def test_the_repeat_card_offers_the_puzzmo_board_yahoo_brings_back():
    import routes.ribbit as ribbit
    earlier = DAY - timedelta(days=ribbit.REPEAT_LAG_DAYS)

    def offered(first_site, second_site):
        rows = [_row("admin", source="admin", played_on=earlier, letters=LETTERS, minute=0) + (first_site,),
                _row("admin", source="admin", played_on=earlier, letters=OTHER, minute=1) + (second_site,)]
        return [b["letters"] for b in ribbit.repeat_candidates(ribbit.approved_by_day(rows), DAY)]

    assert offered("puzzmo", "yahoo") == [LETTERS]
    assert offered("yahoo", "puzzmo") == [OTHER]
    assert offered(None, "yahoo") == [LETTERS]          # not Yahoo's own, so maybe Puzzmo's
    assert offered("puzzmo", None) == [LETTERS]
    assert offered(None, None) == [LETTERS, OTHER]       # not said: both, as before sites
    assert offered("yahoo", "yahoo") == [LETTERS, OTHER]


def test_the_repeat_card_shows_one_board_when_the_games_are_said(client, boards, monkeypatch):
    _pattern_holds(client, monkeypatch)
    _typed(client, monkeypatch, cells=LETTERS, played_on=_ago(_lag()).isoformat(), site="puzzmo")
    _typed(client, monkeypatch, cells=OTHER, played_on=_ago(_lag()).isoformat(), site="yahoo")
    card = re.search(r'<div class="repeat-card">.*?</details>', _admin_html(client, monkeypatch), re.S).group(0)
    assert f"the board you approved on {_ago(_lag()):%m-%d}" in card
    assert card.count('action="/ribbit_admin/approve_repeat"') == 1
    assert "RIBB<br>ITFR<br>OGSL<br>ILYP<br>" in card and "ABCD<br>" not in card


def test_a_board_approved_before_says_when_whatever_the_gap(client, boards, monkeypatch):
    _typed(client, monkeypatch, played_on=_ago(40).isoformat(), site="puzzmo")
    _typed(client, monkeypatch, played_on=_ago(3).isoformat())
    _typed(client, monkeypatch, site="yahoo")
    html = _admin_html(client, monkeypatch)
    assert (f"Approved {_ago(3):%m-%d}, 3 days before</span><br>"
            f'<span class="repeat-of">Approved {_ago(40):%m-%d} for Puzzmo, 40 days before') in html
    assert "Likely Yahoo board" not in html              # not the 25-day pattern


def test_the_site_sql(client, board_db, monkeypatch):
    import routes.ribbit as ribbit
    canon = ribbit.canonical(LETTERS)[0]
    db = board_db()
    _typed(client, monkeypatch, site="yahoo")
    [(sql, params)] = db.statements("INSERT INTO ribbit_boards")
    assert "updated_at, site) VALUES" in sql and "site = new.site" in sql and params[-1] == "yahoo"
    db = board_db()
    _typed(client, monkeypatch)                    # no game said: the column is left alone
    [(sql, params)] = db.statements("INSERT INTO ribbit_boards")
    assert "site" not in sql and len(params) == 8
    db = board_db()
    _set_site(client, monkeypatch, "puzzmo")
    assert db.statements("UPDATE ribbit_boards") == [
        ("UPDATE ribbit_boards SET site = %s WHERE letters = %s AND source = %s AND played_on = %s",
         ("puzzmo", canon, "admin", DAY))]


class _NoSuchColumn(Exception):
    errno = 1054                                   # MySQL: Unknown column


def test_before_the_site_column_everything_still_works(client, board_db, monkeypatch):
    # A table without the site column (older than mysql_tables/ribbit_boards.sql):
    # approvals are still saved and served, and players never notice.
    db = board_db(fail="site", error=_NoSuchColumn("Unknown column 'site' in 'field list'"))
    resp = _typed(client, monkeypatch, site="puzzmo")
    assert "success=Approved+your+Puzzmo+board" in resp.headers["Location"]
    assert "without+the+site" in resp.headers["Location"]
    assert [("site" in sql) for sql, _ in db.statements("INSERT INTO ribbit_boards")] == [True, False]
    html = _admin_html(client, monkeypatch)
    assert "Which game each board is from can't be saved yet" in html
    assert "error=No+site+column+yet" in _set_site(client, monkeypatch, "puzzmo").headers["Location"]
    before = len(db.executed)
    _todays(client)
    _links_for(client, LETTERS)
    public = [sql for sql, _params in db.executed[before:]]
    assert public and not any("site" in sql for sql in public)

# ---------------------------------------------------------------------------
# Served as approved, and a board from the admin tab opened in the editor
# (James asked, 2026-10-25)
# ---------------------------------------------------------------------------

def test_an_approval_is_served_the_way_it_was_entered(client, boards, monkeypatch):
    # Three players settle the board one way round; James approves it
    # turned. Players get it, and the admin tab shows it, as he entered it.
    for p in (1, 2, 3):
        _log(client, p)
    assert _todays(client) == [_as_board(LETTERS, LINKS)]
    letters, links = _turned(LETTERS, LINKS)
    _typed(client, monkeypatch, cells=letters, links=links)
    assert _todays(client) == [_as_board(letters, links)]
    html = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "".join(letters[r * 4:r * 4 + 4].upper() + "<br>" for r in range(4)) in html
    # Without the approval the players' way round is back.
    import routes.ribbit as ribbit
    boards.unapprove(ribbit.canonical(LETTERS)[0], DAY)
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def test_each_board_on_the_admin_tab_opens_in_the_editor(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    _log(client, 1)
    html = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    canon = ribbit.canonical(LETTERS)[0]
    assert f'href="/ribbit_admin/board?letters={canon}&amp;day=2026-10-17"' in html
    assert "Open in editor" in html


def _entry_with(client, monkeypatch, **args):
    return client.get("/ribbit_admin/board", query_string=args,
                      headers=_admin_headers(monkeypatch)).get_data(as_text=True)


def _preload(html):
    """The board the board entry opens with (its PRELOAD constant), or None."""
    return json.loads(re.search(r"const PRELOAD = (.*);\r?$", html, re.M).group(1))


def _shown(board):
    return {"letters": board["letters"], "edges": board["edges"]}


def test_the_editor_opens_the_latest_board_while_nothing_is_settled(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    letters, links = _turned(LETTERS, LINKS)
    _log(client, 1, letters, links)
    tomorrow = (DAY + timedelta(days=1)).isoformat()
    html = _entry_with(client, monkeypatch, letters=ribbit.canonical(LETTERS)[0], day=tomorrow)
    board = _preload(html)
    # In the view the tab shows it, and the tab's day is the Approve date.
    assert _shown(board) == _as_board(letters, links)
    assert board["note"] == "the latest player's board, from 10-17 06:01"
    assert f'id="rb-approve-date" value="{tomorrow}"' in html
    assert "function preloaded() {" in html


def test_the_editor_says_when_the_latest_board_is_half_drawn_or_disputed(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    _log(client, 1)
    _log(client, 2, links=[p for p in LINKS if p != (0, 5)])
    _log(client, 3, links=[p for p in LINKS if 12 not in p])         # the latest
    board = _preload(_entry_with(client, monkeypatch, letters=ribbit.canonical(LETTERS)[0]))
    assert _shown(board) == _as_board(LETTERS, [p for p in LINKS if 12 not in p])
    assert board["note"] == ("the latest player's board, from 10-17 06:03, half-drawn; "
                             "the players' links differ")


def test_the_editor_opens_the_settled_links_then_your_approval(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    canon = ribbit.canonical(LETTERS)[0]
    for p in (1, 2, 3):
        _log(client, p)
    _log(client, 4, links=LINKS + [(5, 10)])        # the latest, with a slip
    html = _entry_with(client, monkeypatch, letters=canon)
    board = _preload(html)
    assert _shown(board) == _as_board(LETTERS, LINKS)
    assert board["note"] == "the links 4 players agreed on"
    assert 'id="rb-approve-date" value="2026-10-17"' in html          # Pacific today
    letters, links = _turned(LETTERS, LINKS)
    _typed(client, monkeypatch, cells=letters, links=links)
    board = _preload(_entry_with(client, monkeypatch, letters=canon))
    assert _shown(board) == _as_board(letters, links)
    assert board["note"].startswith("your approval from 10-17 ")


@pytest.mark.parametrize("letters, message", [
    ("RIBBITFROGSLILYP", "Not a board"),
    ("short", "Not a board"),
    ("abcdefghijklmnop", "No board has those letters"),
], ids=["uppercase", "short", "unknown"])
def test_the_editor_opens_empty_for_anything_else(client, boards, monkeypatch, letters, message):
    html = _entry_with(client, monkeypatch, letters=letters, day="yesterday")
    assert _preload(html) is None and message in html
    assert 'id="rb-approve-date" value="2026-10-17"' in html


def test_the_editor_says_when_it_cant_read_the_boards(client, board_db, monkeypatch):
    import routes.ribbit as ribbit
    board_db(fail="ribbit_boards")
    resp = client.get("/ribbit_admin/board", query_string={"letters": ribbit.canonical(LETTERS)[0]},
                      headers=_admin_headers(monkeypatch))
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert _preload(html) is None and "t read the boards" in html


def test_the_typed_approval_sql(client, board_db, monkeypatch):
    import routes.ribbit as ribbit
    db = board_db()
    letters, links = _turned(LETTERS, LINKS)
    resp = _typed(client, monkeypatch, cells=letters, links=links)
    assert "success=Approved" in resp.headers["Location"]
    [(sql, params)] = db.statements("INSERT INTO ribbit_boards")
    canon_letters, canon_links, t = ribbit.canonical(letters, tuple(links))
    assert params[:6] == (DAY, "admin", canon_letters, ribbit._links_text(canon_links), t, "admin")
    assert "ON DUPLICATE KEY UPDATE" in sql and db.commits == 1


def test_a_typed_approval_says_when_the_database_fails(client, board_db, monkeypatch):
    board_db(fail="ribbit_boards")
    resp = _typed(client, monkeypatch)
    assert "error=Database+error" in resp.headers["Location"]


# ---------------------------------------------------------------------------
# Live on /ribbit, and the dark launch the flag goes back to: /ribbit logs
# boards, only /ribbit_admin/board serves them
# ---------------------------------------------------------------------------

def test_shared_boards_are_live_on_ribbit(client):
    # James's call, 2026-10-18. The other tests here set the flag; this one
    # reads it as the code ships, so turning it off is a deliberate change.
    html = client.get("/ribbit").get_data(as_text=True)
    assert 'id="rb-shared"' in html and "const SHARED_BOARDS = true;" in html

def test_while_dark_ribbit_logs_but_serves_nothing(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    monkeypatch.setattr(ribbit, "SHARED_BOARDS_LIVE", False)
    _log(client, 1)
    _log(client, 2)
    assert len(boards.rows) == 2                     # logged...
    assert _todays(client) == []                   # ...but not served, even when asked directly
    assert _links_for(client, LETTERS) is None
    # James's board entry serves it, behind the password.
    headers = {**_player(9), **_admin_headers(monkeypatch)}
    served = client.post("/ribbit_admin/board", headers=headers, json={
        "action": "shared_board", "played_on": DAY.isoformat()}).get_json()["boards"]
    assert served == [_as_board(LETTERS, LINKS)]
    edges = client.post("/ribbit_admin/board", headers=headers, json={
        "action": "board_links", "nodes": _nodes(LETTERS)}).get_json()["edges"]
    assert edges == [list(p) for p in LINKS]


def test_while_dark_the_public_page_shows_none_of_it(client, monkeypatch):
    import routes.ribbit as ribbit
    monkeypatch.setattr(ribbit, "SHARED_BOARDS_LIVE", False)
    html = client.get("/ribbit").get_data(as_text=True)
    for hidden in ('id="rb-shared"', "Players entered more than one board today",
                   "Do I have to type the board in?", 'id="phase-clear"'):
        assert hidden not in html, f"/ribbit shows {hidden!r} before it's live"
    # It still logs: the page sends finished boards, to its own route.
    assert "action: 'log_board'" in html
    assert "const SHARED_BOARDS = false;" in html and 'const POST_URL = "/ribbit";' in html


# ---------------------------------------------------------------------------
# What players see
# ---------------------------------------------------------------------------

def test_ribbit_page_ships_the_shared_board_hooks(client, monkeypatch):
    import routes.ribbit as ribbit
    monkeypatch.setattr(ribbit, "SHARED_BOARDS_LIVE", True)
    html = client.get("/ribbit").get_data(as_text=True)
    for hook in ('id="rb-shared"', 'id="rb-shared-picks"', "rb-shared-pick",
                 "Other players already entered today's board for you. Tap it to load it.",
                 "Players entered more than one board today. Tap the one that matches your game.",
                 "data.boards", 'id="phase-clear"',
                 "action: 'shared_board'", "action: 'board_links'", "action: 'log_board'"):
        assert hook in html, f"ribbit.html lost {hook}"


def test_the_faq_explains_the_shared_board_without_numbers(client, monkeypatch):
    import routes.ribbit as ribbit
    monkeypatch.setattr(ribbit, "SHARED_BOARDS_LIVE", True)
    html = client.get("/ribbit").get_data(as_text=True)
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    faq = next(b for b in map(json.loads, blocks) if b.get("@type") == "FAQPage")
    answers = {q["name"]: q["acceptedAnswer"]["text"] for q in faq["mainEntity"]}
    assert "tap the one that matches your game" in answers["Do I have to type the board in?"]
    assert "Do I have to type the board in?" in html.split("Frequently Asked Questions")[1]
    lowered = html.lower()
    for hint in ("2 players", "3 players", "two players", "three players", "serve_"):
        assert hint not in lowered, f"page hints at how many boards it takes: {hint!r}"


def test_the_board_entry_page_has_the_paste_box_and_players_dont(client, boards, monkeypatch):
    assert_paste_box(client, _admin_headers(monkeypatch), "/ribbit_admin/board", "/ribbit", "rb")


# ---------------------------------------------------------------------------
# A square the game starts as a frog: no letter, no links (2026-12-03)
# ---------------------------------------------------------------------------

# LETTERS with its bottom-left square a frog, and the links that never touch it.
FROG_LETTERS = LETTERS[:12] + "*" + LETTERS[13:]
FROG_LINKS = [p for p in LINKS if 12 not in p]


def _frog_body(letters):
    """The page's board: nodes for the lettered squares, frogs for the rest."""
    return {"nodes": [{"id": i, "letter": ch} for i, ch in enumerate(letters) if ch != "*"],
            "frogs": [i for i, ch in enumerate(letters) if ch == "*"]}


def _log_frog(client, player, letters=FROG_LETTERS, links=FROG_LINKS, status=200):
    body = {"action": "log_board", "edges": [list(p) for p in links],
            "played_on": DAY.isoformat(), "source": "typed", **_frog_body(letters)}
    resp = client.post("/ribbit", headers=_player(player), json=body)
    assert resp.status_code == status
    return resp


def test_a_board_that_starts_with_a_frog_is_logged_and_served(client, boards):
    import routes.ribbit as ribbit
    _log_frog(client, 1)
    _log_frog(client, 2)
    # Turned a quarter, the frog turns with the board: still one board.
    _log_frog(client, 3, *_turned(FROG_LETTERS, FROG_LINKS))
    canon = ribbit.canonical(FROG_LETTERS, tuple(FROG_LINKS))[0]
    assert canon.count("*") == 1 and len(canon) == 16
    assert {row[ribbit.LETTERS] for row in boards.rows.values()} == {canon}
    result = ribbit.consensus(boards.with_letters(canon))
    assert result["players"] == 3 and result["half_drawn"] == 0
    assert _todays(client) == [_as_board(FROG_LETTERS, FROG_LINKS)]
    # Typing those 15 letters and the frog fills in the links.
    links = client.post("/ribbit", headers=_player(9), json={
        "action": "board_links", **_frog_body(FROG_LETTERS)}).get_json()["edges"]
    assert links == [list(p) for p in FROG_LINKS]


def test_a_frog_board_with_an_unlinked_letter_is_half_drawn(client, boards):
    import routes.ribbit as ribbit
    links = [p for p in FROG_LINKS if 15 not in p]
    for player in (1, 2, 3):
        _log_frog(client, player, links=links)
    canon = ribbit.canonical(FROG_LETTERS)[0]
    result = ribbit.consensus(boards.with_letters(canon))
    assert result["players"] == 0 and result["half_drawn"] == 3
    assert _todays(client) == []


@pytest.mark.parametrize("patch", [
    {"edges": [list(p) for p in FROG_LINKS] + [[12, 13]]},         # a link to the frog
    {"frogs": [12, 13]},                                            # a frog on a letter
    {"frogs": [12, 12]},
    {"frogs": [16]},
    {"frogs": [True]},
    {"frogs": "12"},
    {"frogs": list(range(13))},                                     # fewer than 4 letters left
    {"frogs": []},                                                  # a square left empty
], ids=["link", "onletter", "twice", "offgrid", "bool", "string", "toomany", "missing"])
def test_malformed_frog_boards_are_a_400_and_store_nothing(client, boards, patch):
    body = {"action": "log_board", "edges": [list(p) for p in FROG_LINKS],
            "played_on": DAY.isoformat(), "source": "typed", **_frog_body(FROG_LETTERS)}
    body.update(patch)
    assert client.post("/ribbit", headers=_player(1), json=body).status_code == 400
    assert boards.rows == {}


def test_you_can_approve_a_board_with_a_frog(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    resp = _typed(client, monkeypatch, cells=FROG_LETTERS, links=FROG_LINKS)
    assert "success=Approved+your+board" in resp.headers["Location"]
    [row] = boards.approvals()
    assert row[ribbit.LETTERS] == ribbit.canonical(FROG_LETTERS)[0]
    assert _todays(client) == [_as_board(FROG_LETTERS, FROG_LINKS)]
    # The Shared boards tab shows the frog, and the editor opens the board.
    html = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "🐸" in html
    page = client.get("/ribbit_admin/board?letters=" + row[ribbit.LETTERS],
                      headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "No board has those letters" not in page and "Not a board" not in page


@pytest.mark.parametrize("form, error", [
    ({"links": FROG_LINKS + [(12, 13)]}, "Not+a+board"),               # links the frog
    ({"links": [p for p in FROG_LINKS if 15 not in p]}, "Every+tile+needs+a+link"),
    ({"cells": "*" * 13 + "abc"}, "Not+a+board"),                       # 3 letters
], ids=["link", "unlinked", "toofew"])
def test_typed_approve_refuses_a_bad_frog_board(client, boards, monkeypatch, form, error):
    form = {"cells": FROG_LETTERS, "links": FROG_LINKS, **form}
    resp = _typed(client, monkeypatch, **form)
    assert f"error={error}" in resp.headers["Location"]
    assert boards.approvals() == []


def test_board_letters_may_hold_frogs():
    import routes.ribbit as ribbit
    assert ribbit._is_letters(FROG_LETTERS) and ribbit._is_letters(LETTERS)
    assert not ribbit._is_letters("*" * 13 + "abc")
    assert not ribbit._is_letters(LETTERS[:15] + ".")
    assert not ribbit._is_letters(LETTERS.upper())
    assert ribbit._every_tile_linked(tuple(FROG_LINKS), FROG_LETTERS)
    assert not ribbit._every_tile_linked(tuple(FROG_LINKS), LETTERS)


def test_the_page_knows_frog_squares(client):
    html = client.get("/ribbit").get_data(as_text=True)
    assert 'data-tool="frog"' in html and "const FROG = '*';" in html
    assert "frogs: frogCells()" in html


# ---------------------------------------------------------------------------
# A board typed partway through the game: the tiles the game has frogged
# typed as frogs (2026-12-04)
# ---------------------------------------------------------------------------

# LETTERS three tiles in: cells 0, 5 and 10 frogged, and the links left.
PART_FROGS = (0, 5, 10)
PART_LETTERS = "".join("*" if i in PART_FROGS else ch for i, ch in enumerate(LETTERS))
PART_LINKS = [p for p in LINKS if not set(p) & set(PART_FROGS)]


def _mirrored(letters, links):
    """The board flipped left to right: (r, c) -> (r, 3 - c)."""
    move = [r * 4 + (3 - c) for r, c in (divmod(i, 4) for i in range(16))]
    out = [""] * 16
    for i, ch in enumerate(letters):
        out[move[i]] = ch
    return "".join(out), sorted(tuple(sorted((move[a], move[b]))) for a, b in links)


def _settle_whole_board(client):
    for player in (1, 2, 3):
        _log(client, player)
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def test_partway_view_matches_any_turn_and_nothing_else():
    import routes.ribbit as ribbit
    assert ribbit.partway_view(PART_LETTERS, LETTERS) == 0
    turned = _turned(PART_LETTERS, [])[0]
    assert ribbit.partway_view(turned, LETTERS) is not None
    assert ribbit.partway_view(_mirrored(PART_LETTERS, [])[0], LETTERS) is not None
    # The same board, a mistyped letter, or fewer frogs than the other board.
    assert ribbit.partway_view(LETTERS, LETTERS) is None
    assert ribbit.partway_view(PART_LETTERS[:15] + "q", LETTERS) is None
    assert ribbit.partway_view(LETTERS, PART_LETTERS) is None
    # A board that starts with a frog: its partway copies keep that frog.
    assert ribbit.partway_view("*" + FROG_LETTERS[1:], FROG_LETTERS) == 0
    assert ribbit.partway_view(LETTERS[:5] + "*" + LETTERS[6:], FROG_LETTERS) is None


def test_a_board_typed_partway_through_isnt_logged(client, boards):
    _settle_whole_board(client)
    before = dict(boards.rows)
    # Turned a quarter and with its frogs: the same board, three tiles in.
    _log_frog(client, 4, *_turned(PART_LETTERS, PART_LINKS))
    # A day later on the player's clock still counts.
    body = {"action": "log_board", "edges": [list(p) for p in PART_LINKS],
            "played_on": (DAY + timedelta(days=1)).isoformat(), "source": "typed",
            **_frog_body(PART_LETTERS)}
    assert client.post("/ribbit", headers=_player(5), json=body).status_code == 200
    assert boards.rows == before


def test_a_board_typed_partway_through_gets_the_whole_boards_links(client, boards):
    _settle_whole_board(client)
    letters, links = _mirrored(PART_LETTERS, PART_LINKS)
    got = client.post("/ribbit", headers=_player(9), json={
        "action": "board_links", "played_on": DAY.isoformat(), **_frog_body(letters)}).get_json()["edges"]
    assert got == [list(p) for p in links]
    # A page from before the date was sent: Pacific's today.
    got = client.post("/ribbit", headers=_player(9), json={
        "action": "board_links", **_frog_body(letters)}).get_json()["edges"]
    assert got == [list(p) for p in links]
    # A mistyped letter matches nothing.
    typo = PART_LETTERS[:15] + "q"
    assert client.post("/ribbit", headers=_player(9), json={
        "action": "board_links", **_frog_body(typo)}).get_json()["edges"] is None


def test_partway_links_need_a_settled_board(client, boards):
    _log(client, 1)                     # one player: nothing settled yet
    assert client.post("/ribbit", headers=_player(9), json={
        "action": "board_links", **_frog_body(PART_LETTERS)}).get_json()["edges"] is None


def test_partway_boards_fold_on_admin_and_are_never_served(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    # Two players three tiles in, before anyone logs the whole board: stored
    # (nothing to match yet), and two identical boards would settle it...
    _log_frog(client, 1, PART_LETTERS, PART_LINKS)
    _log_frog(client, 2, PART_LETTERS, PART_LINKS)
    assert len(boards.rows) == 2
    # ...but once the whole board comes in, it's a partway copy: not served.
    _log(client, 3)
    assert _todays(client) == []
    html = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "1 board entered partway through the game, hidden" in html
    part = ribbit.canonical(PART_LETTERS)[0]
    whole = ribbit.canonical(LETTERS)[0]
    # The whole board is in the table, the partway one only in the fold.
    table, fold = html.split("entered partway through the game, hidden")
    assert f"letters={whole}" in table and f"letters={part}" not in table
    assert f'value="{part}"' in fold
    # James can still approve a partway board: then it's served, and it's
    # back in the table with its Undo, not folded away.
    boards.approve(DAY, part, ribbit.canonical(PART_LETTERS, tuple(PART_LINKS))[1], 0)
    assert _todays(client) == [_as_board(PART_LETTERS, PART_LINKS)]
    html = client.get("/ribbit_admin", headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    assert "entered partway through the game, hidden" not in html
    assert 'action="/ribbit_admin/unapprove_board"' in html


def test_a_partway_board_is_never_offered_when_its_whole_board_has_another_date(client, boards):
    # Players' dates run a day either side of the board's: the whole board
    # logged only under the next day still marks the copy as partway.
    _log_frog(client, 1, PART_LETTERS, PART_LINKS)
    _log_frog(client, 2, PART_LETTERS, PART_LINKS)
    _log(client, 3, played_on=DAY + timedelta(days=1))
    assert _todays(client) == []


# ---------------------------------------------------------------------------
# Today's boards in the page itself, named, with hints (2026-12-31)
# ---------------------------------------------------------------------------

def _page(client):
    return client.get("/ribbit").get_data(as_text=True)


def _drawn(html):
    """The boards in the HTML before any script runs: [(letters, game)]."""
    picks = re.findall(r'<button type="button" class="rb-shared-pick".*?</button>', html, re.S)
    return [("".join(re.findall(r"<span>(\w)</span>", pick)),
             (re.findall(r'rb-shared-game">(\w+)<', pick) or [None])[0]) for pick in picks]


def _hidden(html, element_id):
    return " hidden" in re.search(rf'<[^>]* id="{element_id}"[^>]*>', html).group(0)


def test_todays_boards_are_in_the_html_with_their_games(client, boards, monkeypatch):
    # Search engines and the first paint get them without a script or a fetch.
    _typed(client, monkeypatch, site="puzzmo")
    _typed(client, monkeypatch, cells=OTHER, site="yahoo")
    html = _page(client)
    assert _drawn(html) == [(LETTERS, "Puzzmo"), (OTHER, "Yahoo")]
    assert not _hidden(html, "rb-shared") and not _hidden(html, "rb-shared-many")
    assert _hidden(html, "rb-shared-one") and _hidden(html, "rb-soon")
    # Above everything for typing one in.
    assert html.index('id="rb-shared"') < html.index('id="rb-phase"') < html.index('id="rb-board-wrap"')
    # The page's own lookup gives the same names.
    assert [b["site"] for b in _todays(client)] == ["puzzmo", "yahoo"]


def test_a_board_no_one_named_is_offered_without_a_name(client, boards):
    _log(client, 1)
    _log(client, 2)
    assert _drawn(_page(client)) == [(LETTERS, None)]
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def test_a_game_is_named_only_on_its_own_day(client, boards, monkeypatch):
    # Yahoo has served Puzzmo's old boards: another day's name could be wrong.
    _typed(client, monkeypatch, site="puzzmo", played_on=_ago(3).isoformat())
    _log(client, 1)
    _log(client, 2)
    assert _todays(client) == [_as_board(LETTERS, LINKS)]


def test_with_no_board_in_the_page_says_when(client, boards):
    html = _page(client)
    assert _drawn(html) == [] and _hidden(html, "rb-shared") and _hidden(html, "rb-hints")
    assert not _hidden(html, "rb-soon")
    assert "Today's boards are usually in by 9 AM Eastern. You can type yours in now.</p>" in html


def test_the_names_failing_never_costs_the_boards(client, boards, monkeypatch, capsys):
    import routes.ribbit as ribbit
    from monitoring import alerts

    def broken(day):
        raise RuntimeError("no names")

    _typed(client, monkeypatch, site="puzzmo")
    monkeypatch.setattr(ribbit, "board_sites", broken)
    alerts.reset_throttle()
    assert _todays(client) == [_as_board(LETTERS, LINKS)]
    assert "check=ribbit_board_read_failed" in capsys.readouterr().out


def test_the_game_names_sql(board_db):
    import routes.ribbit as ribbit
    db = board_db(rows={"SELECT letters, site": [("abc", "yahoo")]})
    assert ribbit.board_sites(DAY) == {"abc": "yahoo"}
    [(sql, params)] = db.executed
    assert "played_on = %s" in sql and "site IS NOT NULL" in sql and params == ("admin", DAY)


def test_hints_are_dated_and_never_give_the_word_away(client, boards, monkeypatch):
    _typed(client, monkeypatch, site="puzzmo")
    html = _page(client)
    assert "Today's Ribbit hints - Saturday, October 17" in html.replace("&#39;", "'")
    box = re.search(r'<details class="rb-hints".*?</div>\s*</details>', html, re.S).group(0)
    assert "<h3>Puzzmo</h3>" in box and box.count('<details class="rb-hint">') == 3
    hints = client.post("/ribbit", json={"action": "shared_board", "played_on": DAY.isoformat()}).get_json()["hints"]
    [board] = hints["boards"]
    assert board["site"] == "puzzmo" and len(board["steps"]) == 3
    assert all(step in box for step in board["steps"])
    assert "trib" not in " ".join(board["steps"]).lower()


def test_ribbit_hints_pick_a_word_the_game_should_know():
    from functions.all_words import ribbit_hints

    def word(w, pop):
        return {"word": w, "len": len(w), "pop": pop}

    # A longer word hardly anyone uses is passed over; of two as long, the
    # more common one. The page's rare-word mark (2) is no bar.
    assert ribbit_hints([word("platens", 1.3), word("plan", 5.0)])[2] == "PL_____ (7)"
    assert ribbit_hints([word("zyzzyvas", 0.4), word("planets", 3.9), word("platens", 2.1), word("plan", 5.0)]) == [
        "The longest word to look for has 7 letters.", "It starts with P.", "PL_____ (7)"]
    assert ribbit_hints([word("zyzzyvas", 0.4)])[2] == "ZY______ (8)"     # nothing else to go on
    assert ribbit_hints([]) == []


def test_boards_are_read_once_a_minute_and_an_approval_shows_at_once(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    monkeypatch.setattr(ribbit._offers, "fresh", 60)
    reads = []
    real = ribbit.rows_logged_between
    monkeypatch.setattr(ribbit, "rows_logged_between", lambda *days: reads.append(days) or real(*days))
    assert _drawn(_page(client)) == [] and _todays(client) == []
    assert len(reads) == 1
    _typed(client, monkeypatch, site="puzzmo")
    assert _drawn(_page(client)) == [(LETTERS, "Puzzmo")]
    _set_site(client, monkeypatch, "yahoo")
    assert _drawn(_page(client)) == [(LETTERS, "Yahoo")]
    client.post("/ribbit_admin/unapprove_board", headers=_admin_headers(monkeypatch),
                data={"letters": ribbit.canonical(LETTERS)[0], "played_on": DAY.isoformat(), "tab": "boards"})
    assert _drawn(_page(client)) == []


def test_a_failed_read_keeps_the_last_boards(client, boards, monkeypatch):
    import routes.ribbit as ribbit
    _typed(client, monkeypatch, site="puzzmo")
    assert _drawn(_page(client)) == [(LETTERS, "Puzzmo")]

    def down(first, last):
        raise RuntimeError("outage")

    monkeypatch.setattr(ribbit, "rows_logged_between", down)
    assert _drawn(_page(client)) == [(LETTERS, "Puzzmo")]
