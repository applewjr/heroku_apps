"""The Weaver ladder solver (functions/weaver.py) on small made-up word
lists, and the word file it reads. The boards are made up, never a real
puzzle's."""

import os
import re
from datetime import date

import pytest

from functions import weaver as wv
from support import listed_words

# cold to warm in 4 moves, three ways: through card and ward, word and ward,
# or word and worm.
LADDER_WORDS = ('cold', 'cord', 'card', 'ward', 'warm', 'word', 'worm')
# A way round cord: one move longer.
DETOUR_WORDS = ('bold', 'bald', 'bard')


def _lex(words=LADDER_WORDS, popularity=None, blocked=frozenset()):
    return wv.Lexicon.build(words, popularity or {}, blocked)


# --- boards -------------------------------------------------------------------------

def test_a_board_is_two_words_in_lower_case():
    assert wv.parse_board(' COLD ', 'Warm') == ('cold', 'warm', None)
    assert wv.parse_board('sleet', 'storm', 'STEET') == ('sleet', 'storm', 'steet')


@pytest.mark.parametrize('current', [None, '', '   ', 'cold', 'COLD'])
def test_no_word_youre_on_means_the_start(current):
    assert wv.parse_board('cold', 'warm', current)[2] is None


@pytest.mark.parametrize('start, end, current, why', [
    ('cold', 'sleet', None, 'same length'),
    ('cold', 'cold', None, 'different'),
    ('cat', 'dog', None, '4 or 5'),
    ('colder', 'warmer', None, '4 or 5'),
    ('co1d', 'warm', None, 'letters only'),
    ('café', 'warm', None, 'letters only'),
    (None, 'warm', None, 'letters only'),
    ('cold', 'warm', 'sleet', 'as long as'),
    ('cold', 'warm', 'c0rd', 'letters only'),
])
def test_bad_boards_say_why(start, end, current, why):
    with pytest.raises(wv.BoardError, match=why):
        wv.parse_board(start, end, current)


def test_a_board_key_keeps_its_colon():
    key = wv.board_key('cold', 'warm')
    assert key == 'cold:warm' and wv.split_key('COLD:WARM') == ('cold', 'warm')
    for bad in ('cold>warm', 'cold:warm:worm', 'cold:', 7):
        with pytest.raises(wv.BoardError):
            wv.split_key(bad)


def test_puzzle_numbers_count_from_the_first_puzzle():
    assert wv.puzzle_number(wv.PUZZLE_ZERO) == 1
    assert wv.puzzle_number(date(2026, 12, 23)) == 1771


# --- the word list --------------------------------------------------------------------

def test_the_list_keeps_lower_case_words_of_four_or_five_letters():
    lex = _lex(('cold', 'Cold', 'cat', 'colder', 'co1d', 'café', 'sleet', None))
    assert lex.words == {'cold', 'sleet'} and len(lex) == 2 and 'cold' in lex


def test_neighbours_are_one_letter_away():
    lex = _lex()
    assert sorted(wv._neighbours(lex, 'cord', frozenset(), frozenset())) == ['card', 'cold', 'word']
    assert sorted(wv._neighbours(lex, 'cord', {'word'}, {'core'})) == ['card', 'cold', 'core']
    assert wv.one_apart('cord', 'card') and not wv.one_apart('cord', 'ward')
    assert wv.changed_at('cord', 'card') == 1


def test_popularity_and_the_blocklist_set_the_scores():
    lex = _lex(popularity={'card': 4.5}, blocked={'worm'})
    assert lex.score['card'] == 4.5 and lex.score['cord'] == 0.0
    assert lex.score['worm'] == wv.BLOCKED_SCORE


# --- solves -----------------------------------------------------------------------------

def test_the_ladder_is_one_of_the_shortest():
    result = wv.solve(_lex(DETOUR_WORDS + LADDER_WORDS), 'cold', 'warm')
    assert result['status'] == 'ok' and result['moves'] == 4 and result['unlisted'] == []
    ladder = result['ladder']
    assert ladder[0] == 'cold' and ladder[-1] == 'warm' and len(ladder) == 5
    assert all(wv.one_apart(a, b) for a, b in zip(ladder, ladder[1:]))
    assert result['changes'] == [wv.changed_at(a, b) for a, b in zip(ladder, ladder[1:])]


def test_among_the_shortest_the_rarest_word_is_the_most_common():
    # Two 3-move ladders with no word in common: the second's total is
    # lower, but its rarest word is commoner, so it wins.
    words = ('aaaa', 'baaa', 'bbaa', 'bbba', 'aaba', 'abba')
    lex = _lex(words, popularity={'baaa': 5.0, 'bbaa': 1.0, 'aaba': 2.0, 'abba': 2.0})
    assert wv.solve(lex, 'aaaa', 'bbba')['ladder'] == ['aaaa', 'aaba', 'abba', 'bbba']


def test_with_the_rarest_tied_the_higher_total_wins():
    pop = {'cord': 3.0, 'card': 4.0, 'ward': 3.0, 'word': 5.0, 'worm': 2.0}
    assert wv.solve(_lex(popularity=pop), 'cold', 'warm')['ladder'] == ['cold', 'cord', 'word', 'ward', 'warm']


def test_a_shared_rare_first_word_leaves_the_higher_total_to_decide():
    # Every ladder goes through baaa, the rarest word on each. After it,
    # one way has the commoner rarest word (5 against 3), the other the
    # higher total (12 against 10): with the rarest tied at baaa's 1, the
    # total decides.
    words = ('aaaa', 'baaa', 'bbaa', 'bbba', 'baab', 'babb', 'bbbb')
    pop = {'baaa': 1.0, 'bbaa': 5.0, 'bbba': 5.0, 'baab': 3.0, 'babb': 9.0}
    assert wv.solve(_lex(words, pop), 'aaaa', 'bbbb')['ladder'] == ['aaaa', 'baaa', 'baab', 'babb', 'bbbb']


def test_the_ranking_matches_every_shortest_ladder_listed_out():
    # Random made-up lists: the ladder is the best of all the shortest ones,
    # ranked rarest word first, then total, then alphabetically.
    import random
    rng = random.Random(7)
    for _ in range(200):
        words = {''.join(rng.choice('abc') for _ in range(4)) for _ in range(30)} | {'aaaa', 'cccc'}
        pop = {w: float(rng.randint(0, 6)) for w in words}
        lex = _lex(words, pop)
        result = wv.solve(lex, 'aaaa', 'cccc')
        if result['status'] != 'ok':
            continue
        ladders = []

        def walk(ladder):
            if len(ladder) == result['moves'] + 1:
                if ladder[-1] == 'cccc':
                    scores = [pop[w] for w in ladder[1:-1]] or [float('inf')]
                    ladders.append((-min(scores), -sum(scores), ladder))
                return
            for w in words:
                if w not in ladder and wv.one_apart(ladder[-1], w):
                    walk(ladder + (w,))

        walk(('aaaa',))
        assert result['ladder'] == list(min(ladders)[2])


def test_with_everything_tied_the_ladder_is_the_first_alphabetically():
    for _ in range(3):
        assert wv.solve(_lex(), 'cold', 'warm')['ladder'] == ['cold', 'cord', 'card', 'ward', 'warm']


def test_an_offensive_word_is_used_only_when_every_shortest_ladder_needs_it():
    words = ('aaaa', 'baaa', 'bbaa', 'bbba', 'aaba', 'abba')
    pop = {'baaa': 1.0, 'bbaa': 1.0, 'aaba': 6.0, 'abba': 6.0}
    assert wv.solve(_lex(words, pop, blocked={'abba'}), 'aaaa', 'bbba')['ladder'][1] == 'baaa'
    both = wv.solve(_lex(words, pop, blocked={'abba', 'bbaa'}), 'aaaa', 'bbba')
    assert both['moves'] == 3


def test_the_start_end_and_word_youre_on_need_not_be_listed():
    lex = _lex(('cord', 'card', 'ward'))
    result = wv.solve(lex, 'cold', 'warm')
    assert result['ladder'] == ['cold', 'cord', 'card', 'ward', 'warm']
    assert result['unlisted'] == ['cold', 'warm']
    partway = wv.solve(lex, 'cold', 'warm', current='yard')
    assert partway['ladder'] == ['yard', 'ward', 'warm'] and partway['unlisted'] == ['cold', 'warm', 'yard']


def test_a_solve_from_the_word_youre_on():
    result = wv.solve(_lex(), 'cold', 'warm', current='card')
    assert result['ladder'] == ['card', 'ward', 'warm'] and result['moves'] == 2 and result['changes'] == [0, 3]


def test_on_the_end_word_the_board_is_done():
    result = wv.solve(_lex(), 'cold', 'warm', current='warm')
    assert result == {'unlisted': [], 'status': 'done', 'ladder': ['warm'], 'moves': 0, 'changes': []}


def test_a_hidden_word_reroutes_the_ladder():
    lex = _lex(DETOUR_WORDS + LADDER_WORDS)
    result = wv.solve(lex, 'cold', 'warm', exclude={'cord'})
    assert result['ladder'] == ['cold', 'bold', 'bald', 'bard', 'ward', 'warm'] and result['moves'] == 5
    assert 'word' not in wv.solve(lex, 'cold', 'warm', exclude={'word'})['ladder']


def test_the_boards_own_words_cannot_be_hidden():
    result = wv.solve(_lex(), 'cold', 'warm', exclude={'cold', 'warm'})
    assert result['moves'] == 4


def test_no_ladder():
    lex = _lex()
    assert wv.solve(lex, 'cold', 'warm', exclude={'cord'}) == {
        'unlisted': [], 'status': 'no_ladder', 'ladder': [], 'moves': None, 'changes': []}
    assert wv.solve(lex, 'cold', 'zzzz')['status'] == 'no_ladder'


def test_the_search_stops_at_max_moves(monkeypatch):
    monkeypatch.setattr(wv, 'MAX_MOVES', 3)
    assert wv.solve(_lex(), 'cold', 'warm')['status'] == 'no_ladder'
    monkeypatch.setattr(wv, 'MAX_MOVES', 4)
    assert wv.solve(_lex(), 'cold', 'warm')['moves'] == 4


# --- the word file ----------------------------------------------------------------------

WORDS_FILE = os.path.join(os.path.dirname(__file__), '..', 'datasets', 'weaver_words.txt')


def test_the_word_file_is_one_sorted_word_a_line():
    with open(WORDS_FILE, encoding='ascii') as fh:
        lines = fh.read().splitlines()
    assert lines[0].startswith('# scowl-')
    words = [w for w in lines if not w.startswith('#')]
    assert len(words) > 7000 and words == sorted(set(words))
    assert all(re.fullmatch(r'[a-z]{4,5}', w) for w in words)


def test_the_real_lists_offensive_words_score_lowest(weaver_lexicon):
    lowest = {w for w, score in weaver_lexicon.score.items() if score == wv.BLOCKED_SCORE}
    assert lowest == set(listed_words())


def test_the_word_file_solves_a_made_up_board(weaver_lexicon):
    result = wv.solve(weaver_lexicon, 'cold', 'warm')
    assert result['status'] == 'ok' and result['moves'] == 4 and result['unlisted'] == []
    assert all(w in weaver_lexicon for w in result['ladder'])
