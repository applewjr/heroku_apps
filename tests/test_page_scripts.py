"""Every page's inline scripts parse, and no public page shows an em dash.

The pages carry about 1 MB of inline JavaScript and there is no JS toolchain
here (test_thread_static.py lints /thread's only). One stray brace stops every
button on a page while the page still answers 200, so neither the smoke tests
nor the hourly web probes would notice.

Each <script> without a src is checked as the page renders it: JSON-LD with
json.loads, JavaScript with `node --check`, which parses without running
anything. Node isn't installed locally, so the JavaScript check skips there.
It runs in CI, which every deploy waits for, and there a missing Node fails it
instead of skipping. Module scripts (there are none) aren't checked.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

from test_ads import _password_pages
from test_blossom import _ScriptedDB, _admin_headers, blossom_client  # noqa: F401 - blossom_client is a fixture
from test_routes import GET_OK

SCRIPT = re.compile(r'<script\b([^>]*)>(.*?)</script\s*>', re.S | re.I)
TYPE = re.compile(r'\btype\s*=\s*["\']([^"\']*)["\']', re.I)
SRC = re.compile(r'\bsrc\s*=', re.I)
JS_TYPES = {'', 'text/javascript', 'application/javascript'}
JSON_LD = {'application/ld+json'}


def _public_pages(client):
    """(name, html) for every public HTML page, plus a Blossom results page.
    The client is blossom_client, so the results page reads no database."""
    pages = []
    for path in GET_OK:
        resp = client.get(path)
        assert resp.status_code == 200, path
        if resp.mimetype == 'text/html':
            pages.append((path, resp.get_data(as_text=True)))
    resp = client.post('/blossom', data={'must_have': 't', 'may_have': 'raine', 'petal_letter': 's'})
    assert resp.status_code == 200
    pages.append(('/blossom results', resp.get_data(as_text=True)))
    return pages


def _admin_pages(client, flask_app, monkeypatch):
    """(name, html) for every password page, each database read a fake as in
    test_ads.test_password_only_pages_load_no_ads."""
    for name, module in list(sys.modules.items()):
        if (name == 'crowd' or name.startswith('routes.')) and hasattr(module, 'db_cursor'):
            monkeypatch.setattr(module, 'db_cursor', _ScriptedDB())
    headers = _admin_headers(monkeypatch)
    pages = []
    for path in _password_pages(flask_app):
        resp = client.get(path, headers=headers)
        if resp.status_code == 200 and resp.mimetype == 'text/html':
            pages.append((path, resp.get_data(as_text=True)))
    return pages


def _scripts(pages, types):
    """(where, source) for each inline script whose type is in `types`, where
    is the page and the script's place on it."""
    found = []
    for page, html in pages:
        for number, match in enumerate(SCRIPT.finditer(html), 1):
            attrs, source = match.groups()
            kind = TYPE.search(attrs)
            if SRC.search(attrs) or (kind.group(1).strip().lower() if kind else '') not in types:
                continue
            found.append((f'{page} script {number}', source))
    return found


def test_the_structured_data_on_every_page_parses(blossom_client, flask_app, monkeypatch):
    # Search Console reports a block that doesn't parse as an error.
    pages = _public_pages(blossom_client) + _admin_pages(blossom_client, flask_app, monkeypatch)
    blocks = _scripts(pages, JSON_LD)
    assert len(blocks) > 20          # the walk has to keep finding them
    for where, source in blocks:
        try:
            json.loads(source)
        except ValueError as error:
            pytest.fail(f'{where}: {error}')


def test_the_javascript_on_every_page_parses(blossom_client, flask_app, monkeypatch, tmp_path):
    node = shutil.which('node')
    if node is None:
        if os.environ.get('CI') == 'true':
            pytest.fail('Node is missing in CI, so no page JavaScript was checked')
        pytest.skip('Node is not installed here; CI runs this check')
    pages = _public_pages(blossom_client) + _admin_pages(blossom_client, flask_app, monkeypatch)
    scripts = _scripts(pages, JS_TYPES)
    assert len(scripts) > 100        # the walk has to keep finding them
    # The same script on many pages (the menu's, say) is checked once.
    unique = {}
    for where, source in scripts:
        unique.setdefault(hashlib.sha1(source.encode('utf-8')).hexdigest(), (where, source))
    failures = []
    for digest, (where, source) in sorted(unique.items()):
        path = tmp_path / f'{digest}.js'
        path.write_text(source, encoding='utf-8')
        run = subprocess.run([node, '--check', str(path)], capture_output=True, text=True, timeout=60)
        if run.returncode:
            # Node's report names the file and line; its stack trace says nothing more.
            report = run.stderr.replace(str(path), where).split('\n    at ')[0]
            failures.append(f'{where}:\n{report.strip()}')
    assert not failures, '\n\n'.join(failures)


def test_no_public_page_shows_an_em_dash(blossom_client):
    # James's style rule for everything the site says.
    for page, html in _public_pages(blossom_client):
        for dash in ('\u2014', '&mdash;', '&#8212;', '&#x2014;'):
            assert dash not in html.lower(), f'{page} has an em dash ({dash})'
