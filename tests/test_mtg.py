"""Tests for the /mtg route's freshness + caching behavior.

The route reads a CSV published once a day to a fixed CloudFront URL. Instead of a
timer it keys freshness off the CSV's own ``today_price_date`` stamp, and uses a
conditional GET (ETag) so it only re-downloads when the file actually changes.
These tests drive that logic with a fake ``requests.get`` so they touch no network,
and exercise the route end to end so cache state is set up the way the app sets it.
"""

import threading
from datetime import datetime
from types import SimpleNamespace

import pytest

import routes.dashboards as dashboards


# --- fixtures / helpers ----------------------------------------------------

@pytest.fixture(autouse=True)
def _isolate_mtg_cache(monkeypatch):
    """The render memo lives for the whole session: give each test an empty
    one (monkeypatch puts the real one back afterwards)."""
    monkeypatch.setattr(dashboards, "_mtg", {"entry": None, "expires": 0.0})


@pytest.fixture
def fake_get(monkeypatch):
    """Replace requests.get with a queue-driven fake that records each call."""
    ctl = SimpleNamespace(calls=[], queue=[])

    def _get(url, headers=None, timeout=None):
        ctl.calls.append({"url": url, "headers": headers or {}})
        return ctl.queue.pop(0)

    monkeypatch.setattr(dashboards.requests, "get", _get)
    return ctl


def _today():
    return datetime.now(dashboards.PST).strftime('%Y-%m-%d')


def _csv_bytes(data_date):
    """A minimal but complete MTG CSV (one row) stamped with ``data_date``."""
    header = ("today_price_date,tcgplayer_id,name,set_name,set_type,released_at,"
              "today_price,1wk_ago_price,1wk_diff,2wk_ago_price,2wk_diff,"
              "4wk_ago_price,4wk_diff")
    row = (f"{data_date},12345,Black Lotus,Alpha,core,1993-08-05,"
           "100.0,90.0,1.11,80.0,1.25,70.0,1.43")
    return f"{header}\n{row}\n".encode()


class FakeResponse:
    def __init__(self, status_code=200, content=b"", etag=None):
        self.status_code = status_code
        self.content = content
        self.headers = {"ETag": etag} if etag else {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


# --- tests -----------------------------------------------------------------

def test_cold_cache_downloads_and_renders(client, fake_get):
    fake_get.queue.append(FakeResponse(200, _csv_bytes(_today()), etag='"v1"'))

    resp = client.get("/mtg")

    assert resp.status_code == 200
    assert b"Black Lotus" in resp.data
    assert len(fake_get.calls) == 1


def test_today_data_serves_from_cache_without_hitting_cdn(client, fake_get):
    # First request populates the cache with today-dated data...
    fake_get.queue.append(FakeResponse(200, _csv_bytes(_today()), etag='"v1"'))
    assert client.get("/mtg").status_code == 200

    # ...so the second request must not touch the CDN at all (fast path).
    resp = client.get("/mtg")
    assert resp.status_code == 200
    assert len(fake_get.calls) == 1  # still just the first request's call
    # Each view is a visit row, the cached one too.
    import extensions
    assert [p[1] for sql, p in list(extensions._log_queue.queue) if sql == extensions.APP_VISITS_SQL] == ["mtg_prices.html"] * 2


def test_stale_cache_revalidates_with_conditional_get(client, fake_get):
    # First request lands an OLD-dated file (e.g. it's the pre-refresh window).
    fake_get.queue.append(FakeResponse(200, _csv_bytes("2000-01-01"), etag='"old"'))
    first = client.get("/mtg")

    # Second request: data isn't today's, so the route revalidates. Source
    # unchanged -> bodyless 304 -> serve the copy we already rendered.
    fake_get.queue.append(FakeResponse(304))
    second = client.get("/mtg")

    assert second.status_code == 200
    assert second.data == first.data
    assert fake_get.calls[1]["headers"].get("If-None-Match") == '"old"'


def test_new_file_replaces_stale_cache(client, fake_get):
    fake_get.queue.append(FakeResponse(200, _csv_bytes("2000-01-01"), etag='"old"'))
    client.get("/mtg")

    # The daily file lands: revalidation returns 200 with today's data + new ETag.
    fake_get.queue.append(FakeResponse(200, _csv_bytes(_today()), etag='"new"'))
    resp = client.get("/mtg")
    assert resp.status_code == 200
    assert b"Black Lotus" in resp.data

    # Now we hold today's data, so a third request takes the fast path (no call).
    client.get("/mtg")
    assert len(fake_get.calls) == 2


def test_upstream_error_falls_back_to_cached_copy(client, fake_get, monkeypatch):
    fake_get.queue.append(FakeResponse(200, _csv_bytes("2000-01-01"), etag='"old"'))
    first = client.get("/mtg")

    def _boom(url, headers=None, timeout=None):
        raise ConnectionError("CloudFront unreachable")

    monkeypatch.setattr(dashboards.requests, "get", _boom)
    resp = client.get("/mtg")

    assert resp.status_code == 200
    assert resp.data == first.data  # rode out the blip on the last good copy


def test_cold_cache_plus_upstream_down_returns_500(client, monkeypatch):
    # Nothing cached and the source is unreachable: the one case it can't serve.
    def _boom(url, headers=None, timeout=None):
        raise ConnectionError("CloudFront unreachable")

    monkeypatch.setattr(dashboards.requests, "get", _boom)
    assert client.get("/mtg").status_code == 500


def test_failed_rebuild_releases_the_lock(client, monkeypatch):
    """A rebuild that raises must not strand the lock and wedge every later request."""
    def _boom(url, headers=None, timeout=None):
        raise ConnectionError("CloudFront unreachable")

    monkeypatch.setattr(dashboards.requests, "get", _boom)
    client.get("/mtg")

    assert not dashboards._mtg_rebuild_lock.locked()


def test_concurrent_misses_rebuild_only_once(flask_app, monkeypatch):
    """The R14 fix: a burst of cold-cache requests must produce ONE rebuild.

    Reproduces 2026-09-05, where ~16 link-preview crawlers hit /mtg within seconds
    of the upstream file republishing and every one of them rendered the full page
    concurrently. The winner is held inside ``requests.get`` until all the losers
    have queued on the lock, so the overlap is deterministic rather than timing luck.
    """
    entered = threading.Event()   # winner has reached the upstream call
    release = threading.Event()   # main thread lets the winner finish
    calls = []
    calls_lock = threading.Lock()

    def _get(url, headers=None, timeout=None):
        with calls_lock:
            calls.append(url)
        entered.set()
        release.wait(timeout=10)
        return FakeResponse(200, _csv_bytes(_today()), etag='"v1"')

    monkeypatch.setattr(dashboards.requests, "get", _get)

    results = []
    results_lock = threading.Lock()

    def _fetch():
        c = flask_app.test_client()
        c.environ_base["HTTP_X_FORWARDED_PROTO"] = "https"
        resp = c.get("/mtg")
        with results_lock:
            results.append(resp.status_code)

    threads = [threading.Thread(target=_fetch) for _ in range(8)]
    for t in threads:
        t.start()

    # Only unblock the winner once the other seven are parked on the lock.
    assert entered.wait(timeout=10), "no thread reached the upstream fetch"
    release.set()
    for t in threads:
        t.join(timeout=20)

    assert not any(t.is_alive() for t in threads), "a thread never finished"
    assert results == [200] * 8
    assert len(calls) == 1, f"expected a single rebuild, got {len(calls)}"
