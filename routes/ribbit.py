"""Ribbit's word list, crowd word corrections, shared boards, and
/ribbit_admin.

The solver route itself is run_ribbit in routes/wordgames.py; it hands any
JSON body carrying an `action` to handle_action here.

Shared boards: entering a Ribbit board means typing 16 letters and drawing
every link, and the links can't be worked out from the letters (tried
2026-10-17: the best guess got about 3 links in 4 right on synthetic boards,
the whole board 3% of the time). So the first few players each day do it for
everyone after them. A player's board is logged when they solve it; once
enough players agree on a board, later players are offered it ("Load today's
board"), and anyone who types a known board's letters - an archive puzzle
too - gets its links filled in. Nothing is guessed: every link served was
drawn by players. /ribbit_admin can also approve a board, which serves it at
once: one James enters on /ribbit_admin/board (the solver's own editor), or
the latest board for a set of letters (his own, entered just before on
/ribbit).

More than one Ribbit board can be real on one day: several players at a time
type boards, alike, that James's game on puzzmo.com never shows him (seen in
the logged boards, 2026-10-21). Yahoo Games runs its own Ribbit, powered by
Puzzmo, with its own daily board, and there are fan clones with boards of
their own. So a day can offer several boards, and the player picks the one
that matches their game: James's approvals, plus any board the players
settled on their own.
"""

from collections import Counter
from datetime import date, timedelta

from flask import Blueprint, jsonify, redirect, render_template, request

import crowd
from data import word_pop, words
from extensions import auth, db_cursor, pst_now_str
from functions import all_words, ribbit_frenzy
from helpers import ISO_DATE as _DATE
from helpers import ValidationError, parse_iso_day, parse_letters, parse_played_on
# _pacific_today is a name of this module's own so tests can set the day.
from helpers import pacific_today as _pacific_today
from memo import DayMemo, at_most, days_around
from monitoring import alerts

bp = Blueprint('ribbit', __name__)

# /ribbit's description, for search results and shared links.
DESCRIPTION = ("Today's Ribbit answers and hints for Puzzmo and Yahoo: tap today's board, or type yours, "
               "and see every word you can trace, longest first.")


# The board: a fixed 4x4 grid, its cells numbered row by row. A link joins two
# neighbouring cells, diagonals included.
N = 4
CELLS = N * N
# A square the game starts as a frog: no letter and no links (Puzzmo's
# 2026-12-03 board had one in a corner). It stands in the board's letters in
# its place, so it turns and flips with the board, and nothing can link to
# it: a link joins two lettered tiles. A board keeps at least MIN_LETTERS
# lettered tiles, a word's worth.
FROG = '*'
MIN_LETTERS = 4


def _adjacent(a, b):
    (ra, ca), (rb, cb) = divmod(a, N), divmod(b, N)
    return max(abs(ra - rb), abs(ca - cb)) == 1


def parse_ribbit_board(data):
    """Validate the Ribbit board (tiles + connections + cleared tiles) in the
    POST body and return (nodes, edges, disabled).

    nodes    -- {cell: letter} for every tile placed on the board
    edges    -- list of (cell, cell) connection pairs
    disabled -- set of cells the player marked cleared (frogged)
    Only a board the page can draw: cells of the grid, and links between
    neighbours. That keeps every path search small.
    """
    raw_nodes = data.get('nodes')
    if not (isinstance(raw_nodes, list) and 1 <= len(raw_nodes) <= CELLS):
        raise ValidationError(f'nodes must be a list of 1 to {CELLS} tiles')
    nodes = {}
    for n in raw_nodes:
        if not isinstance(n, dict):
            raise ValidationError('each node must be an object')
        nid, letter = n.get('id'), n.get('letter')
        if not (isinstance(nid, int) and not isinstance(nid, bool) and 0 <= nid < CELLS):
            raise ValidationError('cells must be on the 4x4 grid')
        if not (isinstance(letter, str) and len(letter) == 1 and 'a' <= letter.lower() <= 'z'):
            raise ValidationError('node letter must be a single letter a-z')
        if nid in nodes:
            raise ValidationError('node ids must be unique')
        nodes[nid] = letter.lower()

    raw_edges = data.get('edges', [])
    if not (isinstance(raw_edges, list) and len(raw_edges) <= 1024):
        raise ValidationError('edges must be a list of at most 1024 connections')
    edges = []
    for e in raw_edges:
        if not (isinstance(e, list) and len(e) == 2):
            raise ValidationError('each edge must be a pair of node ids')
        a, b = e
        if not all(isinstance(x, int) and not isinstance(x, bool) for x in (a, b)):
            raise ValidationError('edge endpoints must be integers')
        if a not in nodes or b not in nodes:
            raise ValidationError('edge endpoints must reference placed tiles')
        if not _adjacent(a, b):
            raise ValidationError('links must join neighbouring cells')
        edges.append((a, b))

    raw_disabled = data.get('disabled', [])
    if not (isinstance(raw_disabled, list) and len(raw_disabled) <= 64):
        raise ValidationError('disabled must be a list of at most 64 cells')
    disabled = set()
    for d in raw_disabled:
        if not (isinstance(d, int) and not isinstance(d, bool) and d in nodes):
            raise ValidationError('disabled entries must reference placed tiles')
        disabled.add(d)

    return nodes, edges, disabled


##### word list #####

# Memoized in the module, as routes/smush.py does (SimpleCache would pickle
# the ~17MB set on every get). Holds at most one extra copy of the word
# list per process, and none at all while Ribbit's corrections are empty.
_ribbit_words = {'value': None, 'expires': 0.0}


def _forget_ribbit_words():
    """Make the next get_ribbit_words() re-read the corrections, and the
    next hints use them."""
    _ribbit_words['expires'] = 0.0
    _hints.forget()
    _offers.forget()


def get_ribbit_words():
    """The full word list with Ribbit's own corrections applied: words
    players or /ribbit_admin removed taken out, words added put in.

    Only ribbit_* tables: Smush's and Blossom's corrections are about those
    games' lists. Refreshed every 12 hours, or straight away after a change;
    the raw list if the DB has never been reachable (see
    crowd.CrowdList.corrected).
    """
    return RIBBIT_CROWD.corrected(_ribbit_words, crowd.with_corrections(words))


##### shared boards #####

# When a board is served (James asked, 2026-10-17): once SERVE_MAJORITY
# players have entered the same 16 letters, with each link kept only if more
# than half of them drew it, or as soon as SERVE_IDENTICAL players' boards
# match exactly. Two people typing all 16 letters identically settles the
# letters; links are where the slips are (a missed line, a row drag that
# over-links), and a third board outvotes one player's slip. Assuming a 3%
# chance of missing any one link: a two-board intersection is fully right
# ~36% of the time, a three-board majority ~96%, two identical boards almost
# always. Players are never told these numbers (see crowd.py on why).
SERVE_IDENTICAL = 2
SERVE_MAJORITY = 3
# The most boards one day offers: approvals and the settled players'
# boards, approvals first, then most players. Several can be real at once
# (see the module docstring); more than this is junk getting through.
TODAYS_BOARDS_MAX = 3
# Boards one player can log on one day: an archive binge plus typo fixes,
# with room to spare. Each typo is a new board (other letters), so this also
# bounds what one person can add to a day's groups.
BOARDS_PER_PLAYER_PER_DAY = 10
# 'typed' = entered by the player; 'edited' = loaded from other players,
# then changed. A board loaded and left as it is is never logged, so the
# shared board can't confirm itself; nor is one that only lost links (see
# _links_to_log).
BOARD_SOURCES = ('typed', 'edited')
# Live on /ribbit (James's call, 2026-10-18) after a dark launch from
# 2026-10-17, when /ribbit only logged boards and /ribbit_dev (removed
# 2026-10-25) alone offered them back. False goes back to that: boards still
# logged, none offered (except on /ribbit_admin/board).
SHARED_BOARDS_LIVE = True
# An approval from /ribbit_admin (the Shared Boards tab's Add) is a row of
# its own in ribbit_boards, with this as its source and in place of a player
# hash: a real hash is 32 hex characters, and players can only send
# BOARD_SOURCES. Its links are served whatever the players' boards say, and
# it never counts as a player.
APPROVAL = 'admin'
# Which game an approval's board is from, in its `site` column
# (mysql_tables/ribbit_boards.sql): NULL when not said, and on every
# player's row. It belongs to the approval, a board on a day, not to the
# board: Yahoo has served Puzzmo's boards again (REPEAT_LAG_DAYS), so one
# board can be Puzzmo's one day and Yahoo's another. /ribbit_admin saves it
# (James asked, 2026-12-15), and players see it on the boards they pick from
# (2026-12-31).
SITE_NAMES = {'puzzmo': 'Puzzmo', 'yahoo': 'Yahoo'}
PUZZMO, YAHOO = SITE_NAMES


def _perm(move):
    """Where each cell lands under `move`, a (row, col) -> (row, col) map."""
    out = []
    for i in range(CELLS):
        r, c = move(*divmod(i, N))
        out.append(r * N + c)
    return tuple(out)


# The 8 ways to turn or flip the grid: TRANSFORMS[t][cell] is where `cell`
# lands under t. A player may enter the board turned (the page's Rotate) or
# even mirrored and still trace every word, so all 8 are the same board.
TRANSFORMS = tuple(_perm(move) for move in (
    lambda r, c: (r, c),                    # as entered
    lambda r, c: (c, N - 1 - r),            # quarter turn clockwise
    lambda r, c: (N - 1 - r, N - 1 - c),    # half turn
    lambda r, c: (N - 1 - c, r),            # quarter turn anticlockwise
    lambda r, c: (r, N - 1 - c),            # mirrored left to right
    lambda r, c: (N - 1 - r, c),            # mirrored top to bottom
    lambda r, c: (c, r),                    # flipped over the main diagonal
    lambda r, c: (N - 1 - c, N - 1 - r),    # flipped over the other diagonal
))


def _inverse(perm):
    inv = [0] * CELLS
    for i, j in enumerate(perm):
        inv[j] = i
    return tuple(inv)


INVERSES = tuple(_inverse(perm) for perm in TRANSFORMS)


def _apply(perm, letters, links):
    """The board after every cell moves as `perm` says: (letters, links)."""
    out = [''] * CELLS
    for i, ch in enumerate(letters):
        out[perm[i]] = ch
    moved = sorted(tuple(sorted((perm[a], perm[b]))) for a, b in links)
    return ''.join(out), tuple(moved)


def canonical(letters, links=()):
    """(letters, links, t): the smallest of the board's 8 turns and flips,
    and the transform t that gets there from this view. INVERSES[t] puts a
    canonical board back into this view."""
    best = None
    for t, perm in enumerate(TRANSFORMS):
        form = _apply(perm, letters, links)
        if best is None or form < best[:2]:
            best = form + (t,)
    return best


def _links_text(links):
    return ','.join(f'{a}-{b}' for a, b in links)


def _parse_links(text):
    return tuple(sorted(tuple(sorted(int(x) for x in pair.split('-')))
                        for pair in (text or '').split(',') if pair))


def _lettered(letters):
    """The cells of a board's letters that hold a letter: not a frog the
    game starts with, and not a square still to type ('.')."""
    return {i for i, ch in enumerate(letters) if ch not in (FROG, '.')}


def _every_tile_linked(links, letters):
    """What a finished Ribbit board looks like: each lettered tile is in some
    word, so each has a link (a starting frog has none). A board short of
    that is still being drawn."""
    return {cell for pair in links for cell in pair} == _lettered(letters)


# The columns every read of ribbit_boards returns, in this order. prefix_hash
# (crowd.prefix_hash) is NULL on approvals, and on boards logged before the
# column existed.
_COLUMNS = 'letters, links, orientation, source, voter_hash, played_on, updated_at, prefix_hash'
LETTERS, LINKS, ORIENTATION, SOURCE, VOTER, PLAYED_ON, UPDATED, PREFIX = range(8)
# An approval as approvals() reads it for /ribbit_admin has its site after
# those: never in _COLUMNS, so /ribbit serves its boards whether or not the
# column is there (board_sites reads the names on their own).
SITE = 8


def consensus(rows):
    """What the boards for one set of letters add up to.

    rows -- ribbit_boards rows (see _COLUMNS) sharing one canonical letters,
            from any dates. Each player's latest board is the one that
            counts, and players on one network (crowd.prefix_hash) count
            once: the latest board among them. A row logged before
            prefix_hash existed is a network of its own.

    Returns a dict: players (finished boards, one per network), half_drawn,
    agreed / tied (links more than half / exactly half of them drew), links
    (the canonical links to serve, or None), why (None when served, else what
    it's waiting for), orientation (the approval's own view, else the one
    most of its players entered it in), first_seen and last_update; approved
    / approved_at (an APPROVAL row: its links are served, whatever the
    players drew) and latest_at / latest_finished (the most recent player
    board, the one an approval copies).
    """
    approvals = [row for row in rows if row[SOURCE] == APPROVAL]
    player_rows = [row for row in rows if row[SOURCE] != APPROVAL]
    networks = crowd.one_per_network(player_rows, VOTER, PREFIX, UPDATED)
    boards = [(row, _parse_links(row[LINKS])) for row in networks.values()]
    finished = [(row, links) for row, links in boards if _every_tile_linked(links, row[LETTERS])]
    players = len(finished)

    votes = Counter(pair for _row, links in finished for pair in links)
    agreed = tuple(sorted(pair for pair, n in votes.items() if 2 * n > players))
    tied = sum(1 for n in votes.values() if 2 * n == players)

    approval = max(approvals, key=lambda row: row[UPDATED]) if approvals else None
    links, why = None, None
    if approval is not None:
        links = _parse_links(approval[LINKS])
    elif players >= SERVE_MAJORITY:
        if _every_tile_linked(agreed, rows[0][LETTERS]):
            links = agreed
        else:
            why = 'links disagree, needs another board'
    elif players == SERVE_IDENTICAL:
        if finished[0][1] == finished[1][1]:
            links = finished[0][1]
        else:
            why = 'links differ, needs a 3rd board'
    elif players == 1:
        why = 'needs 1 more matching board'
    else:
        why = 'no finished board yet'

    if approval is not None:
        # Served exactly as James entered it, however the players had it
        # turned (James asked, 2026-10-25).
        orientation = approval[ORIENTATION]
    else:
        views = Counter(row[ORIENTATION] for row, _links in (finished or boards))
        orientation = min(views, key=lambda t: (-views[t], t)) if views else 0
    newest = max(player_rows, key=lambda row: row[UPDATED]) if player_rows else None
    return {
        'players': players,
        'half_drawn': len(boards) - players,
        'agreed': len(agreed),
        'tied': tied,
        'links': links,
        'why': why,
        'orientation': orientation,
        'first_seen': min(row[PLAYED_ON] for row in rows),
        'last_update': max(row[UPDATED] for row in (player_rows or rows)),
        'approved': approval is not None,
        'approved_at': approval[UPDATED] if approval is not None else None,
        'latest_at': newest[UPDATED] if newest is not None else None,
        'latest_finished': (newest is not None
                            and _every_tile_linked(_parse_links(newest[LINKS]), newest[LETTERS])),
    }


def todays_boards(rows, day):
    """The boards to offer players whose date is `day`.

    rows -- every ribbit_boards row (any date) for each set of letters
            logged on `day`.

    Today's boards are the letters logged on `day` that are settled (see
    consensus): the approved ones first, in the order they were approved
    (James can play both Puzzmo's and Yahoo's), then the players' boards,
    most players first, at most TODAYS_BOARDS_MAX. Letters first logged on an
    earlier day count only `day`'s own entries (see below). Returns (boards,
    groups): boards is a list of {'letters', 'edges'}, each in its approval's
    view or else the one most of its players used; groups is every set of
    letters with its consensus and 'served', most players first, for the
    admin page.
    """
    by_letters = {}
    for row in rows:
        by_letters.setdefault(row[LETTERS], []).append(row)

    groups = []
    for letters, group_rows in by_letters.items():
        on_day = [row for row in group_rows if row[PLAYED_ON] == day]
        if not on_day:
            continue
        result = consensus(group_rows)
        if result['first_seen'] < day:
            # Ribbit reuses boards (James's 11-18 board was first seen
            # 10-24), so an older board can be the day's board, but only
            # that day's entries count: his approval for the day, or that
            # day's players settling it. An archive replay plus whoever
            # entered it weeks ago is not enough (James, 2026-11-18). Add
            # still copies the newest board of any day, so its fields stay.
            whole = result
            result = consensus(on_day)
            for key in ('first_seen', 'latest_at', 'latest_finished'):
                result[key] = whole[key]
            if result['why']:
                result['why'] = f"first seen {whole['first_seen']:%m-%d}; {result['why']}"
        result['letters'] = letters
        result['served'] = False
        groups.append(result)
    groups.sort(key=lambda g: (-g['players'], g['letters']))

    settled = [g for g in groups if g['links'] is not None]
    # A board partway through the game (see partway_view) is no one's
    # starting board, even if two players stopped at the same point.
    for g in settled[:]:
        if not g['approved'] and partway_match(g['letters'], rows) is not None:
            g['why'] = 'entered partway through the game'
            settled.remove(g)
    approved = sorted((g for g in settled if g['approved']), key=lambda g: g['approved_at'])
    offered = approved + [g for g in settled if not g['approved']]
    boards = crowd.serve_top(offered, TODAYS_BOARDS_MAX, lambda g: in_view(g['letters'], g['links'], g['orientation']))
    return boards, groups


def in_view(letters, links, t):
    """A canonical board as seen from view t, ready for the page."""
    view_letters, view_links = _apply(INVERSES[t], letters, links)
    return {'letters': list(view_letters), 'edges': [list(pair) for pair in view_links]}


def _fetch(sql, params):
    with db_cursor() as (conn, cursor):
        cursor.execute(sql, params)
        return cursor.fetchall()


def rows_with_letters(letters):
    """Every row for one canonical set of letters, any date."""
    return _fetch(f"SELECT {_COLUMNS} FROM ribbit_boards WHERE letters = %s", (letters,))


def rows_logged_between(first, last):
    """Every row, any date, for each set of letters logged between these days."""
    return _fetch(
        f"SELECT {_COLUMNS} FROM ribbit_boards WHERE letters IN "
        "(SELECT letters FROM ribbit_boards WHERE played_on BETWEEN %s AND %s)",
        (first, last))


def store_board(day, voter, prefix, letters, links, orientation, source):
    """Log one player's board, replacing their earlier version of it that
    day. `voter` is their crowd.player_hash, `prefix` their network's
    crowd.prefix_hash. Inline, not on the write-behind queue: a missing
    table or column there drops the rest of its batch, page visits
    included. Best-effort, like a vote."""
    now = pst_now_str()
    try:
        with db_cursor() as (conn, cursor):
            cursor.execute(
                "SELECT COUNT(*) FROM ribbit_boards "
                "WHERE voter_hash = %s AND played_on = %s AND letters <> %s",
                (voter, day, letters))
            if cursor.fetchone()[0] >= BOARDS_PER_PLAYER_PER_DAY:
                return
            cursor.execute(
                """INSERT INTO ribbit_boards (played_on, voter_hash, letters, links, orientation,
                       source, created_at, updated_at, prefix_hash)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) AS new
                   ON DUPLICATE KEY UPDATE links = new.links, orientation = new.orientation,
                       source = new.source, updated_at = new.updated_at,
                       prefix_hash = new.prefix_hash""",
                (day, voter, letters, _links_text(links), orientation, source, now, now, prefix))
            conn.commit()
    except Exception as e:
        alerts.alert_throttled('ribbit_board_log_failed', exc=type(e).__name__, msg=e)


def store_approval(day, letters, links, orientation, site=None):
    """Approve these links for these letters (see APPROVAL), replacing any
    approval of them that day. `site` (PUZZMO or YAHOO) says which game's
    board it is; None leaves the column alone, so Add never wipes a site
    James set, and never needs the column. Raises, unlike store_board: the
    admin page says whether it worked."""
    now = pst_now_str()
    column, value, update = (', site', ', %s', ', site = new.site') if site else ('', '', '')
    with db_cursor() as (conn, cursor):
        cursor.execute(
            f"""INSERT INTO ribbit_boards (played_on, voter_hash, letters, links, orientation,
                   source, created_at, updated_at{column})
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s{value}) AS new
               ON DUPLICATE KEY UPDATE links = new.links, orientation = new.orientation,
                   updated_at = new.updated_at{update}""",
            (day, APPROVAL, letters, _links_text(links), orientation, APPROVAL, now, now)
            + ((site,) if site else ()))
        conn.commit()


# MySQL's error for a column that isn't there (a ribbit_boards made before
# the site column: mysql_tables/ribbit_boards.sql has it).
_NO_SUCH_COLUMN = 1054


def _approve_with_site(day, letters, links, orientation, site):
    """store_approval, and '' or a note for the admin page's message: if the
    site column isn't there yet, the approval is still saved without it,
    since it's what players need."""
    try:
        store_approval(day, letters, links, orientation, site)
        return ''
    except Exception as e:
        if site is None or getattr(e, 'errno', None) != _NO_SUCH_COLUMN:
            raise
        print(f"Error saving a ribbit approval's site: {e}")
        store_approval(day, letters, links, orientation)
        return " (without the site: the table has no site column, see mysql_tables/ribbit_boards.sql)"


def set_site(letters, day, site):
    """Say which game one day's approval of these letters is from. Returns
    how many rows changed: 0 if there's no such approval, or it says that
    already."""
    with db_cursor() as (conn, cursor):
        cursor.execute("UPDATE ribbit_boards SET site = %s WHERE letters = %s AND source = %s AND played_on = %s",
                       (site, letters, APPROVAL, day))
        changed = cursor.rowcount
        conn.commit()
    return changed


def remove_approval(letters, day):
    """Take back the approval of these letters for one day. Players' boards
    stay, and so do the same board's approvals on other days: Ribbit serves
    old boards again (see REPEAT_LAG_DAYS), and the earlier approval is what
    the repeat card offers. Returns how many rows went."""
    with db_cursor() as (conn, cursor):
        cursor.execute("DELETE FROM ribbit_boards WHERE letters = %s AND source = %s AND played_on = %s",
                       (letters, APPROVAL, day))
        removed = cursor.rowcount
        conn.commit()
    return removed


##### the Yahoo repeat #####

# Yahoo's Ribbit serves old boards again. From 11-18 to 12-12, one of each
# day's two approved boards was exactly the one Puzzmo had 25 days before
# (25 of 25 days, checked 2026-12-15); nothing repeated before 11-18, and
# from 12-13 Yahoo's boards were new again. The Shared boards tab offers the
# earlier day's Puzzmo board, one tap, or both of that day's boards when
# their sites aren't known, and nothing is served on its own (James,
# 2026-11-26: card now, auto later).
REPEAT_LAG_DAYS = 25
# The card shows only while the pattern holds: a repeat approved on at least
# one of the last this-many days, so it goes by itself if Yahoo stops.
REPEAT_RECORD_DAYS = 7


def approvals():
    """(rows, sites_read): every approval, any day, each in _COLUMNS order
    plus its site. About two a day, so /ribbit_admin reads them all and knows
    every day a board was approved before, whatever the gap. On a table
    without the site column (mysql_tables/ribbit_boards.sql has it), every
    site is None and sites_read is False."""
    sql = "SELECT {}{} FROM ribbit_boards WHERE source = %s"
    try:
        return _fetch(sql.format(_COLUMNS, ', site'), (APPROVAL,)), True
    except Exception as e:
        if getattr(e, 'errno', None) != _NO_SUCH_COLUMN:
            raise
        return [tuple(row) + (None,) for row in _fetch(sql.format(_COLUMNS, ''), (APPROVAL,))], False


def approved_by_day(approvals):
    """{day: {letters: approval row}}."""
    by_day = {}
    for row in approvals:
        by_day.setdefault(row[PLAYED_ON], {})[row[LETTERS]] = row
    return by_day


def repeated_on(by_day, day):
    """The letters approved on `day` that were also approved
    REPEAT_LAG_DAYS before it."""
    return set(by_day.get(day, {})) & set(by_day.get(day - timedelta(days=REPEAT_LAG_DAYS), {}))


def repeat_record(by_day, today):
    """On how many of the REPEAT_RECORD_DAYS days before today a board
    approved REPEAT_LAG_DAYS earlier was approved again."""
    return sum(1 for n in range(1, REPEAT_RECORD_DAYS + 1)
               if repeated_on(by_day, today - timedelta(days=n)))


def repeat_candidates(by_day, day):
    """The boards approved REPEAT_LAG_DAYS before `day` that may come back on
    Yahoo, oldest approval first, each as {'letters' (canonical), 'grid' (in
    the view it was approved in)}. Yahoo serves Puzzmo's board again, so it's
    that day's Puzzmo board when one says so; else any not said to be Yahoo's.
    Empty once one of them is approved for `day`: only one comes back each
    day."""
    if repeated_on(by_day, day):
        return []
    earlier = by_day.get(day - timedelta(days=REPEAT_LAG_DAYS), {})
    rows = sorted(earlier.values(), key=lambda row: row[UPDATED])
    rows = ([row for row in rows if row[SITE] == PUZZMO]
            or [row for row in rows if row[SITE] != YAHOO] or rows)
    return [{'letters': row[LETTERS], 'grid': _grid_rows(row[LETTERS], row[ORIENTATION])}
            for row in rows]


def approved_before(by_letters, letters, day):
    """The earlier approvals of these letters, newest first, each {'day',
    'site' (by name, or None), 'gap' (days before `day`)}: shown on the
    Shared boards tab, so a board coming back after any gap is plain to see,
    not just the REPEAT_LAG_DAYS one."""
    earlier = sorted((row for row in by_letters.get(letters, ()) if row[PLAYED_ON] < day),
                     key=lambda row: row[PLAYED_ON], reverse=True)
    return [{'day': row[PLAYED_ON], 'site': SITE_NAMES.get(row[SITE]), 'gap': (day - row[PLAYED_ON]).days}
            for row in earlier]


def _grid_rows(letters, t):
    """A canonical board's letters as four upper-case rows, seen from view t."""
    view_letters, _links = _apply(INVERSES[t], letters, ())
    return [view_letters[r * N:(r + 1) * N].upper() for r in range(N)]


def _played_on(data):
    """The player's own date, or None if it can't be today anywhere on Earth
    (more than a day from Pacific's) - a wrong clock, not a reason to 400.
    See helpers.parse_played_on."""
    return parse_played_on(data.get('played_on'), _pacific_today())


def _parse_frogs(data, nodes):
    """The squares the game started as frogs (FROG), from the body's
    optional `frogs` list: cells of the grid that hold no letter. A page from
    before frogs never sends it."""
    raw = data.get('frogs', [])
    if not (isinstance(raw, list) and len(raw) <= CELLS - MIN_LETTERS):
        raise ValidationError(f'frogs must be a list of at most {CELLS - MIN_LETTERS} cells')
    frogs = set()
    for cell in raw:
        if not (isinstance(cell, int) and not isinstance(cell, bool) and 0 <= cell < CELLS):
            raise ValidationError('frogs must be cells of the 4x4 grid')
        if cell in nodes or cell in frogs:
            raise ValidationError('a frog square holds no letter, and is listed once')
        frogs.add(cell)
    return frogs


def _grid_board(data, whole=True):
    """(letters, links) for a board (see parse_ribbit_board), in the player's
    view: 16 characters, a letter, FROG for a square the game started as a
    frog, or '.' for an empty cell, and each link once. `whole` needs every
    cell filled, a letter or a frog."""
    nodes, edges, _disabled = parse_ribbit_board(data)
    frogs = _parse_frogs(data, nodes)
    if whole and len(nodes) + len(frogs) != CELLS:
        raise ValidationError('a shared board needs all 16 cells of the 4x4 grid')
    letters = ''.join(nodes.get(i, FROG if i in frogs else '.') for i in range(CELLS))
    links = {(a, b) if a < b else (b, a) for a, b in edges}
    return letters, tuple(sorted(links))


##### boards entered partway through the game #####

# The game turns a tile into a frog once every word through it is found, so
# a player who types their board mid-game types those tiles as frogs (the
# Frog tool or a space, since 2026-12-03). That's the day's board with some
# tiles gone, not a board of its own: on 12-04, 9 of the 10 player boards
# with frogs were the day's two real boards partway through (James asked why
# his Shared boards tab filled with them). A frog the board starts with
# (12-03's) stays a frog all game, so a partway copy has the real board's
# frogs and more. Such a board is solved as typed, gets the real board's
# links, isn't logged, and is folded away on the admin tab. One entered
# before anyone logged the whole board is still logged, and folds once the
# whole board comes in.


def partway_view(letters, whole):
    """The view t in which board `whole` (16 letters, any view), turned by
    TRANSFORMS[t], is `letters` partway through the game: every letter of
    `letters` agrees, and `letters` has `whole`'s frogs and more. None when
    no view fits. An untyped square ('.') never matches."""
    if letters.count(FROG) <= whole.count(FROG) or '.' in whole:
        return None
    for t, perm in enumerate(TRANSFORMS):
        view = _apply(perm, whole, ())[0]
        if all(a == b or a == FROG for a, b in zip(letters, view)):
            return t
    return None


def partway_match(letters, rows, need_links=False):
    """(whole, t, result) for the board among `rows` that a board with frogs
    is a partway copy of (see partway_view): `whole` its canonical letters,
    `result` its consensus. Approved boards first, then most players, then
    fewest frogs. `need_links` takes only a board whose links are settled.
    None if there's no such board."""
    if FROG not in letters:
        return None
    by_letters = {}
    for row in rows:
        by_letters.setdefault(row[LETTERS], []).append(row)
    best = None
    for whole, group in by_letters.items():
        t = partway_view(letters, whole)
        if t is None:
            continue
        result = consensus(group)
        if need_links and result['links'] is None:
            continue
        rank = (result['approved'], result['players'], -whole.count(FROG))
        if best is None or rank > best[0]:
            best = (rank, whole, t, result)
    return best[1:] if best else None


def _near(day):
    """Every row for the boards logged the day before `day` to the day after:
    a player's date can run a day either side of the board's."""
    return rows_logged_between(day - timedelta(days=1), day + timedelta(days=1))


def _links_to_log(links, rows, voter, day, source):
    """The canonical links to store for a player's board, or None to store
    nothing: a logged board only ever gains links.

    Players keep the page in step with their game as it goes, and some do
    it by erasing links (James, 2026-10-21; most loaded boards logged that
    day had only lost links). A board is logged on every Solve, and each
    player's latest board is the one that counts, so their later boards
    would outvote their first. So:
    - a player's own earlier board of these letters that day keeps every
      link it had; links they add (a missed line) still count;
    - a board loaded from other players (source 'edited') that only lost
      links is not logged at all, and one that gained some is logged as the
      links served for it plus those.
    The cost: a player who erases a link they drew wrongly, after a Solve,
    keeps it. One player's slip is what the majority rule outvotes.

    rows -- every ribbit_boards row for these canonical letters, any date.
    """
    drawn = set(links)
    mine = [row for row in rows
            if row[VOTER] == voter and row[PLAYED_ON] == day and row[SOURCE] != APPROVAL]
    if mine:
        return tuple(sorted(drawn | set(_parse_links(mine[0][LINKS]))))
    if source == 'edited' and rows:
        served = consensus(rows)['links']
        if served is not None:
            if drawn <= set(served):
                return None
            return tuple(sorted(drawn | set(served)))
    return links


def log_board(data):
    """A board a player entered, sent when they solve it. Always the same
    reply, stored or not."""
    letters, links = _grid_board(data)
    source = data.get('source')
    if source not in BOARD_SOURCES:
        raise ValidationError('source must be typed or edited')
    day = _played_on(data)
    if day is not None and links:
        canon_letters, canon_links, t = canonical(letters, links)
        voter = crowd.player_hash('ribbit')
        try:
            # A known board partway through the game adds nothing (see
            # partway_view).
            if FROG in letters and partway_match(canon_letters, _near(day)) is not None:
                return jsonify(status='success')
            rows = rows_with_letters(canon_letters)
        except Exception as e:
            alerts.alert_throttled('ribbit_board_log_failed', exc=type(e).__name__, msg=e)
            return jsonify(status='success')
        keep = _links_to_log(canon_links, rows, voter, day, source)
        if keep is not None:
            store_board(day, voter, crowd.prefix_hash('ribbit'), canon_letters, keep, t, source)
    return jsonify(status='success')


def board_sites(day):
    """{canonical letters: PUZZMO or YAHOO} for the day's approvals that say
    which game they're from."""
    return dict(_fetch("SELECT letters, site FROM ribbit_boards "
                       "WHERE source = %s AND played_on = %s AND site IS NOT NULL", (APPROVAL, day)))


def _read_hints(key):
    """The hints for one board, key (canonical letters, _links_text)."""
    letters, links = key
    nodes = {i: ch for i, ch in enumerate(letters) if ch != FROG}
    results, _total = all_words.ribbit_solver(nodes, _parse_links(links), get_ribbit_words(),
                                              popularity=word_pop)
    return all_words.ribbit_hints(results)


# A board's hints take a whole solve (about 0.1 s), so they're kept far longer
# than the boards are, until the word list changes (_forget_ribbit_words).
_hints = DayMemo(_read_hints, 'ribbit_hints_failed', fresh=12 * 3600, retry=600, prune=at_most(12))

# How long the boards offered for a day are kept in memory, and how soon a
# failed read is tried again.
BOARDS_CACHE_SECONDS = 60
BOARDS_RETRY_SECONDS = 60


def _no_offer(_day=None):
    return {'boards': [], 'hints': None}


def _read_offer(day):
    """What /ribbit offers players whose date is `day`: 'boards'
    (todays_boards, each with its 'site' when an approval says it) and
    'hints' for them, or None: a dated heading, and for each board its site,
    its name and all_words.ribbit_hints."""
    # A day either side too, as log_board and the admin tab read them, so a
    # partway copy of a board logged under a neighbouring date is never
    # offered. Only boards logged on `day` are (todays_boards).
    boards, _groups = todays_boards(_near(day), day)
    if not boards:
        return _no_offer()
    try:
        sites = board_sites(day)
    except Exception as e:
        # The boards matter more than their names: they go out without them.
        if getattr(e, 'errno', None) != _NO_SUCH_COLUMN:
            alerts.alert_throttled('ribbit_board_read_failed', exc=type(e).__name__, msg=e)
        sites = {}
    hinted = []
    for board in boards:
        letters, links, _t = canonical(''.join(board['letters']), [tuple(pair) for pair in board['edges']])
        site = sites.get(letters)
        if site in SITE_NAMES:
            board['site'] = site
        steps = _hints.get((letters, _links_text(links)))
        if steps:
            top = ' '.join('🐸' if ch == FROG else ch.upper() for ch in board['letters'][:N])
            hinted.append({'site': board.get('site'), 'steps': steps,
                           'name': SITE_NAMES.get(site) or f'The board with {top} on top'})
    heading = f"Today's Ribbit hints - {day:%A, %B} {day.day}"
    return {'boards': boards, 'hints': {'heading': heading, 'boards': hinted} if hinted else None}


# _read_offer, read at most once a minute; a failed read keeps the last
# boards, so a database blip never hides them (memo.py).
_offers = DayMemo(_read_offer, 'ribbit_board_read_failed', BOARDS_CACHE_SECONDS, BOARDS_RETRY_SECONDS,
                  empty=_no_offer, prune=days_around(2))


def page_offers():
    """(offers, today's) for a GET of the page, so its boards and hints are
    in the HTML: for search engines, and in the first paint, where a board
    drawn later would push the page down. offers is {date: _read_offer's} for
    the dates around Pacific's that have boards, for the page to pick the
    player's own; today's is the Pacific date's, or None. Only that one may
    read the database (as /smush does); the page still asks for the newest."""
    if not SHARED_BOARDS_LIVE:
        return {}, None
    today = _pacific_today()
    offers = {}
    for day in (today - timedelta(days=1), today, today + timedelta(days=1)):
        offer = _offers.get(day) if day == today else _offers.peek(day)
        if offer and offer['boards']:
            offers[day.isoformat()] = offer
    return offers, offers.get(today.isoformat())


def shared_board(data):
    """Today's boards and their hints for the player's date (_read_offer):
    no boards when none are settled."""
    day = _played_on(data)
    return jsonify(**(_no_offer() if day is None else _offers.get(day)))


def board_links(data):
    """The links other players drew for these letters, any date (so an
    archive puzzle too), in the player's own view - or null. A board typed
    partway through the game (frogs where tiles have gone) gets the links of
    the whole board around the player's date, between the tiles still left."""
    letters, _links = _grid_board(data)
    # A page from before 2026-12-04 doesn't send the date.
    day = _played_on(data) if data.get('played_on') is not None else None
    canon_letters, _none, t = canonical(letters)
    try:
        rows = rows_with_letters(canon_letters)
        result = consensus(rows) if rows else None
        if (result is None or result['links'] is None) and FROG in letters:
            return jsonify(edges=_partway_links(letters, _near(day or _pacific_today())))
    except Exception as e:
        alerts.alert_throttled('ribbit_board_read_failed', exc=type(e).__name__, msg=e)
        return jsonify(edges=None)
    if result is None or result['links'] is None:
        return jsonify(edges=None)
    return jsonify(edges=in_view(canon_letters, result['links'], t)['edges'])


def _partway_links(letters, rows):
    """The edges, in the view `letters` was typed in, of the settled board
    among `rows` that `letters` is partway through (partway_match), kept to
    the tiles still lettered; None if there's none."""
    match = partway_match(letters, rows, need_links=True)
    if match is None:
        return None
    whole, t, result = match
    _view, links = _apply(TRANSFORMS[t], whole, result['links'])
    left = _lettered(letters)
    return [list(pair) for pair in links if pair[0] in left and pair[1] in left] or None


##### crowd corrections #####

# Players fix Ribbit's word list themselves: the ✗ on a result ("Ribbit
# didn't accept this word") votes it out, and the "Ribbit accepted a word
# that isn't listed?" box under the results votes one in. Mechanics,
# thresholds and the never-tell-players rule live in crowd.py, shared with
# /blossom and /smush; only Ribbit's own tables are touched here.
#
# ✗ sits next to ✓ Found and both hide the word, so some players will ✗
# words they found. crowd.py's per-player daily limit catches the heavy
# cases. Since 2026-10-26 every ✗ first asks "Did Ribbit refuse it?", with
# ✓ I found it beside the answer.

RIBBIT_CROWD = crowd.CrowdList('ribbit', on_change=_forget_ribbit_words)

# Ribbit's word lengths: 4 letters up, and the solver stops at 15.
RIBBIT_MIN_LEN, RIBBIT_MAX_LEN = 4, 15
VOTE_ACTIONS = ('reject', 'restore', 'suggest_missing')
# The page's sort chips (sortChipsHtml in ribbit.html), kept in the vote log;
# 'frenzy' only on /ribbit_dev, whose votes log as 'dev_' + the chip.
RIBBIT_SORT_MODES = ('len', 'pop', 'frenzy')


def _parse_word(value):
    word = parse_letters(value if isinstance(value, str) else None, 'word',
                         max_len=RIBBIT_MAX_LEN).lower()
    if len(word) < RIBBIT_MIN_LEN:
        raise ValidationError(f"word must be at least {RIBBIT_MIN_LEN} letters")
    return word


def _vote_mode(data, dev=False):
    """The sort chip the player voted from, for the vote log only ("dev_"
    before it from /ribbit_dev). None when the page didn't say or said
    something else - never a reason to refuse the vote."""
    chip = data.get('mode')
    if chip not in RIBBIT_SORT_MODES:
        return None
    return 'dev_' + chip if dev else chip


def puzzle_tag(letters):
    """Which board a vote came from: its letters in the shared-board
    canonical orientation (so a turned or mirrored entry matches), as four
    rows joined by colons - the colon is what makes the admin search look
    at boards. '.' is an empty cell."""
    canon = canonical(letters)[0]
    return ':'.join(canon[r * N:(r + 1) * N] for r in range(N))


def _traceable(word, letters, links):
    """Can `word` be traced on this board as the player has it?"""
    nodes = {i: letters[i] for i in _lettered(letters)}
    found, _ = all_words.ribbit_solver(nodes, links, [word], min_len=RIBBIT_MIN_LEN)
    return bool(found)


def handle_vote(data, dev=False):
    """A crowd vote posted to /ribbit (or /ribbit_dev: `dev`). Every reply is
    the same whether or not the vote changed the list (see crowd.py)."""
    action = data.get('action')
    word = _parse_word(data.get('word'))
    letters, links = _grid_board(data, whole=False)
    tag, mode = puzzle_tag(letters), _vote_mode(data, dev)

    if action == 'reject':
        # Only a word actually on offer, on a board it can be traced on:
        # anything else is not a result this player could have been shown.
        if word in get_ribbit_words() and _traceable(word, letters, links):
            RIBBIT_CROWD.record_vote(word, 'invalid', tag, mode)
        return jsonify(status='success')

    if action == 'restore':
        # Tapping a hidden word back: takes back this player's ✗, if it
        # counted.
        RIBBIT_CROWD.retract_vote(word, 'invalid', tag, mode)
        return jsonify(status='success')

    # Only a word this board allows: blocks most typos and all junk.
    if not _traceable(word, letters, links):
        return jsonify(status='success', result='not_on_board')
    if word in get_ribbit_words():
        return jsonify(status='success', result='already_listed')
    RIBBIT_CROWD.record_vote(word, 'missing', tag, mode)
    return jsonify(status='success', result='recorded')


##### Frog Frenzy #####

def frenzy_order(data, nodes, disabled, results):
    """(results in Frenzy order, the plan for the page) for a solve with
    `frenzy` on (see functions/ribbit_frenzy.plan). The frogs so far are the
    tiles the player cleared and any square the game started as a frog;
    `frenzy_side` is the side the page was told before."""
    frogs = set(disabled) | _parse_frogs(data, nodes)
    # Anything but a known side's name (a list, say, which `in` can't hash)
    # leaves the choice to the plan.
    side = data.get('frenzy_side')
    side = side if isinstance(side, str) and side in ribbit_frenzy.SIDES else None
    plan = ribbit_frenzy.plan(results, frogs, side)
    rank = {word: i for i, word in enumerate(plan['order'])}
    ordered = sorted(results, key=lambda r: rank[r['word']])
    return ordered, {key: value for key, value in plan.items() if key != 'order'}


def frog_clear(data):
    """The order to tap the frogs in the bonus round, from the colors the
    player painted: {'clearable', 'steps'} (see
    functions/ribbit_frenzy.clear_order). Never solves, logs or votes."""
    grid = data.get('grid')
    if not (isinstance(grid, list) and len(grid) == CELLS
            and all(isinstance(c, int) and not isinstance(c, bool) and 0 <= c <= ribbit_frenzy.COLORS
                    for c in grid)):
        raise ValidationError(f'grid must be {CELLS} numbers from 0 to {ribbit_frenzy.COLORS}')
    steps = ribbit_frenzy.clear_order(grid)
    return jsonify(clearable=steps is not None, steps=steps or [])


def handle_action(data, serve_dark=False, dev=False):
    """A JSON body posted to /ribbit carrying an `action`: a shared board or
    a crowd vote, not a solve. `serve_dark` (only /ribbit_admin/board)
    serves boards even while SHARED_BOARDS_LIVE is off. `dev` (only
    /ribbit_dev) also takes the Frenzy tap order, and tags its votes dev_ in
    the vote log."""
    action = data.get('action')
    if action == 'log_board':
        return log_board(data)
    if action == 'frog_clear' and dev:
        return frog_clear(data)
    if action in ('shared_board', 'board_links'):
        if not (serve_dark or SHARED_BOARDS_LIVE):
            # The dark launch: /ribbit logs boards but serves none yet, even
            # to someone calling it directly.
            return jsonify(boards=[]) if action == 'shared_board' else jsonify(edges=None)
        return shared_board(data) if action == 'shared_board' else board_links(data)
    if action in VOTE_ACTIONS:
        return handle_vote(data, dev)
    raise ValidationError('unknown action')


##### admin #####

ADMIN = '/ribbit_admin'
ADMIN_TABS = ('boards', 'reports', 'invalid', 'added')
# The days the Shared boards tab shows: Pacific's last three, and tomorrow
# for players whose date is already ahead.
ADMIN_DAYS_BACK = 2
# How the tab's Add sends back the time of the board it showed, so the
# approval can check that board is still the latest.
_STAMP = '%Y-%m-%d %H:%M:%S'


def _back(**message):
    """Back to /ribbit_admin as the admin left it, with a message."""
    return redirect(crowd.admin_return_url(ADMIN, request.form, **message))


def _admin_days(approved):
    """(days, error): each recent day's boards for the Shared boards tab,
    each with its consensus and a 4x4 grid in the view it's served in.
    approved is every approval (approvals()): a board gets 'site', its
    approval's that day (by name, or None), and 'before', its earlier
    approvals (approved_before)."""
    today = _pacific_today()
    first, last = today - timedelta(days=ADMIN_DAYS_BACK), today + timedelta(days=1)
    try:
        rows = rows_logged_between(first, last)
    except Exception as e:
        print(f"Error loading ribbit admin boards: {e}")
        return [], f'{type(e).__name__}: {e}'
    by_day, by_letters = approved_by_day(approved), {}
    for row in approved:
        by_letters.setdefault(row[LETTERS], []).append(row)
    days = []
    day = last
    while day >= first:
        _boards, groups = todays_boards(rows, day)
        for g in groups:
            g['grid'] = _grid_rows(g['letters'], g['orientation'])
            g['latest_stamp'] = g['latest_at'].strftime(_STAMP) if g['latest_at'] else ''
            approval = by_day.get(day, {}).get(g['letters'])
            g['site'] = SITE_NAMES.get(approval[SITE]) if approval else None
            g['before'] = approved_before(by_letters, g['letters'], day)
            # A board typed partway through the game (see partway_view)
            # folds away under the table: James asked why the tab filled
            # with them. Not one he approved: that's served (todays_boards),
            # so it keeps its row, with Approved and Undo.
            g['partway'] = not g['approved'] and partway_match(g['letters'], rows) is not None
        if groups:
            days.append({'day': day, 'groups': [g for g in groups if not g['partway']],
                         'partway': [g for g in groups if g['partway']]})
        day -= timedelta(days=1)
    return days, None


def _admin_repeats():
    """(approved, record, cards, sites_read) for the Shared boards tab:
    every approval (approvals()), how many of the last REPEAT_RECORD_DAYS
    days a board came back for the Yahoo repeat card, the card for today and
    tomorrow (each {'day', 'from', 'boards'}), none while nothing came back
    lately, and whether the sites could be read. Quietly empty if the
    approvals can't be read: the boards half says why."""
    today = _pacific_today()
    try:
        approved, sites_read = approvals()
    except Exception as e:
        print(f"Error loading ribbit approvals for the repeat card: {e}")
        return [], 0, [], True
    by_day = approved_by_day(approved)
    record = repeat_record(by_day, today)
    cards = []
    if record:
        for day in (today, today + timedelta(days=1)):
            boards = repeat_candidates(by_day, day)
            if boards:
                cards.append({'day': day, 'from': day - timedelta(days=REPEAT_LAG_DAYS),
                              'boards': boards})
    return approved, record, cards, sites_read


def editor_board(letters):
    """The board /ribbit_admin/board opens with when James clicks one on the
    Shared boards tab, to check against his game, fix and approve (James
    asked, 2026-10-25): (board, note), or None if nothing has these
    canonical letters. board is {'letters', 'edges'} in the view the tab
    shows it in; note says where its links came from.

    The links served for these letters if there are any (his approval, or
    what the players settled), else the most recent player's board, the one
    Add would copy, finished or not."""
    rows = rows_with_letters(letters)
    if not rows:
        return None
    result = consensus(rows)
    if result['approved']:
        links, note = result['links'], f"your approval from {result['approved_at']:%m-%d %H:%M}"
    elif result['links'] is not None:
        links, note = result['links'], f"the links {result['players']} players agreed on"
    else:
        newest = max((row for row in rows if row[SOURCE] != APPROVAL), key=lambda row: row[UPDATED])
        links = _parse_links(newest[LINKS])
        note = f"the latest player's board, from {newest[UPDATED]:%m-%d %H:%M}"
        if not _every_tile_linked(links, letters):
            note += ', half-drawn'
        if result['players'] >= 2:
            note += "; the players' links differ"
    return in_view(letters, links, result['orientation']), note


@bp.route(ADMIN)
@auth.login_required
def ribbit_admin():
    """Ribbit's corrected word list, what players have reported, and the
    boards players have entered lately."""
    args = request.args.to_dict()
    args.setdefault('tab', 'boards')
    try:
        view, crowd_error = RIBBIT_CROWD.admin_view(args, request.path, tabs=ADMIN_TABS), None
    except Exception as e:
        print(f"Error loading ribbit admin word lists: {e}")
        view = RIBBIT_CROWD.empty_view(ADMIN, args['tab'] if args['tab'] in ADMIN_TABS else 'boards')
        crowd_error = f'{type(e).__name__}: {e}'
    approved, repeat_record_days, repeat_cards, sites_read = _admin_repeats()
    days, load_error = _admin_days(approved)
    return render_template('ribbit_admin.html', **view,
                           crowd_error=crowd_error, days=days, load_error=load_error,
                           shared_live=SHARED_BOARDS_LIVE, pacific_today=_pacific_today(),
                           serve_identical=SERVE_IDENTICAL, serve_majority=SERVE_MAJORITY,
                           todays_boards_max=TODAYS_BOARDS_MAX,
                           repeat_cards=repeat_cards, repeat_record=repeat_record_days,
                           repeat_record_window=REPEAT_RECORD_DAYS, repeat_lag=REPEAT_LAG_DAYS,
                           sites_read=sites_read, site_names=SITE_NAMES)


@bp.route(ADMIN + '/board', methods=['GET', 'POST'])
@auth.login_required
def ribbit_admin_board():
    """James's board entry: /ribbit's own board editor (Type, Link, Erase,
    drag across a row, Rotate), with an Approve bar under the board in place
    of the solving (James asked, 2026-10-24). Approve posts to
    approve_typed_board. Its JSON posts are only the editor's own: today's
    boards to load, and the links players drew for the letters typed. It
    never solves, logs a board or votes, so nothing here counts as a
    player.

    Opened from a board on the Shared boards tab, ?letters= (its canonical
    letters) starts it with that board (see editor_board), and ?day= (the
    tab's day) is the Approve date."""
    if request.method == 'POST':
        try:
            data = request.get_json(silent=True)
        except RecursionError:   # nested too deep to parse: not a dict either
            data = None
        if not isinstance(data, dict) or data.get('action') not in ('shared_board', 'board_links'):
            raise ValidationError('only shared_board and board_links here')
        return handle_action(data, serve_dark=True)
    preload, load_error = None, None
    letters = request.args.get('letters', '')
    if letters and not _is_letters(letters):
        load_error = 'Not a board: open one from the Shared boards tab'
    elif letters:
        try:
            found = editor_board(letters)
        except Exception as e:
            print(f"Error loading a ribbit board for the editor: {e}")
            found, load_error = None, "Couldn't read the boards"
        if found is not None:
            board, note = found
            preload = dict(board, note=note)
        elif load_error is None:
            load_error = 'No board has those letters'
    day = parse_iso_day(request.args.get('day', '')) or _pacific_today()
    return render_template('ribbit.html', schema_data=None, shared_boards=True,
                           post_url=ADMIN + '/board', approve=True, approve_day=day, sites=SITE_NAMES,
                           site_names=SITE_NAMES, description=DESCRIPTION, offers={}, todays=None,
                           preload=preload, load_error=load_error)


def _is_letters(value):
    """A canonical board's letters, as the Shared boards tab's forms send
    them: lower-case letters a-z, and FROG for a square the game started as
    a frog."""
    return (len(value) == CELLS and all(ch == FROG or 'a' <= ch <= 'z' for ch in value)
            and len(_lettered(value)) >= MIN_LETTERS)


@bp.route(ADMIN + '/remove_board', methods=['POST'])
@auth.login_required
def ribbit_remove_board():
    """Delete one day's entries of a board: test boards, or junk."""
    letters = request.form.get('letters', '')
    played_on = request.form.get('played_on', '')
    if not (_is_letters(letters) and _DATE.fullmatch(played_on)):
        return _back(error='Not a board')
    try:
        with db_cursor() as (conn, cursor):
            cursor.execute("DELETE FROM ribbit_boards WHERE letters = %s AND played_on = %s",
                           (letters, date.fromisoformat(played_on)))
            removed = cursor.rowcount
            conn.commit()
    except Exception as e:
        print(f"Error removing ribbit board: {e}")
        return _back(error='Database error')
    _offers.forget()
    return _back(success=f"Removed {removed} entr{'y' if removed == 1 else 'ies'} of that board on {played_on}")


@bp.route(ADMIN + '/approve_board', methods=['POST'])
@auth.login_required
def ribbit_approve_board():
    """Serve the latest board for these letters to every player straight
    away, first of the day's boards and whatever the players drew for these
    letters: for a board James entered himself and trusts (James asked,
    2026-10-18). `latest` is that board's time as
    the page showed it; if a newer board has come in since, nothing is
    approved, so a stranger's board can't be approved in its place."""
    letters = request.form.get('letters', '')
    day = parse_iso_day(request.form.get('played_on', ''))
    if not _is_letters(letters) or day is None:
        return _back(error='Not a board')
    try:
        boards = [row for row in rows_with_letters(letters) if row[SOURCE] != APPROVAL]
        newest = max(boards, key=lambda row: row[UPDATED]) if boards else None
        if newest is None:
            return _back(error='No board to approve for those letters')
        if newest[UPDATED].strftime(_STAMP) != request.form.get('latest'):
            return _back(error='A newer board came in since the page loaded. Check it, then approve again')
        links = _parse_links(newest[LINKS])
        if not _every_tile_linked(links, letters):
            return _back(error="The latest board isn't finished: every tile needs a link")
        store_approval(day, letters, links, newest[ORIENTATION])
    except Exception as e:
        print(f"Error approving ribbit board: {e}")
        return _back(error='Database error')
    _offers.forget()
    return _back(success=f"Approved the board last updated {newest[UPDATED]:%m-%d %H:%M}: its links are served now")


@bp.route(ADMIN + '/approve_typed_board', methods=['POST'])
@auth.login_required
def ribbit_approve_typed_board():
    """Serve a board James entered on /ribbit_admin/board, letters and
    links, to every player whose date is `played_on`, straight away: the
    same approval as Add, with no solving on /ribbit first (James asked,
    2026-10-24). `cells` is the 16 letters row by row (FROG for a square the
    game starts as a frog) and `links` the links as _links_text writes them,
    in the view on his screen; any turn or flip of his game's board is the
    same board. `site` is the Approve for Puzzmo / Yahoo button pressed;
    anything else saves no site."""
    cells = request.form.get('cells', '').strip().lower()
    site = _site(request.form.get('site'))
    day = parse_iso_day(request.form.get('played_on', ''))
    if not (_is_letters(cells) and day is not None):
        return _back(error='Not a board: 16 letters a-z (* for a frog square), and a date')
    try:
        letters, links = _grid_board({
            'nodes': [{'id': i, 'letter': ch} for i, ch in enumerate(cells) if ch != FROG],
            'frogs': [i for i, ch in enumerate(cells) if ch == FROG],
            'edges': [list(pair) for pair in _parse_links(request.form.get('links', ''))]})
    except (ValueError, ValidationError):
        return _back(error='Not a board: links can only join neighbouring lettered tiles')
    if not _every_tile_linked(links, letters):
        return _back(error='Every tile needs a link: draw the rest, then approve again')
    canon_letters, canon_links, t = canonical(letters, links)
    try:
        note = _approve_with_site(day, canon_letters, canon_links, t, site)
    except Exception as e:
        print(f"Error approving typed ribbit board: {e}")
        return _back(error='Database error')
    _offers.forget()
    for_site = f' {SITE_NAMES[site]}' if site else ''
    return _back(success=f"Approved your{for_site} board for {day:%m-%d}: its links are served now{note}")


@bp.route(ADMIN + '/approve_repeat', methods=['POST'])
@auth.login_required
def ribbit_approve_repeat():
    """Serve, for `played_on`, a board James approved REPEAT_LAG_DAYS
    before it: one of the Yahoo repeat card's boards, one tap (James asked,
    2026-11-26). Copies that approval's links and view, so it's served
    exactly as he approved it then, and says it's Yahoo's: the card is for
    the board Yahoo brings back."""
    letters = request.form.get('letters', '')
    day = parse_iso_day(request.form.get('played_on', ''))
    if not _is_letters(letters) or day is None:
        return _back(error='Not a board')
    earlier = day - timedelta(days=REPEAT_LAG_DAYS)
    try:
        rows = [row for row in rows_with_letters(letters)
                if row[SOURCE] == APPROVAL and row[PLAYED_ON] == earlier]
        if not rows:
            return _back(error=f'That board was not approved on {earlier:%m-%d}')
        note = _approve_with_site(day, letters, _parse_links(rows[0][LINKS]), rows[0][ORIENTATION], YAHOO)
    except Exception as e:
        print(f"Error approving a repeated ribbit board: {e}")
        return _back(error='Database error')
    _offers.forget()
    return _back(success=f"Approved the {earlier:%m-%d} board for Yahoo on {day:%m-%d}: its links are served now{note}")


def _site(value):
    """PUZZMO or YAHOO as a form sends it, else None."""
    return value if value in SITE_NAMES else None


@bp.route(ADMIN + '/board_site', methods=['POST'])
@auth.login_required
def ribbit_board_site():
    """Say which game one day's approved board is from, or change it: for a
    board approved with Add, one approved before sites were saved, or a slip
    (James asked, 2026-12-15)."""
    letters = request.form.get('letters', '')
    day = parse_iso_day(request.form.get('played_on', ''))
    site = _site(request.form.get('site'))
    if not _is_letters(letters) or day is None or site is None:
        return _back(error='Not a board and a site')
    try:
        changed = set_site(letters, day, site)
    except Exception as e:
        print(f"Error saving a ribbit approval's site: {e}")
        if getattr(e, 'errno', None) == _NO_SUCH_COLUMN:
            return _back(error='No site column yet: see mysql_tables/ribbit_boards.sql')
        return _back(error='Database error')
    _offers.forget()
    if not changed:
        return _back(error=f'That board was not approved for {day:%m-%d}, or says {SITE_NAMES[site]} already')
    return _back(success=f"That {day:%m-%d} board is {SITE_NAMES[site]}'s")


@bp.route(ADMIN + '/unapprove_board', methods=['POST'])
@auth.login_required
def ribbit_unapprove_board():
    """Undo one day's approval of these letters: the players' boards decide
    again, and none of them is touched. The board's approvals on other days
    stay (see remove_approval)."""
    letters = request.form.get('letters', '')
    day = parse_iso_day(request.form.get('played_on', ''))
    if not _is_letters(letters) or day is None:
        return _back(error='Not a board')
    try:
        removed = remove_approval(letters, day)
    except Exception as e:
        print(f"Error undoing ribbit approval: {e}")
        return _back(error='Database error')
    _offers.forget()
    if not removed:
        return _back(error=f'That board was not approved for {day:%m-%d}')
    return _back(success="Approval undone: the players' boards decide again")


@bp.route(ADMIN + '/add_word', methods=['POST'])
@auth.login_required
def ribbit_add_word():
    """Remove a word from Ribbit's list ('invalid') or add one ('missing')."""
    return crowd.admin_add_word(RIBBIT_CROWD, _back)


@bp.route(ADMIN + '/remove_word', methods=['POST'])
@auth.login_required
def ribbit_remove_word():
    """Undo an entry in either list, and reset that word's votes."""
    return crowd.admin_undo_word(RIBBIT_CROWD, _back)
