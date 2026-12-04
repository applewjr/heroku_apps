"""Ribbit's Frog Frenzy (functions/ribbit_frenzy.py and its two routes).

Made-up boards and words only: the plan tests build solver results by hand,
the route tests use a made-up board and dictionary words.
"""

import pytest

from functions import ribbit_frenzy as fz

LEFT_CELLS = sorted(fz.SIDES[fz.LEFT])     # columns 0-1
RIGHT_CELLS = sorted(fz.SIDES[fz.RIGHT])   # columns 2-3


def _w(word, nodes, pop=5.0):
    return {'word': word, 'len': len(word), 'pop': pop, 'nodes': list(nodes)}


# Every tile has words of its own side, and two words cross the middle.
LEFT_WORDS = [_w('lefta', (0, 1, 4, 5)), _w('leftb', (8, 9, 12, 13))]
RIGHT_WORDS = [_w('righta', (2, 3, 6, 7)), _w('rightb', (10, 11, 14, 15))]
CROSS = [_w('crossa', (1, 2)), _w('crossb', (13, 14))]


# --- the bonus round ---------------------------------------------------------------

def test_frogs_fall_straight_down():
    grid = [1, 2, 0, 0,
            0, 0, 0, 3,
            4, 0, 0, 0,
            0, 1, 0, 0]
    assert fz.fall(grid) == (0, 0, 0, 0,
                             0, 0, 0, 0,
                             1, 2, 0, 0,
                             4, 1, 0, 3)


def test_a_group_is_two_or_more_of_a_color_touching_on_a_side_or_corner():
    grid = [1, 0, 0, 2,
            0, 1, 0, 0,
            0, 0, 3, 3,
            4, 0, 0, 1]
    assert fz.groups(grid) == [[0, 5], [10, 11]]


def _apply(grid, group):
    after = list(grid)
    for cell in group:
        after[cell] = 0
    return list(fz.fall(after))


def test_the_tap_order_pops_every_frog_with_legal_taps():
    grid = [1, 2, 3, 4,
            1, 2, 3, 4,
            2, 1, 4, 3,
            2, 1, 4, 3]
    steps = fz.clear_order(grid)
    assert steps
    state = grid
    for step in steps:
        assert step['grid'] == state
        assert step['group'] in fz.groups(state)
        state = _apply(state, step['group'])
    assert not any(state)


def test_frogs_with_no_way_to_clear_them_say_so():
    # No two frogs of a color touch: no first tap at all.
    assert fz.clear_order([1, 2, 1, 2, 3, 4, 3, 4, 1, 2, 1, 2, 3, 4, 3, 4]) is None
    # Taps to make, but every order strands a frog on its own.
    stranded = [2, 3, 3, 4,
                4, 1, 2, 1,
                1, 4, 4, 2,
                1, 3, 3, 2]
    assert len(fz.groups(stranded)) == 5 and fz.clear_order(stranded) is None


def test_an_empty_grid_and_a_hole_are_fine():
    assert fz.clear_order([0] * 16) == []
    # A square with no frog (one the game started as a frog, say).
    grid = [0, 0, 0, 0,
            0, 0, 0, 0,
            0, 0, 2, 2,
            0, 1, 1, 0]
    steps = fz.clear_order(grid)
    assert [s['group'] for s in steps] in ([[10, 11], [13, 14]], [[13, 14], [10, 11]])


# --- the word order ----------------------------------------------------------------

def test_the_first_side_is_the_one_whose_other_side_is_covered():
    # The left tiles have no words of their own: playing the right side
    # first would frog them early through the crossing words. So left first.
    words = [*RIGHT_WORDS, *CROSS, _w('leftc', (0, 4, 8, 12))]
    words += [_w('bridge', (1, 5, 9, 13, 2, 6))]
    p = fz.plan(words, set())
    assert p['side'] == fz.LEFT
    # Mirrored: right first.
    mirrored = [*LEFT_WORDS, *CROSS, _w('rightc', (3, 7, 11, 15)),
                _w('bridge', (2, 6, 10, 14, 1, 5))]
    assert fz.plan(mirrored, set())['side'] == fz.RIGHT


def test_the_frogs_so_far_pick_the_side_then_the_page_does():
    words = [*LEFT_WORDS, *RIGHT_WORDS, *CROSS]
    assert fz.plan(words, {3})['side'] == fz.RIGHT
    assert fz.plan(words, {0})['side'] == fz.LEFT
    assert fz.plan(words, set(), side=fz.RIGHT)['side'] == fz.RIGHT
    # Frogs on both sides: the side the page was told stays.
    assert fz.plan(words, {0, 3}, side=fz.RIGHT)['side'] == fz.RIGHT


def test_first_side_words_come_first_then_the_rest():
    words = [*LEFT_WORDS, *RIGHT_WORDS, *CROSS]
    p = fz.plan(words, set(), side=fz.LEFT)
    first = set(p['order'][:p['first']])
    assert first == {'lefta', 'leftb', 'crossa', 'crossb'}
    assert set(p['order'][p['first']:]) == {'righta', 'rightb'}
    assert p['stage'] == 'first' and p['frogs'] == 0 and p['of'] == 8


def test_words_through_a_weak_tile_go_last_on_the_first_side():
    # Tile 2 (right side) has only a crossing word: it is weak, so that
    # word waits until the rest of the left side is played.
    words = [*LEFT_WORDS, _w('crossa', (1, 2), pop=6.0), _w('rightc', (3, 6, 7)),
             _w('rightb', (10, 11, 14, 15))]
    p = fz.plan(words, set(), side=fz.LEFT)
    assert p['weak'] == [2]
    assert p['order'][p['first'] - 1] == 'crossa'


@pytest.mark.parametrize('frogs, words, stage', [
    (set(), [*LEFT_WORDS, *RIGHT_WORDS], 'first'),
    ({0, 1, 4, 5}, [LEFT_WORDS[1], *RIGHT_WORDS], 'first'),
    (set(LEFT_CELLS), RIGHT_WORDS, 'second'),
    ({0, 1, 4, 5, 2}, [LEFT_WORDS[1], RIGHT_WORDS[1]], 'slipped'),
    ({0, 1, 4, 5}, RIGHT_WORDS, 'missing'),
    (set(range(16)), [], 'done'),
])
def test_stages(frogs, words, stage):
    assert fz.plan(words, frogs, side=fz.LEFT)['stage'] == stage


def test_missing_names_the_first_side_tiles_no_listed_word_reaches():
    p = fz.plan(RIGHT_WORDS, {0, 1, 4, 5}, side=fz.LEFT)
    assert p['missing'] == [8, 9, 12, 13]


def test_a_square_the_game_starts_as_a_frog_counts_on_its_side():
    # The 2026-12-03 board's bottom-left square: a frog before any word.
    p = fz.plan([*LEFT_WORDS, *RIGHT_WORDS], {12})
    assert p['side'] == fz.LEFT and p['frogs'] == 1


# --- the routes --------------------------------------------------------------------

# A made-up board: FROG / LEAP / STIN / KYDU, linked along each row and down
# the outside columns.
LETTERS = "frogleapstinkydu"
LINKS = [[0, 1], [1, 2], [2, 3], [4, 5], [5, 6], [6, 7], [8, 9], [9, 10], [10, 11],
         [12, 13], [13, 14], [14, 15], [0, 4], [4, 8], [8, 12], [3, 7], [7, 11], [11, 15]]


@pytest.fixture
def no_db(monkeypatch):
    import crowd
    import routes.ribbit as ribbit
    from test_blossom import _ScriptedDB
    monkeypatch.setattr(ribbit, "_ribbit_words", {"value": None, "expires": 0.0})
    monkeypatch.setattr(ribbit, "db_cursor", _ScriptedDB())
    monkeypatch.setattr(crowd, "db_cursor", _ScriptedDB())


@pytest.fixture
def dev(monkeypatch):
    """The admin password, for /ribbit_dev: Frenzy lives there until it's
    ready for players (James, 2026-12-03)."""
    from test_blossom import _admin_headers
    return _admin_headers(monkeypatch)


def _solve(client, path="/ribbit", headers=None, **extra):
    body = {"nodes": [{"id": i, "letter": ch} for i, ch in enumerate(LETTERS)], "edges": LINKS,
            "min_len": 4, **extra}
    resp = client.post(path, json=body, headers=headers)
    assert resp.status_code == 200
    return resp.get_json()


def test_a_frenzy_solve_returns_the_words_in_plan_order(client, no_db, dev):
    plain = _solve(client, "/ribbit_dev", dev)
    assert "frenzy" not in plain
    reply = _solve(client, "/ribbit_dev", dev, frenzy=True, frenzy_side="right")
    frenzy = reply["frenzy"]
    assert frenzy["side"] == "right" and frenzy["stage"] == "first"
    assert set(frenzy) == {"side", "stage", "first", "weak", "missing", "frogs", "of"}
    # The same words, the first side's first.
    assert sorted(r["word"] for r in reply["results"]) == sorted(r["word"] for r in plain["results"])
    right = fz.SIDES[fz.RIGHT]
    head = reply["results"][:frenzy["first"]]
    assert head and all(set(r["nodes"]) & right for r in head)
    # A cleared tile and a junk side: the frogs decide.
    reply = _solve(client, "/ribbit_dev", dev, frenzy=True, frenzy_side="up", disabled=[0])
    assert reply["frenzy"]["side"] == "left" and reply["frenzy"]["frogs"] == 1
    # A side that isn't even text (unhashable, too) is ignored, not a 500.
    for junk in (["left"], {"side": "left"}, 1):
        reply = _solve(client, "/ribbit_dev", dev, frenzy=True, frenzy_side=junk, disabled=[3])
        assert reply["frenzy"]["side"] == "right"


def test_the_public_page_never_plans_frenzy(client, no_db):
    plain = _solve(client)
    reply = _solve(client, frenzy=True, frenzy_side="right")
    assert "frenzy" not in reply and reply["results"] == plain["results"]
    grid = [1, 2, 3, 4, 1, 2, 3, 4, 2, 1, 4, 3, 2, 1, 4, 3]
    assert client.post("/ribbit", json={"action": "frog_clear", "grid": grid}).status_code == 400


def test_the_tap_order_route(client, dev):
    grid = [1, 2, 3, 4, 1, 2, 3, 4, 2, 1, 4, 3, 2, 1, 4, 3]
    reply = client.post("/ribbit_dev", json={"action": "frog_clear", "grid": grid}, headers=dev).get_json()
    assert reply["clearable"] and reply["steps"][0]["grid"] == grid
    reply = client.post("/ribbit_dev", json={"action": "frog_clear", "grid": [1, 2, 1, 2, 3, 4, 3, 4] * 2},
                        headers=dev).get_json()
    assert reply == {"clearable": False, "steps": []}


@pytest.mark.parametrize("grid", [
    [1] * 15, [1] * 17, [5] + [1] * 15, [-1] + [1] * 15, [True] + [1] * 15, ["1"] * 16, "1" * 16, None,
])
def test_a_bad_grid_is_a_400(client, dev, grid):
    resp = client.post("/ribbit_dev", json={"action": "frog_clear", "grid": grid}, headers=dev)
    assert resp.status_code == 400


def test_ribbit_dev_needs_the_password(client):
    assert client.get("/ribbit_dev").status_code == 401
    assert client.post("/ribbit_dev", json={"action": "frog_clear", "grid": [0] * 16}).status_code == 401


def test_frenzy_shows_on_ribbit_dev_only(client, dev):
    page = client.get("/ribbit_dev", headers=dev).get_data(as_text=True)
    assert 'id="rb-fz"' in page and "['frenzy', '🐸 Frenzy order']" in page
    assert "How do I get Frog Frenzy in Ribbit?" in page and "'ribbitDevState_v1'" in page
    assert "const POST_URL = \"/ribbit_dev\"" in page
    public = client.get("/ribbit").get_data(as_text=True)
    for hidden in ('id="rb-fz"', "'frenzy', '", "Frog Frenzy helper", "How do I get Frog Frenzy",
                   "rb-side-band", "ribbit_dev", "ribbitDevState"):
        assert hidden not in public, hidden
    # Squares that start as frogs stay public.
    assert 'data-tool="frog"' in public
