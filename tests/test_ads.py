"""Where AdSense loads at all (extensions.show_ads and real_site): on public
pages of the live site, and nowhere else.

Pages are rendered as the live site by passing base_url. Nothing here
requests an ad or reaches a database.
"""

import sys

import pytest

from support import LIVE, LOADER, _ScriptedDB, _admin_headers, _password_pages

LOCAL = "http://localhost"
STAGING = "https://apple-apps-staging.herokuapp.com"


def _page(client, path, base_url=LIVE, **kw):
    resp = client.get(path, base_url=base_url, **kw)
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


def test_public_pages_on_the_live_site_load_adsense(client):
    for path in ("/smush", "/wordle"):
        html = _page(client, path)
        assert LOADER in html and 'rel="dns-prefetch" href="https://pagead2' in html


def test_off_the_live_site_adsense_never_even_loads(client):
    for base_url in (LOCAL, STAGING):
        assert LOADER not in _page(client, "/smush", base_url=base_url)


def test_password_only_pages_load_no_ads(client, flask_app, monkeypatch):
    # Every page behind the admin password, now and future, renders without
    # AdSense (extensions.show_ads), so none of them needs an AdSense
    # exclusion (James asked, 2026-11-26). Every database read is a fake.
    for name, module in list(sys.modules.items()):
        if (name == "crowd" or name.startswith("routes.")) and hasattr(module, "db_cursor"):
            monkeypatch.setattr(module, "db_cursor", _ScriptedDB())
    headers = _admin_headers(monkeypatch)
    pages = _password_pages(flask_app)
    # The walk has to keep finding them.
    assert {"/jj_admin", "/ribbit_admin", "/ribbit_admin/board", "/smush_admin", "/blossom_admin",
            "/4x6_admin", "/etl_dash/1", "/espresso"} <= set(pages)
    for path in pages:
        resp = client.get(path, base_url=LIVE, headers=headers)
        assert resp.status_code == 200, path
        assert LOADER not in resp.get_data(as_text=True), path
    # The same browser, back on a public page, gets them again.
    assert LOADER in _page(client, "/ribbit", headers=headers)


@pytest.mark.parametrize("host, live", [
    ("www.jamesapplewhite.com", True),
    ("jamesapplewhite.com", True),
    ("www.jamesapplewhite.com:443", True),
    ("evil-jamesapplewhite.com", False),
    ("jamesapplewhite.com.example.net", False),
    ("apple-apps-staging.herokuapp.com", False),
    ("localhost:5000", False),
])
def test_only_the_live_site_counts(flask_app, host, live):
    from extensions import real_site
    with flask_app.test_request_context("/", base_url=f"https://{host}"):
        assert real_site() is live


def test_a_forwarded_host_header_cannot_change_the_host(client, monkeypatch):
    # Neither Heroku nor Cloudflare sets X-Forwarded-Host, so anyone sending
    # one is choosing it (app.py's ProxyFix leaves it alone). The host that
    # arrived decides the ads, the www redirect and the admin forms' check.
    claim = {"X-Forwarded-Host": "www.jamesapplewhite.com"}
    assert LOADER not in _page(client, "/smush", base_url=STAGING, headers=claim)
    assert _page(client, "/smush", headers={"X-Forwarded-Host": "jamesapplewhite.com"})
    evil = {"Origin": "https://evil.example", "X-Forwarded-Host": "evil.example"}
    resp = client.post("/smush_admin/add_word", headers=dict(_admin_headers(monkeypatch), **evil))
    assert resp.status_code == 403


def test_the_privacy_policy_says_how_to_opt_out(client):
    html = _page(client, "/privacy-policy", base_url=LOCAL)
    assert 'href="https://myadcenter.google.com"' in html
    assert 'href="https://www.aboutads.info"' in html
