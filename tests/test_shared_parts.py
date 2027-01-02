"""The parts many pages have alike, each checked once for all of them: the FAQ
and the admin paste box. What is a page's own stays in that page's tests.

A new solver gets the FAQ check by being in support.GET_OK, and the paste box
check by a row in PASTE_BOXES.
"""

import html as html_lib
import json
import re

import pytest

from support import GET_OK, _admin_headers


# ---------------------------------------------------------------------------
# The FAQ, written twice: as JSON-LD for search engines and as the section
# players see. A stray quote breaks the JSON, and an edit to one copy only
# makes them disagree.
# ---------------------------------------------------------------------------

NO_FAQ = {'/', '/fixer', '/umbra', '/tiltconnect4', '/kintsugi', '/thread', '/doghorse', '/dogs', '/about',
          '/privacy-policy', '/feedback', '/blossom_feedback', '/feedback_received', '/robots.txt', '/sitemap.xml',
          '/ads.txt'}

# Where the two copies differ, as of 2027-01-01. Once a page is fixed, take it
# out of here and the full check covers it.
ANSWERS_DIFFER = {'/wordle', '/smush', '/ribbit', '/any_word', '/blossom'}      # the same questions, some answers in other words
ONLY_IN_ONE = {      # questions that only one of the copies has
    '/firsts': ['Why does marking tiles gone help?'],
    '/smush': ['What is the best Smush strategy?', 'What is a pangram in Smush?'],
}

# What a page's FAQ has to tell players, whatever else changes in it.
SAYS = {
    '/4x3': ['midnight where you are', 'perfect game'],
    '/connections': ['midnight where you are', 'Four mistakes'],
    '/strands': ['midnight where you are', 'spangram', 'earn a hint'],
    '/typeshift': ['midnight US Central'],
    '/wordiply': ['What if Wordiply refuses a word?'],
}


def _plain(text):
    """Without tags and spaces: a link in an answer breaks its lines elsewhere."""
    return re.sub(r'\s+', '', html_lib.unescape(re.sub(r'<[^>]+>', '', text)))


@pytest.mark.parametrize('path', [path for path in GET_OK if path not in NO_FAQ])
def test_the_faq_is_the_same_for_search_engines_and_players(client, path):
    html = client.get(path).get_data(as_text=True)
    blocks = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
    faq = next(d for d in map(json.loads, blocks) if d.get('@type') == 'FAQPage')
    told = [(_plain(q['name']), _plain(q['acceptedAnswer']['text'])) for q in faq['mainEntity']]
    section = re.search(r'Frequently Asked Questions</h2>(.*?)</section>', html, re.S).group(1)
    shown = [_plain(p) for p in re.findall(r'<p[^>]*>(.*?)</p>', section, re.S)]
    shown = list(zip(shown[::2], shown[1::2], strict=True))
    assert told and len(dict(told)) == len(told)

    for question in map(_plain, ONLY_IN_ONE.get(path, ())):
        assert (question in dict(told)) != (question in dict(shown)), question
        told, shown = ([pair for pair in copy if pair[0] != question] for copy in (told, shown))
    if path in ANSWERS_DIFFER:
        assert [q for q, _a in shown] == [q for q, _a in told]
    else:
        assert shown == told
    said = ' '.join(q + a for q, a in told)
    for words in SAYS.get(path, ()):
        assert _plain(words) in said, words


# ---------------------------------------------------------------------------
# The admin paste box (templates/_paste_board.html): James pastes a whole
# board on a board entry page and taps Fill the board. The public page has
# none of it.
# ---------------------------------------------------------------------------

# The public page, its id prefix, what else its board entry page has, and what
# else its players must never get.
PASTE_BOXES = [
    ('/circuits', 'cc', (), ()),
    ('/typeshift', 'ts', (), ()),
    ('/4x3', 'fbt', (), ()),
    ('/4x6', 'fbs', (), ()),
    ('/firsts', 'fst', (), ('checkPasted',)),
    ('/cube_clear', 'cbc', (), ()),
    ('/spelltower', 'spt', (), ()),
    ('/bongo', 'bgo', (), ()),
    ('/ribbit', 'rb', (), ()),
    ('/connections', 'con', (), ()),
    ('/strands', 'str', ('name="answers"', 'action="/strands_admin/approve_typed_board"'), ('approve_typed_board',)),
    ('/waffle', 'waf',
     ('name="grid"', 'action="/waffle_admin/approve_typed_board"', 'id="waf-answer"', 'body.answer = typed.grid'),
     ('approve_typed_board', 'waf-answer', 'typedAnswer', 'answerBox')),
    ('/weaver', 'wv', (), ()),
]


@pytest.mark.parametrize('path, prefix, admin_also, players_never', PASTE_BOXES, ids=[row[0] for row in PASTE_BOXES])
def test_the_board_entry_page_has_the_paste_box_and_players_dont(client, monkeypatch, path, prefix, admin_also, players_never):
    html = client.get(f'{path}_admin/board', headers=_admin_headers(monkeypatch)).get_data(as_text=True)
    for hook in (f'id="{prefix}-paste-text"', f'id="{prefix}-paste-fill"', '>Fill the board</button>',
                 '.jj-paste .jj-paste-text', 'function boardFromText(', f"wirePaste('{prefix}', boardFromText",
                 'function pasteDay(', *admin_also):
        assert hook in html, f"the board entry lost {hook}"
    html = client.get(path).get_data(as_text=True)
    for hook in (f'{prefix}-paste-board', f'{prefix}-paste-text', 'jj-paste', 'wirePaste', 'pasteDay',
                 'boardFromText', *players_never):
        assert hook not in html, f"players got {hook}"
