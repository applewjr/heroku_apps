"""The helpers every page's writes go through (extensions.transaction and
named_lock), and those behind the day's boards (crowd.first_seen and
serve_top). Each game's own tests cover its statements; these cover what the
helpers promise."""

import importlib
from datetime import date, datetime
from itertools import permutations

import pytest

import crowd
from extensions import named_lock, transaction
from support import _ScriptedDB


def _run(db):
    return [sql for sql, _params in db.executed]


def test_a_transaction_commits_once_after_its_writes():
    db = _ScriptedDB()
    with db() as (conn, cursor), transaction(conn, cursor):
        cursor.execute("INSERT INTO t VALUES (1)")
        assert db.commits == 0
    assert _run(db) == ["START TRANSACTION", "INSERT INTO t VALUES (1)"] and db.commits == 1


@pytest.mark.parametrize("rollback_fails", [False, True])
def test_a_failed_write_rolls_back_and_its_own_error_reaches_the_caller(rollback_fails):
    db = _ScriptedDB(fail="ROLLBACK" if rollback_fails else None)
    with pytest.raises(ValueError, match="the page's own error"):
        with db() as (conn, cursor), transaction(conn, cursor):
            raise ValueError("the page's own error")
    assert _run(db) == ["START TRANSACTION", "ROLLBACK"] and db.commits == 0


def test_a_failed_commit_rolls_back():
    db = _ScriptedDB()
    with pytest.raises(RuntimeError, match="lost"):
        with db() as (conn, cursor):
            def commit():
                raise RuntimeError("lost")
            conn.commit = commit
            with transaction(conn, cursor):
                pass
    assert _run(db)[-1] == "ROLLBACK"


def test_a_lock_is_let_go_after_the_commit_and_after_an_error():
    db = _ScriptedDB(answers={"GET_LOCK": (1,), "RELEASE_LOCK": (1,)})
    with pytest.raises(ValueError):
        with db() as (conn, cursor), named_lock(cursor, "game:voter:day", 3), transaction(conn, cursor):
            raise ValueError("no")
    assert db.executed == [("SELECT GET_LOCK(%s, %s)", ("game:voter:day", 3)), ("START TRANSACTION", None),
                           ("ROLLBACK", None), ("SELECT RELEASE_LOCK(%s)", ("game:voter:day",))]


@pytest.mark.parametrize("answer", [(0,), (None,), None])
def test_nothing_runs_without_the_lock(answer):
    # 0 is a timeout and NULL an error; neither may let the write through.
    db = _ScriptedDB(answers={"GET_LOCK": answer})
    with pytest.raises(RuntimeError, match="still running"):
        with db() as (_conn, cursor), named_lock(cursor, "game:voter:day", 3):
            cursor.execute("INSERT INTO t VALUES (1)")
    assert _run(db) == ["SELECT GET_LOCK(%s, %s)"]


def test_serve_top_keeps_the_pages_order_and_says_why_the_rest_wait():
    # The order is the page's own: Circuits, Ribbit and Typeshift put approved
    # boards in the order they were approved, which only they know.
    groups = [{'n': n, 'why': None, 'served': False} for n in (3, 1, 2)]
    assert crowd.serve_top(groups, 2, lambda g: g['n']) == [3, 1]
    assert [(g['served'], g['why']) for g in groups] == [
        (True, None), (True, None), (False, 'past the limit of boards a day')]
    assert crowd.serve_top([], 2, lambda g: g['n']) == []


DEC_1, DEC_2, DEC_3 = (date(2026, 12, d) for d in (1, 2, 3))


def _row(rt, day, voter, source=None, **columns):
    """A page's board row, by its own column numbers: one voter, on a network
    of their own."""
    if source is None:
        source = getattr(rt, 'SOURCE_GUESSES', None) or getattr(rt, 'SOURCE_SCORES', None) or rt.BOARD_SOURCES[0]
    columns.update(SOURCE=source, VOTER=voter, PREFIX=f'net-{voter}', PLAYED_ON=day,
                   UPDATED=datetime(day.year, day.month, day.day, 12))
    row = [None] * 20
    for name, value in columns.items():
        row[getattr(rt, name)] = value
    return tuple(row)


@pytest.mark.parametrize("game", ['connections', 'contexto', 'cube_clear', 'four_by_six', 'four_by_three',
                                  'guess_the_phrase', 'semantle', 'strands', 'typeshift', 'weaver'])
def test_a_boards_first_day_counts_each_days_networks_apart(game):
    # One device with a wrong clock can't date a board, so a day needs enough
    # networks of its own: they never add up across days.
    rt = importlib.import_module(f'routes.{game}')
    least = getattr(rt, 'PAST_MIN_NETWORKS', None) or rt.ARCHIVE_MIN_NETWORKS
    assert least == 2
    early, second, third = _row(rt, DEC_1, 'a'), _row(rt, DEC_2, 'b'), _row(rt, DEC_2, 'c')
    for rows in permutations([early, second, third]):
        assert rt.first_seen(list(rows)) == DEC_2
    assert rt.first_seen([early, second]) is None
    assert rt.first_seen([third, second, _row(rt, DEC_1, 'admin', rt.APPROVAL)]) == DEC_1


def test_one_early_entry_does_not_make_a_weaver_board_a_past_puzzle():
    rt = importlib.import_module('routes.weaver')
    rows = [_row(rt, day, voter, BOARD='cold:warm') for day, voter in ((DEC_1, 'a'), (DEC_2, 'b'), (DEC_2, 'c'))]
    offered, groups = rt.todays_boards(rows, DEC_2)
    assert [b['board'] for b in offered] == ['cold:warm']
    assert (groups[0]['first_seen'], groups[0]['why'], groups[0]['served']) == (DEC_2, None, True)
    # The next day it is one: two networks had it on December 2.
    offered, groups = rt.todays_boards(rows + [_row(rt, DEC_3, v, BOARD='cold:warm') for v in 'de'], DEC_3)
    assert offered == [] and groups[0]['why'] == 'a past puzzle, first seen 12-02'
