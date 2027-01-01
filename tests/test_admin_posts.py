"""Password-only routes: every one asks for the password, a form another site
posts is refused, password and all, and admin pages can't be framed by
another site (extensions.py
verify_password and keep_admin_out_of_frames). /4x6's own tests check what
its forms do when they get through. Nothing here reaches a database.
"""

import re

import pytest
from support import _admin_headers, _needs_password
FROM_ELSEWHERE = [{'Sec-Fetch-Site': 'cross-site'}, {'Sec-Fetch-Site': 'same-site'},
                  {'Origin': 'https://evil.example'}, {'Origin': 'null'},
                  {'Sec-Fetch-Site': 'cross-site', 'Origin': 'http://localhost'}]


def _password_only_requests(flask_app):
    """(method, URL) for every method of every password-only route."""
    adapter = flask_app.url_map.bind('localhost')
    sent = set()
    for rule in flask_app.url_map.iter_rules():
        if not _needs_password(flask_app.view_functions[rule.endpoint]):
            continue
        values = {name: 1 if type(conv).__name__ == 'IntegerConverter' else 'x'
                  for name, conv in rule._converters.items()}
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            sent.add((method, adapter.build(rule.endpoint, values, method=method)))
    return sorted(sent)


def _admin_post_urls(flask_app):
    """A URL for every password-only route that takes a POST."""
    return [url for method, url in _password_only_requests(flask_app) if method == 'POST']


def test_every_password_only_route_refuses_a_request_without_it(client, flask_app):
    # A real request, not just the decorator: each game's admin pages and
    # forms, found from the routes, so a new one is covered on its own.
    sent = _password_only_requests(flask_app)
    for method, url in sent:
        resp = client.open(url, method=method)
        assert resp.status_code == 401, (method, url, resp.status_code)
        assert resp.headers['WWW-Authenticate'].startswith('Basic'), (method, url)
    # The walk has to keep finding them. Blossom's word forms are the two
    # outside an admin-looking path, so the walk below can't vouch for them.
    assert len(sent) > 120
    assert {('GET', '/jj_admin'), ('GET', '/etl_dash/1'), ('GET', '/weaver_admin/board'),
            ('POST', '/smush_admin/add_word'), ('POST', '/espresso/log'),
            ('POST', '/add_word'), ('POST', '/remove_word')} <= set(sent)


def test_every_admin_post_from_another_site_is_refused(client, flask_app, monkeypatch):
    headers = _admin_headers(monkeypatch)
    urls = _admin_post_urls(flask_app)
    assert len(urls) > 40 and '/smush_admin/add_word' in urls and '/4x6_admin/remove_board' in urls
    for url in urls:
        for sent in FROM_ELSEWHERE:
            resp = client.post(url, headers=dict(headers, **sent))
            assert resp.status_code == 403, (url, sent, resp.status_code)


def test_the_check_comes_before_the_password(client, monkeypatch):
    _admin_headers(monkeypatch)
    assert client.post('/smush_admin/add_word', headers={'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    # From this site with no password: the usual login prompt.
    assert client.post('/smush_admin/add_word', headers={'Sec-Fetch-Site': 'same-origin'}).status_code == 401


def test_a_refused_post_is_not_a_wrong_password(client, flask_app, monkeypatch):
    import extensions
    headers = _admin_headers(monkeypatch)
    hits = []
    monkeypatch.setattr(extensions.limiter, 'enabled', True)
    monkeypatch.setattr(extensions, '_login_locked', lambda ip: False)
    monkeypatch.setattr(extensions, 'password_matches', lambda value: hits.append(value))
    with flask_app.test_request_context('/smush_admin/add_word', method='POST',
                                        headers=dict(headers, **{'Sec-Fetch-Site': 'cross-site'})):
        with pytest.raises(Exception) as refused:
            extensions.verify_password('test-user', 'test-pass')
    assert getattr(refused.value, 'code', None) == 403 and hits == []


@pytest.mark.parametrize('sent', [{}, {'Sec-Fetch-Site': 'same-origin'}, {'Origin': 'http://localhost'},
                                  {'Sec-Fetch-Site': 'same-origin', 'Origin': 'null'}])
def test_a_form_on_this_site_gets_through(client, monkeypatch, sent):
    resp = client.post('/smush_admin/add_word', headers=dict(_admin_headers(monkeypatch), **sent),
                       data={'word': 'x'})
    assert resp.status_code == 302


def test_reading_an_admin_page_and_public_posts_are_left_alone(client, monkeypatch):
    other = {'Sec-Fetch-Site': 'cross-site', 'Origin': 'https://evil.example'}
    assert client.get('/jj_admin', headers=dict(_admin_headers(monkeypatch), **other)).status_code == 200
    assert client.post('/wordiply', headers=other, json={'search_string': 'row'}).status_code == 200


def test_only_admin_pages_refuse_other_sites_frames(client, monkeypatch):
    headers = _admin_headers(monkeypatch)
    assert client.get('/jj_admin', headers=headers).headers['X-Frame-Options'] == 'SAMEORIGIN'
    assert client.get('/4x6_admin/board', headers=headers).headers['X-Frame-Options'] == 'SAMEORIGIN'
    # The same browser on a public page, and a visitor's.
    assert 'X-Frame-Options' not in client.get('/smush', headers=headers).headers
    assert 'X-Frame-Options' not in client.get('/smush').headers


def test_every_reply_keeps_its_type_and_asks_for_https(client, monkeypatch):
    # nosniff on public, admin and JSON replies alike (app.py). HSTS comes
    # from Flask-SSLify, on secure requests only: the client fixture sends
    # X-Forwarded-Proto https, as Heroku's router does, so these are. Whatever
    # replaces SSLify must still send it.
    for resp in (client.get('/'), client.get('/jj_admin', headers=_admin_headers(monkeypatch)),
                 client.post('/wordiply', json={'search_string': 'row'})):
        assert resp.headers['X-Content-Type-Options'] == 'nosniff'
        assert resp.headers['Strict-Transport-Security'].startswith('max-age=')


# Paths only an admin should reach. Every route on one needs the password
# decorator: the walks above, in test_routes and in test_ads all start from
# the routes that already have it, so a route that forgot it would be
# invisible to them.
PRIVATE = re.compile(r'_admin|_dev\b|^/(jj_admin|etl_dash|espresso)')


def test_every_private_looking_route_needs_the_password(client, flask_app):
    private = set()
    for rule in flask_app.url_map.iter_rules():
        if not PRIVATE.search(rule.rule):
            continue
        if rule.rule == '/etl_dash':
            # It only sends you on to round 1, which asks for the password.
            assert client.get('/etl_dash').headers['Location'].endswith('/etl_dash/1')
            continue
        if rule.rule == '/espresso/pour':
            # A program sends these, with a key of its own (tests/test_espresso_pours.py).
            assert client.post('/espresso/pour').status_code == 401
            continue
        private.add(rule.rule)
        assert _needs_password(flask_app.view_functions[rule.endpoint]), f'{rule.rule} works without the password'
    # The walk has to keep finding them.
    assert len(private) > 40
    assert {'/jj_admin', '/smush_admin/add_word', '/4x6_admin/remove_board', '/etl_dash/<int:round>',
            '/espresso', '/espresso/log', '/ribbit_dev'} <= private
