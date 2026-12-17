"""The Strands solver engine (functions/strands.py) and its page (/strands).

The engine runs on a made-up board here, never a real puzzle's: WOODLAND
down the left column as the spangram, and eight five-letter trees in rows
beside it (in an order that tiles only one way), with hand-set vectors (trees and WOODLAND on one direction, other
words elsewhere). Nothing reaches a database (conftest.py keeps /strands
off it).
"""

import json
import re
from datetime import date
from html import unescape

import numpy as np
import pytest

from functions import strands as st

ROWS = ['WMAPLE',
        'OBIRCH',
        'OCEDAR',
        'DASPEN',
        'LLARCH',
        'AALDER',
        'NROWAN',
        'DHAZEL']
LETTERS = ''.join(ROWS)
TREES = ['maple', 'birch', 'cedar', 'aspen', 'larch', 'alder', 'rowan', 'hazel']
SPANGRAM = 'woodland'
# Words that are on the board but aren't theme words.
OTHERS = ['bird', 'read', 'deal', 'lead', 'dare', 'plea']
POP = {'bird': 5.0, 'read': 5.5, 'deal': 5.2, 'lead': 5.3, 'dare': 3.5, 'plea': 4.5}


def tree_path(r):
    return tuple(r * 6 + c for c in range(1, 6))


SPANGRAM_PATH = tuple(r * 6 for r in range(8))


class FakeVectors:
    """Trees and WOODLAND share a direction; every other word gets its own."""

    def __init__(self):
        self.dims = 16
        self.table = {}
        eye = np.eye(self.dims)
        for n, w in enumerate(TREES):
            self.table[w] = eye[0] + 0.25 * eye[1 + n % 4]
        self.table[SPANGRAM] = eye[0] + 0.1 * eye[5]
        for n, w in enumerate(OTHERS):
            self.table[w] = eye[6 + n % 8]
        self.table['forest'] = eye[0]

    def unit(self, words):
        vs = [self.table[w] for w in words if w in self.table]
        if not vs:
            return None
        m = np.mean(vs, axis=0)
        return m / np.linalg.norm(m)


def lexicon(drop=()):
    return st.Lexicon.build([w for w in TREES + OTHERS + [SPANGRAM] if w not in drop])


@pytest.fixture
def lex():
    return lexicon()


def _words(result):
    return {(s['word'], tuple(s['path'])) for s in result['answer'] if s['word']}


def _truth():
    out = {(SPANGRAM.upper(), SPANGRAM_PATH)}
    for r, t in enumerate(TREES):
        out.add((t.upper(), tree_path(r)))
    return out


# --- the grid ----------------------------------------------------------------

def test_parse_grid_ignores_separators():
    assert st.parse_grid(' / '.join(ROWS).lower()) == LETTERS
    assert st.parse_grid('\n'.join(ROWS)) == LETTERS


@pytest.mark.parametrize('text', [LETTERS[:-1], LETTERS + 'A', LETTERS[:-1] + '1', None])
def test_parse_grid_refuses_bad_boards(text):
    with pytest.raises(st.BoardError):
        st.parse_grid(text)


def test_span_sides():
    assert st.span(st.mask_of(SPANGRAM_PATH)) == 'tb'
    assert st.span(st.mask_of(range(6))) == 'lr'
    assert st.span(st.mask_of(tree_path(0))) is None


@pytest.mark.parametrize('path', [(0, 2, 3, 4), (0, 1, 2), (0, 1, 2, 1), (0, 1, 2, 48)])
def test_check_path_refuses(path):
    with pytest.raises(st.BoardError):
        st.check_path(path)


def test_parse_path_round_trip():
    assert st.parse_path(st.path_key(SPANGRAM_PATH)) == SPANGRAM_PATH
    with pytest.raises(st.BoardError):
        st.parse_path('0-1-x')


def test_regions_split_on_a_wall():
    wall = st.mask_of(r * 6 + 2 for r in range(8))
    regs = st.regions(st.FULL & ~wall)
    assert sorted(r.bit_count() for r in regs) == [16, 24]


# --- tracing -----------------------------------------------------------------

def test_trace_finds_every_planted_word(lex):
    places = st.trace(LETTERS, lex)
    found = {(p.key, p.path) for p in places}
    for r, t in enumerate(TREES):
        assert (t, tree_path(r)) in found
    assert (SPANGRAM, SPANGRAM_PATH) in found
    for p in places:
        assert len(set(p.path)) == len(p.path)
        assert all(b in st.NEAR[a] for a, b in zip(p.path, p.path[1:]))


def test_trace_goes_diagonally():
    # W (0,0) to B (1,1) to E (2,2) is a diagonal; S (3,2) is straight down.
    diag = st.Lexicon.build(['wbes'])
    assert {p.path for p in st.trace(LETTERS, diag)} == {(0, 7, 14, 20)}


def test_paths_of_lists_every_route():
    assert st.paths_of(LETTERS, 'maple') == [tree_path(0)]
    assert st.paths_of(LETTERS, 'xyz') == []


def test_paths_of_gives_up_on_a_board_of_one_letter():
    # Millions of partial paths and no whole one: a limit, not "not there".
    flat = 'B' + 'A' * 46 + 'B'
    with pytest.raises(st.SearchLimit):
        st.paths_of(flat, 'A' * 20 + 'BB')
    assert st.paths_of(flat, 'A' * 20 + 'BBB') == []     # more Bs than the board has


def test_extra_keys_show_their_word_breaks():
    keys = np.array([b'woodland'], dtype='S16')
    lex = st.Lexicon((), keys, np.array([st.PHRASE], dtype=np.uint8),
                     np.array([1 << 4], dtype=np.uint16), 'test')
    (p,) = [p for p in st.trace(LETTERS, lex) if p.path == SPANGRAM_PATH]
    assert p.kind == st.PHRASE
    assert lex.display(p.key, p.kind, p.extra) == 'WOOD LAND'
    assert lex.words_of(p.key, p.kind, p.extra) == ['wood', 'land']


# --- solving -----------------------------------------------------------------

@pytest.mark.parametrize('count', [None, 9])
@pytest.mark.parametrize('theme', [None, 'In the forest'])
def test_solve_finds_the_planted_tiling(lex, count, theme):
    r = st.solve(LETTERS, lex, FakeVectors(), theme=theme, count=count)
    assert r['complete']
    assert _words(r) == _truth()
    sp = [s for s in r['answer'] if s['kind'] == 'spangram']
    assert [s['word'] for s in sp] == ['WOODLAND']
    assert r['answer'][0]['kind'] == 'spangram'


def test_count_that_cannot_fit_finds_no_cover(lex):
    r = st.solve(LETTERS, lex, FakeVectors(), count=3)
    assert not r['complete']
    assert r['count'] is None


def test_a_word_the_lists_lack_is_the_leftover():
    r = st.solve(LETTERS, lexicon(drop=('rowan',)), FakeVectors(), count=9)
    assert r['complete']
    left = [s for s in r['answer'] if s['kind'] == 'left']
    assert len(left) == 1 and left[0]['word'] is None
    assert sorted(left[0]['path']) == sorted(tree_path(6))
    assert _words(r) == _truth() - {('ROWAN', tree_path(6))}


def test_a_spangram_the_lists_lack_is_found_with_a_count():
    # WOOD and LAND lie on the spangram's squares, so the search places
    # every tree before it reserves the column: the count must not be
    # spent before the column is the unknown spangram.
    r = st.solve(LETTERS, st.Lexicon.build(TREES + ['wood', 'land']), FakeVectors(), count=9)
    assert r['complete'] and r['count'] == 9
    [sp] = [s for s in r['answer'] if s['kind'] == 'spangram']
    assert sp['word'] is None and sorted(sp['path']) == sorted(SPANGRAM_PATH)
    assert _words(r) == _truth() - {(SPANGRAM.upper(), SPANGRAM_PATH)}


def test_found_marks_pin_their_tiles(lex):
    marks = [(tree_path(2), 'f'), (SPANGRAM_PATH, 's')]
    r = st.solve(LETTERS, lex, FakeVectors(), marks=marks)
    labels = {s['word']: s['label'] for s in r['answer']}
    assert labels['CEDAR'] == 'found' and labels['WOODLAND'] == 'found'
    assert r['found_tiles'] == sorted(set(tree_path(2)) | set(SPANGRAM_PATH))
    assert _words(r) == _truth()


def test_not_a_theme_word_mark_rules_the_word_out(lex):
    # Without HAZEL the row can't be tiled by any word, so it stands as the
    # leftover instead.
    r = st.solve(LETTERS, lex, FakeVectors(), marks=[(tree_path(7), 'x')])
    assert 'HAZEL' not in {s['word'] for s in r['answer']}


def test_a_mark_that_clashes_is_dropped(lex):
    overlap = (1, 2, 3, 9)   # MAPL down into R: crosses MAPLE's tiles
    marks = [(tree_path(0), 'f'), (overlap, 'f'), (SPANGRAM_PATH, 's'), (tree_path(1), 's')]
    r = st.solve(LETTERS, lex, FakeVectors(), marks=marks)
    # The overlap, and a second spangram (BIRCH spans nothing anyway).
    assert r['dropped'] == [1, 3]


def test_a_found_word_marked_not_a_theme_word_later_is_dropped():
    found, wrong, dropped = st.apply_marks(LETTERS, [(tree_path(0), 'f'), (tree_path(0), 'x')])
    assert dropped == [1] and not wrong


def test_known_answer_fills_the_board_without_searching(lex):
    known = [(SPANGRAM_PATH, True, 'checked')] + [(tree_path(r), False, 'checked') for r in range(8)]
    r = st.solve(LETTERS, lex, FakeVectors(), known=known)
    assert r['nodes'] == 0
    assert {s['label'] for s in r['answer']} == {'checked'}
    assert _words(r) == _truth()


def test_words_players_refused_are_left_out_unless_the_player_found_them(lex):
    r = st.solve(LETTERS, lex, FakeVectors(), refused={'hazel'})
    assert 'HAZEL' not in {s['word'] for s in r['answer']}
    # The player's own find, and a known answer, beat the crowd.
    r = st.solve(LETTERS, lex, FakeVectors(), refused={'hazel'}, marks=[(tree_path(7), 'f')])
    assert {s['word']: s['label'] for s in r['answer']}['HAZEL'] == 'found'
    r = st.solve(LETTERS, lex, FakeVectors(), refused={'hazel'}, known=[(tree_path(7), False, 'players')])
    assert {s['word']: s['label'] for s in r['answer']}['HAZEL'] == 'players'


def test_a_word_found_on_a_known_words_squares_is_the_players_own(lex):
    known = [(SPANGRAM_PATH, True, 'players'), (tree_path(0), False, 'players')]
    r = st.solve(LETTERS, lex, FakeVectors(), known=known, marks=[(tree_path(0), 'f'), (SPANGRAM_PATH, 'f')])
    labels = {s['word']: (s['label'], s['kind']) for s in r['answer']}
    assert r['dropped'] == []
    assert labels['MAPLE'] == ('found', 'theme') and labels['WOODLAND'] == ('found', 'spangram')


def test_a_known_word_stays_put_whatever_else_the_player_marked_on_it(lex):
    known = [(tree_path(0), False, 'checked')]
    # MAPLE traced backwards (ELPAM) is the same squares but not the word.
    r = st.solve(LETTERS, lex, FakeVectors(), known=known, marks=[(tree_path(0)[::-1], 'f')])
    assert r['dropped'] == [0] and {s['word']: s['label'] for s in r['answer']}['MAPLE'] == 'checked'
    assert r['found_tiles'] == []
    # "Not a theme word" first, then found: the word stays, and is theirs.
    r = st.solve(LETTERS, lex, FakeVectors(), known=known, marks=[(tree_path(0), 'x'), (tree_path(0), 'f')])
    assert r['dropped'] == [0] and {s['word']: s['label'] for s in r['answer']}['MAPLE'] == 'found'
    assert r['found_tiles'] == list(tree_path(0)) and _words(r) == _truth()


def test_out_of_time_returns_what_is_certain(lex):
    r = st.solve(LETTERS, lex, FakeVectors(), marks=[(tree_path(0), 'f')], deadline_s=-1)
    assert not r['complete']
    assert [s['word'] for s in r['answer']] == ['MAPLE']


def test_public_result_drops_internal_fields(lex):
    r = st.public(st.solve(LETTERS, lex, FakeVectors()))
    assert not [k for k in r if k.startswith('_')]


# --- hint words ----------------------------------------------------------------

def test_hint_words_skip_theme_words_and_found_tiles(lex):
    r = st.solve(LETTERS, lex, FakeVectors(), marks=[(tree_path(1), 'f')])
    hints = st.hint_words(r, POP)
    words = [h['word'] for h in hints]
    assert words and set(words) <= {w.upper() for w in OTHERS}
    found = set(tree_path(1))
    assert all(not set(h['path']) & found for h in hints)
    assert 'BIRD' not in words          # uses BIRCH's found tiles
    assert 'DARE' not in words          # under the Zipf floor
    zipfs = [POP[w.lower()] for w in words]
    assert zipfs == sorted(zipfs, reverse=True)


def test_hint_words_leave_out_blocked_words(lex):
    r = st.solve(LETTERS, lex, FakeVectors())
    hints = st.hint_words(r, POP, blocked=lambda w: w == 'read')
    assert 'READ' not in [h['word'] for h in hints]


# --- James's answers -------------------------------------------------------------

def test_tiling_places_answers_and_finds_the_spangram():
    out = st.tiling(LETTERS, [t.upper() for t in TREES] + ['WOOD LAND'])
    assert {(w, tuple(p)) for w, p, _sp in out} == ({(t.upper(), tree_path(r)) for r, t in enumerate(TREES)}
                                                      | {('WOOD LAND', SPANGRAM_PATH)})
    assert [w for w, _p, sp in out if sp] == ['WOOD LAND']


def test_tiling_takes_a_starred_spangram():
    out = st.tiling(LETTERS, ['woodland*'] + TREES)
    assert [w for w, _p, sp in out if sp] == ['WOODLAND']


@pytest.mark.parametrize('answers, says', [
    (['WOODLAND'] + TREES[:-1] + ['HAZLE'], "isn't on the board"),
    (['WOODLAND'] + TREES[:-1], 'letters'),
    (['WOODLAND*', 'MAPLE*'] + TREES[1:], 'only one'),
    (['WOOD1AND'] + TREES, 'letters A to Z'),
    (['MAPLE*'] + TREES[1:] + ['WOODLAND'], 'touches no two opposite sides'),
])
def test_tiling_refusals_name_the_problem(answers, says):
    with pytest.raises(st.BoardError, match=says):
        st.tiling(LETTERS, answers)


def test_tiling_tries_every_way_the_answers_fill_the_board():
    # WOODLAND twice: up column 0 (spanning) and as a hook in the top two
    # rows (not). The hook is tried first for the starred one.
    grid = [''] * 48
    for i, t in enumerate([42, 36, 30, 24, 18, 12, 6, 0]):
        grid[t] = 'WOODLAND'[i]
    for i, t in enumerate([2, 3, 4, 5, 11, 10, 9, 8]):
        grid[t] = 'WOODLAND'[i]
    for r, t in enumerate(range(1, 48, 6)):
        grid[t] = 'TRUMPETS'[r]
    for r, w in zip(range(2, 8), ['TIFF', 'JUMP', 'PICK', 'BUSY', 'FIRE', 'QUIT']):
        for c, ch in enumerate(w):
            grid[r * 6 + 2 + c] = ch
    out = st.tiling(''.join(grid), ['WOODLAND*', 'WOODLAND', 'TRUMPETS', 'TIFF', 'JUMP', 'PICK', 'BUSY', 'FIRE',
                                    'QUIT'])
    assert [p[0] for w, p, sp in out if sp] == [42]


def test_tiling_says_when_a_word_has_too_many_paths_to_check(monkeypatch):
    def endless(*_args, **_kwargs):
        raise st.SearchLimit('too many')
    monkeypatch.setattr(st, 'paths_of', endless)
    with pytest.raises(st.BoardError, match='MAPLE: too many ways'):
        st.tiling(LETTERS, ['MAPLE'] + TREES[1:] + ['WOODLAND'])


def test_first_pass_is_compact(lex):
    fp = st.first_pass(st.solve(LETTERS, lex, FakeVectors()))
    assert fp['answer'][0][:3] == ['WOODLAND', st.path_key(SPANGRAM_PATH), 's']


# --- the puzzle number -------------------------------------------------------------

def test_puzzle_numbers():
    assert st.puzzle_number(date(2024, 3, 4)) == 1
    assert st.puzzle_number(date(2026, 12, 16)) == 1018
    assert st.puzzle_label(date(2026, 12, 16)) == 'Strands #1018, Wednesday, December 16'


# --- the page -------------------------------------------------------------------------

def _faq(html):
    blocks = [json.loads(b) for b in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]
    return next(b for b in blocks if b.get('@type') == 'FAQPage')


def _visible(html):
    text = re.sub(r'<[^>]+>', '', re.sub(r'<(script|style).*?</\1>', '', html, flags=re.S))
    return ' '.join(unescape(text).split())


def test_page_shows_the_marker_and_says_unofficial(client):
    html = client.get('/strands').get_data(as_text=True)
    # The hourly web probe expects this marker (datasets/health_web.yaml).
    assert 'id="str-data-ok"' in html
    assert 'Not affiliated with or endorsed by The New York Times' in html
    assert 'https://www.nytimes.com/games/strands' in html
    # The 48 squares are in the first paint, so nothing jumps when the script fills them.
    assert html.count('class="str-tile blank"') == 48


def test_faq_structured_data_parses_and_matches_the_visible_faq(client):
    html = client.get('/strands').get_data(as_text=True)
    faq = _faq(html)
    visible = _visible(html)
    assert len(faq['mainEntity']) >= 9
    for q in faq['mainEntity']:
        assert q['name'] in visible
        assert ' '.join(q['acceptedAnswer']['text'].split()) in visible
    answers = ' '.join(q['acceptedAnswer']['text'] for q in faq['mainEntity'])
    assert 'midnight where you are' in answers and 'spangram' in answers and 'earn a hint' in answers


def test_faq_leaves_out_shared_boards_when_they_are_off(client, monkeypatch):
    import routes.strands as rt
    on = len(_faq(client.get('/strands').get_data(as_text=True))['mainEntity'])
    monkeypatch.setattr(rt, 'STRANDS_BOARDS_LIVE', False)
    html = client.get('/strands').get_data(as_text=True)
    assert len(_faq(html)['mainEntity']) == on - 1 and 'id="str-shared"' not in html


def test_the_title_and_description_name_the_searches_and_no_date(client):
    html = client.get('/strands').get_data(as_text=True)
    title = re.search(r'<title>(.*?)</title>', html, re.S).group(1)
    assert 'Strands' in title and 'Spangram' in title and not re.search(
        r'\d|January|February|March|April|May|June|July|August|September|October|November|December', title)
    description = re.search(r'<meta name="description" content="([^"]*)"', html).group(1)
    assert 'spangram' in description and 'hints' in description
    assert html.count('og:site_name') == 1
    assert '<link rel="canonical" href="https://www.jamesapplewhite.com/strands">' in html


def test_the_page_never_tells_players_to_hurry(client):
    html = client.get('/strands').get_data(as_text=True).lower()
    for word in ('hurry', 'faster', 'quickly', 'speed', 'against the clock'):
        assert word not in html, f'the page mentions {word!r}'


def test_players_are_never_told_how_boards_or_answers_are_decided(client):
    lowered = client.get('/strands').get_data(as_text=True).lower()
    for hint in ('different players', 'another player', 'players agreed', 'for everyone',
                 'two players', '2 players', 'three players', '3 players', 'majority', 'networks'):
        assert hint not in lowered, f'page hints at a threshold: {hint!r}'


def test_the_public_page_never_names_the_admin_pages(client):
    html = client.get('/strands').get_data(as_text=True)
    assert 'strands_admin' not in html and 'ApproveState' not in html and 'ApprovePending' not in html


def test_the_page_is_tagged_beta_and_listed(client):
    html = client.get('/strands').get_data(as_text=True)
    h1 = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.S).group(1)
    assert 'Beta' in h1 and 'Strands' in h1
    assert 'href="/strands"' in client.get('/').get_data(as_text=True)
    assert '/strands</loc>' in client.get('/sitemap.xml').get_data(as_text=True)


def test_without_its_word_data_the_page_says_so(client, monkeypatch):
    import routes.strands as rt
    monkeypatch.setattr(rt, 'get_vectors', lambda: None)
    html = client.get('/strands').get_data(as_text=True)
    assert 'The solver is unavailable right now' in html and 'id="str-data-ok"' not in html
    resp = client.post('/strands', json={'letters': LETTERS})
    assert resp.status_code == 503 and 'unavailable' in resp.get_json()['error']


def test_a_solve_through_the_route(client):
    resp = client.post('/strands', json={'letters': '\n'.join(ROWS), 'theme': 'Trees', 'count': 9})
    assert resp.status_code == 200
    result = resp.get_json()
    assert result['checked'] is False and result['complete'] is True
    assert {s['word'] for s in result['answer']} == {SPANGRAM.upper()} | {t.upper() for t in TREES}
    assert result['answer'][0]['kind'] == 'spangram' and result['answer'][0]['path'] == list(SPANGRAM_PATH)
    assert isinstance(result['hint_words'], list)
    marked = client.post('/strands', json={'letters': LETTERS, 'marks': [{'p': st.path_key(tree_path(0)), 'k': 'f'}]})
    assert {s['word']: s['label'] for s in marked.get_json()['answer']}['MAPLE'] == 'found'


def test_the_pages_label_matches_the_servers(client):
    # The page script works the label out for the player's own date from
    # the same first puzzle's date (strLabel).
    html = client.get('/strands').get_data(as_text=True)
    zero = date.fromordinal(st.PUZZLE_ZERO_ORDINAL)
    assert f'const STR_PUZZLE_ZERO = "{zero.isoformat()}"' in html
    assert st.puzzle_number(zero) == 0
