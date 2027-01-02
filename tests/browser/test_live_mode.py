"""monitoring/browser_check.py's live mode, the way the staging deploy loads
pages, against the local copy of the app. Staging shares prod's database, so
a page there may send only what reads. test_pages_load.py loads every page
this way; here, what the mode itself does.
"""

import pytest

import extensions


def _visit_rows(suffix):
    return [params[1] for sql, params in list(extensions._log_queue.queue)
            if sql == extensions.APP_VISITS_SQL and params[1].endswith(suffix)]


@pytest.mark.parametrize('live', [False, True])
def test_a_solve_on_load_logs_no_use_in_live_mode(visit, live):
    # Semantle solves on load with first_solve set. Locally that logs a use;
    # in live mode the flag is taken out first.
    v = visit(live=live)
    v.open('/semantle')
    v.assert_clean()
    assert bool(_visit_rows('(solve)')) is not live


@pytest.mark.parametrize('page, url, body', [
    ('/about', '/game-play', '{"game": "umbra"}'),
    ('/circuits', '/circuits', '{"action": "log_board"}'),
])
def test_a_write_in_live_mode_is_blocked_and_reported(visit, page, url, body):
    v = visit(live=True)
    v.open(page)
    v.page.evaluate("""([url, body]) => fetch(url, {method: 'POST', body: body,
                                                    headers: {'Content-Type': 'application/json'}})
                                         .catch(() => {})""", [url, body])
    v.settle()
    assert any(p.startswith('page sent a write, blocked: POST %s' % url) for p in v.problems), v.problems
    assert _visit_rows('(play)') == []
