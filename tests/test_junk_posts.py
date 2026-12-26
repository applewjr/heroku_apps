"""Every public POST takes junk without a 500.

The endpoints come from the app's own routes (every POST that doesn't need
the password), so a new one is covered as soon as it exists. Each gets the
bodies a scanner, a broken client or an old cached page might send: no body,
the wrong type, broken JSON, text that can't be encoded, numbers too big to
read, a malformed Origin. Every action name a route dispatches on is sent
too, with every field the wrong type, so the checks past the action are
reached. The three /js-error 500s fixed on 2026-12-15 (a lone surrogate, a
bad Origin, huge iOS digits) were this kind.

A 4xx, a 200 or a redirect are all fine: the point is the code never fails.
The database is down here (conftest.py), as in an outage, and pages fail
safe through that.
"""

import importlib
import io
import pkgutil
import re
from pathlib import Path

import pytest

from support import _needs_password

ROUTES = Path(__file__).resolve().parent.parent / "routes"

# Field names the routes read, each sent as a type it doesn't expect.
WRONG_TYPES = {
    "action": None, "played_on": [], "word": 5, "words": "x", "letters": {}, "source": [], "board": 7,
    "key": {}, "site": [], "mode": 9, "day": [], "kind": {}, "tiles": "x", "marks": "x", "line": {},
    "center": [], "petals": 3, "cells": "x", "rows": 5, "colors": "x", "answers": 5, "text": [],
    "grid": "x", "start": 5, "end": [], "clues": "x", "names": 1, "lengths": "x", "exclude": 4,
    "use_day": "x", "guesses": "x", "message": [], "page": {}, "play": [], "score": "x",
}

JUNK = {
    "no body": {},
    "empty form": {"data": {}},
    "plain text": {"data": "hello", "content_type": "text/plain"},
    "broken JSON": {"data": '{"action": ', "content_type": "application/json"},
    "JSON null": {"data": "null", "content_type": "application/json"},
    "JSON list": {"json": [1, "a", None]},
    "JSON string": {"json": "word"},
    "JSON nested too deep": {"data": "[" * 5000 + "]" * 5000, "content_type": "application/json"},
    "lone surrogates": {"data": '{"action": "\\ud800", "word": "\\udfff", "line": "\\ud83d", "message": "\\udc00"}',
                        "content_type": "application/json"},
    "numbers too big": {"data": '{"day": 1e999, "key": ' + "9" * 5000 + ', "played_on": -1e999, "score": 1e999}',
                        "content_type": "application/json"},
    "bad UTF-8 form": {"data": b"word=%FF%FE&action=%C0%80&letters=\xff&must_have=%ED%A0%80",
                       "content_type": "application/x-www-form-urlencoded"},
    "form junk": {"data": {"action": "\x00", "word": "a" * 5000, "letters": ["a", "b"], "must_have": "<b>",
                           "may_have": "%", "petal_letter": "12", "current_count": "-1"}},
    # A function: the client closes the file it sends, so each request needs its own.
    "a file": lambda: {"data": {"word": (io.BytesIO(b"\x00\xff"), "x.bin")},
                       "content_type": "multipart/form-data"},
    "malformed Origin": {"json": {"action": "x"}, "headers": {"Origin": "http://[::1"}},
}


def _public_posts(flask_app):
    adapter = flask_app.url_map.bind("localhost")
    urls = set()
    for rule in flask_app.url_map.iter_rules():
        if "POST" in rule.methods and not _needs_password(flask_app.view_functions[rule.endpoint]):
            values = {name: "x" for name in rule.arguments}
            urls.add(adapter.build(rule.endpoint, values, method="POST"))
    return sorted(urls)


def _action_names():
    """Every action a route dispatches on: its ACTIONS tuples, and the names
    it compares `action` with."""
    names = set()
    for info in pkgutil.iter_modules([str(ROUTES)]):
        module = importlib.import_module(f"routes.{info.name}")
        for attr, value in vars(module).items():
            if attr.endswith("ACTIONS") and isinstance(value, (tuple, list, set, frozenset)):
                names |= {v for v in value if isinstance(v, str)}
        source = (ROUTES / f"{info.name}.py").read_text(encoding="utf-8")
        for compared in re.findall(r"\baction\s*(?:==|in)\s*(\([^)]*\)|\{[^}]*\}|'[^']*'|\"[^\"]*\")", source):
            names |= set(re.findall(r"['\"]([a-z_]+)['\"]", compared))
    return sorted(names)


def _bodies():
    bodies = dict(JUNK)
    for action in _action_names():
        bodies[f"{action}, every field the wrong type"] = {"json": dict(WRONG_TYPES, action=action)}
        bodies[f"{action}, every field empty"] = {"json": {k: "" for k in WRONG_TYPES} | {"action": action}}
    return bodies


def test_every_public_post_takes_junk_without_a_500(client, flask_app, monkeypatch):
    # /any_word searches every word for a body with no filters, a tenth of a
    # second each: a short list keeps this test quick, and it is about the
    # input, not the results.
    import routes.wordgames as wordgames
    monkeypatch.setattr(wordgames, "words", set(sorted(wordgames.words)[:2000]))
    # /chainle's todays_rounds takes no input, so any body reads the rounds.
    import routes.chainle as chainle
    monkeypatch.setattr(chainle, "rows_on", lambda first, last: [])
    urls = _public_posts(flask_app)
    bodies = _bodies()
    # The walks have to keep finding them.
    assert len(urls) > 25 and {"/blossom", "/js-error", "/feedback", "/weaver"} <= set(urls)
    assert len(bodies) > 40 and "log_board, every field the wrong type" in bodies
    failed = []
    for url in urls:
        for name, sent in bodies.items():
            try:
                status = client.post(url, **(sent() if callable(sent) else sent)).status_code
            except Exception as exc:    # the test client raises what a 500 would hide
                failed.append((url, name, f"{type(exc).__name__}: {exc}"[:160]))
                continue
            if status >= 500:
                failed.append((url, name, status))
    assert failed == []
