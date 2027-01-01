"""The site's public pages, as the home page and the menu list them.

One list, so a new solver or game is added in one place: templates/index.html
draws a card per page under each heading of SECTIONS, and base.html's menu
lists the same pages under the same headings. The NEW and Beta tags come from
helpers.is_new and is_beta as everywhere else; `tag` is only for one that
stays for good.

Not here on purpose: the sitemap (routes/misc.py) and the solver links
under each solver (templates/_related_solvers.html), which have their own
wording and order.
"""

from typing import NamedTuple, Optional


class Page(NamedTuple):
    path: str
    title: str
    desc: str
    kind: str       # 'data', 'solver', 'game' or 'tool': its heading (SECTIONS)
    tag: Optional[str] = None


# In the order the home page and the menu show them.
PAGES = (
    Page('/mtg', 'Magic: The Gathering Prices', 'Notable recent price increases and decreases', 'data'),
    Page('/youtube_trending', 'YouTube Trending', "Explore what's trending on YouTube", 'data'),

    # Wordle, the first solver, is OLD for good (James's joke).
    Page('/wordle', 'Wordle Solver', 'Get optimal guesses based on your current clues', 'solver', 'OLD'),
    Page('/antiwordle', 'Antiwordle Solver', 'Stay alive as long as possible and avoid guessing the word', 'solver'),
    Page('/quordle', 'Quordle & Sequence Solver', 'Solve four Wordle boards simultaneously', 'solver'),
    Page('/blossom', 'Blossom Solver', 'Find the highest-scoring words for the Blossom puzzle', 'solver'),
    Page('/smush', 'Smush Solver', 'Rank every Smush word by points and track letter wear as you play', 'solver'),
    Page('/ribbit', 'Ribbit Solver', 'Recreate the Ribbit board and trace every word, longest first', 'solver'),
    Page('/guess_the_phrase', 'Guess The Phrase Solver',
         'Spoiler-free hints for the daily phrase puzzle, one letter at a time', 'solver'),
    Page('/chainle', 'Chainle Solver', 'Find the word that links your clues, with a hint before the answer', 'solver'),
    Page('/circuits', 'Circuits Solver', 'Hints or answers for each box of the compound-word puzzle', 'solver'),
    Page('/typeshift', 'Typeshift Solver',
         'A hint for each letter you have left, or the fewest words that use them all', 'solver'),
    Page('/4x3', '4x3 Solver', 'Hints or answers for the hub and the four groups, with how sure each one is',
         'solver'),
    Page('/4x6', '4x6 Solver', 'Hints, or the solution in the fewest moves for the most points', 'solver'),
    Page('/firsts', 'Firsts Solver', 'Hints clue by clue, or the answers traced on the hex board', 'solver'),
    Page('/cube_clear', 'Cube Clear Solver', 'Hints for the next word, or the fewest words that clear the grid',
         'solver'),
    Page('/spelltower', 'SpellTower Solver',
         'Hints for the next word, or a high-scoring route through the whole tower', 'solver'),
    Page('/bongo', 'Bongo Solver', 'Hints row by row, or the highest-scoring five words and bonus word', 'solver'),
    Page('/semantle', 'Semantle Solver',
         'Two of your guesses and their scores name the secret word: hints, or the word', 'solver'),
    Page('/connections', 'Connections Solver',
         'Hints or answers for the four groups, worked out again after each guess you mark', 'solver'),
    Page('/strands', 'Strands Solver',
         'Step-by-step hints to each theme word and the spangram, or the answers', 'solver'),
    Page('/waffle', 'Waffle Solver', 'Hints word by word, or the 10 swaps that solve the board', 'solver'),
    Page('/contexto', 'Contexto Solver',
         'Words to try next from your guesses and their positions, or today\'s word once players find it',
         'solver'),
    Page('/weaver', 'Weaver Solver', 'Hints rung by rung, or the word ladder in the fewest moves', 'solver'),
    Page('/wordiply', 'Wordiply Solver', 'Find the longest word containing the given starter', 'solver'),
    Page('/fixer', 'Last Letter Helper', 'Find words that contain specific letters', 'solver'),

    Page('/doghorse', 'DogHorse', 'A daily word game: drag related words close and unrelated ones apart', 'game'),
    Page('/umbra', 'Umbra', 'A hexagonal-based puzzle game', 'game'),
    Page('/kintsugi', 'Kintsugi', 'Spin hexagon tiles; mend each joined hexagon in gold', 'game'),
    Page('/tiltconnect4', 'Tilt Connect 4', 'Connect 4 with a gravity-tilting twist', 'game'),
    Page('/thread', 'Thread', 'Program a bot to find its way through a maze you cannot see', 'game'),

    Page('/any_word', 'Any Word Finder', 'Search for words matching a pattern or letter set', 'tool'),
    Page('/dogs', 'Dog Counter', 'Live fast, count dogs', 'tool'),
)

# The headings, in the home page's order (most of the site is solvers, so
# they come first), and the kind of page under each. The menu has its own
# column order (base.html).
SECTIONS = (
    ('Game Solvers', 'solver'),
    ('Games', 'game'),
    ('Data Engineering & Analytics', 'data'),
    ('Other Tools', 'tool'),
)


def all_pages():
    """Every page, in order."""
    return list(PAGES)


def chip_titles():
    """{path: short title} for the home page's row of recent or popular
    pages: Smush, not Smush Solver."""
    return {p.path: p.title.removesuffix(' Solver') for p in PAGES}


def sections():
    """[(heading, [pages])] for the home page and the menu."""
    return [(heading, [p for p in PAGES if p.kind == kind]) for heading, kind in SECTIONS]
