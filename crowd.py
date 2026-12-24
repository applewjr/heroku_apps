"""Crowd word corrections: players fix a solver's word list themselves.

Shared by /blossom (routes/blossom.py) and /smush (routes/smush.py). Each game
has its own three tables - its votes, its removed words, its added words - so
one game's corrections never touch another's list (James's call, 2026-10-04).
Only the mechanics here are shared.

A player says the game refused a word we list ('invalid') or accepted one we
don't ('missing'). A change applies once enough *different* players agree.
Nobody reviews it; the game's admin page Remove is the undo (it also resets the
word's votes).

Players are never told these numbers, or that their vote was the one that
tipped a word over: page copy only says reports are taken into account, and
the JSON replies are identical either way. Knowing the count is the first thing
anyone gaming this would want. Admin pages and the daily digest show them.
"""

import hashlib
import hmac
import re
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from urllib.parse import urlencode

from flask import current_app, request

from data import word_pop
from extensions import db_cursor, pst_now_str, transaction
from helpers import PACIFIC, hashable_ip
from monitoring import alerts
from monitoring.crowd_report import CROWD_GAMES, report_sql

# Five to remove a common word (raised from 3 on 2026-10-03, James's call). A
# tap is cheap, so some players will use it on words the game took, not ones
# it refused. Those players all tick the same popular words, so the threshold
# sets how much of that the list can absorb. CROWD_MAX_INVALID_PER_DAY below
# deals with the heavy cases outright.
# Rarer words need fewer (CROWD_REMOVE_VOTES_BY_POP, 2026-10-10, James's
# call): the games refuse obscure words far more often, so a flag on one is
# more likely right. Not below 3: replaying the first week of Smush votes, 4
# of the 6 rare words with exactly 2 flags were ones James had checked and
# added by hand, and 3 of those were flagged by the same pair within seconds.
# Three to add (raised from two on 2026-11-25, James's call). Fewer than for a
# common word's removal, because the word has to be typed and has to fit the
# puzzle letters - but long words score highest, so one player's typo
# ("unfulfiling") must never land at the top of everyone's list.
CROWD_REMOVE_VOTES = 5
# (lowest Zipf popularity, players needed to remove), most common first. The
# floors are two of the Smush solver's tier floors (functions/all_words.py
# pop_tiers), so "needs 3" lines up with its rare tag. A word below every
# floor, or missing from data.word_pop, needs CROWD_REMOVE_VOTES_RARE.
CROWD_REMOVE_VOTES_BY_POP = ((3.3, CROWD_REMOVE_VOTES), (2.0, 4))
CROWD_REMOVE_VOTES_RARE = 3
CROWD_ADD_VOTES = 3
# A player who flags more than this many words Invalid in one day (Pacific,
# midnight to midnight) is crossing words off, not reporting rejections:
# genuine Blossom ones run 1-2 per puzzle (9/29 hinnying and yatagan, 9/30
# figuline and ingulfing). None of that player's Invalid flags from that day
# count - including the ones made before they passed the limit. James's call,
# 2026-10-03; check it against real per-player counts once there are some.
CROWD_MAX_INVALID_PER_DAY = 10
# Older votes stop counting, so occasional mis-taps on a good word cannot add
# up across months of puzzles. A genuinely bad word gets its votes on its
# puzzle day anyway. The daily digest repeats this number (it can't import
# this module); a test keeps the two equal.
CROWD_WINDOW_DAYS = 7
# Per player, per rolling day. Real players flag a handful of words a puzzle;
# this bounds what anyone holding three IP addresses could do.
CROWD_MAX_VOTES_PER_DAY = 30

_CROWD_OPPOSITE = {'invalid': 'missing', 'missing': 'invalid'}

# How long a game's corrected word list is reused before it is read again
# (straight away after a change: on_change), and how soon a failed read is
# tried again while the last good list keeps serving.
CORRECTIONS_REFRESH_SECONDS = 12 * 60 * 60
CORRECTIONS_RETRY_SECONDS = 5 * 60

# Admin pages: rows per page, and the report results a change has already
# settled. Settled reports are hidden from the list unless the admin asks.
# The admin ones are here too: an admin change clears the word's votes, but a
# player whose results predate it can still vote on it afterwards.
ADMIN_PAGE_SIZE = 100
SETTLED_RESULTS = ('removed (crowd)', 'kept: you added it',
                   'kept out: you removed it', 'added (crowd)',
                   'removed (admin)', 'added (admin)')
# Query args an admin page carries from one link to the next. Not 'success' or
# 'error': those are one-off messages from a redirect. served_center and
# served_rest are the board on Blossom's and Smush's Served Words tab (see
# served_words), kept so the list shows again, corrected, after a change
# from the word form.
_ADMIN_CARRIED_ARGS = ('q', 'settled', 'tab', 'rpage', 'ipage', 'apage',
                       'served_center', 'served_rest')


def _visitor_hmac(game, kind, v6_bits):
    """An HMAC of the visitor's IP, never the IP itself: IPv6 cut to its
    first `v6_bits`, an IPv4-mapped address read as IPv4, IPv4 whole
    (helpers.hashable_ip). Salted with the game and `kind`, so keys of
    different kinds never match."""
    ip = hashable_ip(v6_bits)
    key = str(current_app.secret_key).encode()
    salt = f'{game}-{kind}|'.encode()
    return hmac.new(key, salt + ip.encode(), hashlib.sha256).hexdigest()[:32]


def player_hash(game):
    """Who is playing `game`: an HMAC of the visitor's IP, never the IP itself.

    HMAC rather than a plain hash because the IPv4 space is small enough to
    brute-force a bare SHA-256 straight back to the address. IPv6 is cut to
    its /64: privacy extensions rotate the low 64 bits, so otherwise one
    phone would count as a new player every day. Salted with the game, so the
    same visitor is a different player in each game, and the same player in
    all of one game's tables.
    """
    return _visitor_hmac(game, 'vote', 64)


def prefix_hash(game):
    """The network a `game` player is on: coarser than player_hash, with
    IPv6 cut to its /48 and IPv4 the whole address (so there it groups
    exactly as player_hash does).

    A home or a host is often handed a /56 or a /48 of IPv6, and every /64
    in it is a different player_hash, so a count of players that should not
    run up from one network counts these instead (Ribbit's shared boards,
    routes/ribbit.py consensus). An HMAC like player_hash, never the IP, and
    salted apart from it.
    """
    return _visitor_hmac(game, 'prefix', 48)


def one_per_network(rows, voter, prefix, updated):
    """The board rows that count, keyed by network: each player's latest row,
    then the latest of those on each network (prefix_hash; a row without
    one is a network of its own). Two steps, so a player who moved between
    networks, or logged before prefix_hash existed and since, still counts
    once. voter, prefix and updated are the rows' column positions."""
    latest = {}
    for row in rows:
        mine = latest.get(row[voter])
        if mine is None or row[updated] > mine[updated]:
            latest[row[voter]] = row
    networks = {}
    for row in latest.values():
        network = row[prefix] or row[voter]
        if network not in networks or row[updated] > networks[network][updated]:
            networks[network] = row
    return networks


def newest_keys(rows, day, sources, key, voter, source, played, updated):
    """The board keys that are some player's newest board on `day`: for each
    voter, the row of theirs (with a source in `sources`) updated last that
    day. An admin tab shows these and folds the rest away as the players'
    earlier tries (typo fixes and the like), so it isn't one card per
    version. key, voter, source, played and updated are the rows' column
    positions."""
    newest = {}
    for row in rows:
        if row[played] != day or row[source] not in sources:
            continue
        mine = newest.get(row[voter])
        if mine is None or row[updated] > mine[updated]:
            newest[row[voter]] = row
    return {row[key] for row in newest.values()}


def first_seen(rows, networks, least, approval, played, source):
    """The first date with enough on it to say the board was that day's: an
    approval of James's (its source is `approval`), or players on `least`
    networks (networks(day_rows) is the page's own count). None if no date
    has. `played` and `source` are the columns of a row."""
    by_day = defaultdict(list)
    for row in rows:
        by_day[row[played]].append(row)
    for day in sorted(by_day):
        day_rows = by_day[day]
        if any(row[source] == approval for row in day_rows) or len(networks(day_rows)) >= least:
            return day
    return None


def serve_top(offered, limit, entry):
    """Serve the first `limit` of the boards ready for a day. `offered` is in
    the page's own order, approved ones first (some pages also order those by
    when they were approved). Marks each served group 'served', gives the
    rest their 'why' for the admin page, and returns [entry(g)] for the
    served ones: the boards as the page gets them."""
    for g in offered[limit:]:
        g['why'] = 'past the limit of boards a day'
    for g in offered[:limit]:
        g['served'] = True
    return [entry(g) for g in offered[:limit]]


def remove_votes_needed(word):
    """Players needed to take `word` out of a game's list: fewer the rarer it is."""
    pop = word_pop.get(word)
    for floor, needed in CROWD_REMOVE_VOTES_BY_POP:
        if pop is not None and pop >= floor:
            return needed
    return CROWD_REMOVE_VOTES_RARE


def _pst_days_ago(days):
    """pst_now_str's format, `days` back - for comparing against created_at."""
    then = datetime.now(PACIFIC) - timedelta(days=days)
    return then.strftime('%Y-%m-%d %H:%M:%S')


def _pst_today_start():
    """Midnight Pacific today, in created_at's format."""
    return datetime.now(PACIFIC).strftime('%Y-%m-%d 00:00:00')


def with_corrections(base):
    """A `build` for CrowdList.corrected: `base` minus the removed words plus
    the added ones. With nothing to correct it is `base` itself, so no copy
    of the word list is held at all."""
    return lambda invalid, added: (base - invalid) | added if invalid or added else base


def served_words(fits, corrected, raw):
    """One board's words for the Served Words tab on /blossom_admin and
    /smush_admin (James asked, 2026-11-29), as text to copy.

    fits(word_list) -- the board's words in a word list, by the game's rules
    corrected       -- the list the solver serves: the game's removals out,
                       its additions in (the crowd's and the admin's)
    raw             -- the list before those corrections

    Returns {'text': 'CAT|COW|DOG' (all caps, alphabetical, pipe
    delimited), 'count', 'removed', 'added'}: removed are the board's words
    the corrections leave out, added the ones they put in, both all caps.
    """
    served = {w.upper() for w in fits(corrected)}
    base = {w.upper() for w in fits(raw)}
    return {'text': '|'.join(sorted(served)), 'count': len(served),
            'removed': sorted(base - served), 'added': sorted(served - base)}


def _admin_url(path, args, **changes):
    """The admin page's own URL with its carried args, plus `changes`.
    A change set to None drops that arg."""
    query = {k: args[k] for k in _ADMIN_CARRIED_ARGS if args.get(k)}
    query.update(changes)
    query = {k: v for k, v in query.items() if v is not None}
    return path + ('?' + urlencode(query) if query else '')


def admin_return_url(path, form, **message):
    """Where an admin action sends you back to: the page as you left it (the
    search, tab, settled toggle and pages each form carries in hidden fields,
    see admin_view's 'keep'), plus the success or error message. A search
    stays until you press Clear search."""
    return _admin_url(path, form, **message)


def _pager(path, args, tab, param, page, pages):
    """Prev / numbers / Next for one list. `param` is the query arg holding
    this list's page number, so each tab pages on its own."""
    def url(n):
        return _admin_url(path, args, tab=tab, **{param: str(n)})
    return {
        'page': page,
        'pages': pages,
        'prev': url(page - 1) if page > 1 else None,
        'next': url(page + 1) if page < pages else None,
        'numbers': [(n, url(n)) for n in range(1, pages + 1)],
    }


def _paginate(rows, page):
    """(this page's rows, page number, page count). A page outside the list
    clamps to the nearest real one, so a stale link still shows something."""
    pages = max(1, -(-len(rows) // ADMIN_PAGE_SIZE))
    try:
        page = int(page)
    except (TypeError, ValueError):
        page = 1
    page = min(max(page, 1), pages)
    start = (page - 1) * ADMIN_PAGE_SIZE
    return rows[start:start + ADMIN_PAGE_SIZE], page, pages


def _matching(rows, query, board_col=None):
    """Rows an admin search keeps, case-blind.

    A query with a colon is a board tag - a whole one, or just the center
    and colon for every board around that center - so it matches the
    `board_col` column, and a list with no board column has nothing to show.
    Anything else matches the word (first column). Words never contain a
    colon, and without the colon rule a short search like "ab" would also
    hit every board with A and B side by side in its sorted letters.
    """
    if not query:
        return rows
    if ':' in query:
        if board_col is None:
            return []
        return [row for row in rows if query in (row[board_col] or '').lower()]
    return [row for row in rows if query in row[0].lower()]


NO_CHOICE = 'Choose Remove invalid word or Add missing word first'


def admin_form(normalize=lambda word: word.strip().lower()):
    """(word, kind) from an admin page's word form, the word through
    `normalize`; kind is None if no list was chosen. Nothing is assumed: a
    missing choice must not count as a removal."""
    word = normalize(request.form.get('word', ''))
    kind = request.form.get('word_type')
    return word, kind if kind in ('invalid', 'missing') else None


def admin_add_word(crowd_list, back):
    """An admin page's Submit: remove a word from the game's list
    ('invalid') or add one ('missing'). `back` redirects with a message."""
    word, kind = admin_form()
    if kind is None:
        return back(error=NO_CHOICE)
    if not word.isalpha():
        return back(error='Word must be letters only')
    try:
        crowd_list.admin_set(word, kind)
    except Exception as e:
        print(f"Error adding {crowd_list.game} word: {e}")
        return back(error='Database error')
    done = 'added to the word list' if kind == 'missing' else 'removed from the word list'
    return back(success=f'{word} {done}')


def admin_undo_word(crowd_list, back):
    """An admin page's Undo: take a word out of either list, and reset its
    votes."""
    word, kind = admin_form()
    if kind is None:
        return back(error=NO_CHOICE)
    if not word.isalpha():
        return back(error='Word must be letters only')
    try:
        crowd_list.admin_remove(word, kind)
    except Exception as e:
        print(f"Error removing {crowd_list.game} word: {e}")
        return back(error='Database error')
    return back(success=f'{word} undone')


# The Bulk Words tab on /blossom_admin and /smush_admin (James asked,
# 2026-11-29): the word form's Remove / Add for a whole list at once. Words
# come separated by pipes (his lists come as CAT|COW|DOG), commas or
# whitespace, in any case. At most BULK_MAX_WORDS a submit, each letters a-z
# only and at most BULK_WORD_MAX_LEN long (the tables hold 50).
BULK_MAX_WORDS = 200
BULK_WORD_MAX_LEN = 30
_BULK_SPLIT = re.compile(r'[|,\s]+')
# A refused list goes back in the URL so the box keeps it; one longer than
# this doesn't (200 long words), and is still in wherever it was copied from.
_BULK_ECHO_MAX = 4000
# MySQL's deadlock error: InnoDB rolls the whole transaction back (see
# CrowdList._log_many).
ER_LOCK_DEADLOCK = 1213


def parse_bulk_words(text):
    """(words, bad) from the Bulk Words box: words lowercase, in the order
    given, each once; bad the pieces that aren't words, as typed."""
    words, bad, seen = [], [], set()
    for piece in _BULK_SPLIT.split(text or ''):
        if not piece:
            continue
        word = piece.lower()
        if not (word.isascii() and word.isalpha() and len(word) <= BULK_WORD_MAX_LEN):
            bad.append(piece)
        elif word not in seen:
            seen.add(word)
            words.append(word)
    return words, bad


def admin_bulk_words(crowd_list, back):
    """The Bulk Words tab's Submit: admin_add_word for a whole list, all of
    it or none of it (CrowdList.admin_set_many). Anything wrong with the
    list refuses it whole, saving nothing, and the box keeps the text."""
    text = request.form.get('words', '')
    kind = request.form.get('word_type')
    kind = kind if kind in ('invalid', 'missing') else None

    def refuse(message):
        kept = ({'bulk_words': text, 'bulk_type': kind or ''}
                if len(text) <= _BULK_ECHO_MAX else {})
        return back(error=f'{message} Nothing was saved.', **kept)

    if kind is None:
        return refuse('Choose Remove invalid words or Add missing words first.')
    words, bad = parse_bulk_words(text)
    if bad:
        shown = ', '.join(piece[:40] for piece in bad[:10])
        if len(bad) > 10:
            shown += f' and {len(bad) - 10} more'
        return refuse(f'Letters only, up to {BULK_WORD_MAX_LEN} each: {shown}.')
    if not words:
        return refuse('No words in the box.')
    if len(words) > BULK_MAX_WORDS:
        return refuse(f'{len(words)} words: {BULK_MAX_WORDS} at most at a time.')
    try:
        crowd_list.admin_set_many(words, kind)
    except Exception as e:
        print(f"Error saving {crowd_list.game} bulk words: {e}")
        return refuse('Database error.')
    done = 'added to the word list' if kind == 'missing' else 'removed from the word list'
    return back(success=f"{len(words)} word{'' if len(words) == 1 else 's'} {done}")


class CrowdList:
    """One game's crowd-corrected word list, kept in <game>_word_votes (one
    row per word, kind of vote and player), <game>_invalid_words (removed
    from the game's list) and <game>_added_words (added to it).

    Every vote and every change is also appended to <game>_vote_log. Nothing
    here reads it: the live tables delete and overwrite votes as they go, and
    the log keeps the history the thresholds are calibrated from.

    game      -- also names the failure alerts ('<game>_vote_failed',
                 '<game>_vote_log_failed') and salts the voter hash, so the
                 same visitor is a different player in each game
    on_change -- called after any change to the two word tables, to drop
                 that game's cached word list
    window_days -- how long a vote keeps counting. Guess The Phrase uses
                 30, not 7: its players work through old puzzles, so two
                 who solve the same one can be weeks apart.
    pangram_letters -- how many distinct letters a board of this game has,
                 for a game with pangrams (Smush 9, Blossom 7). A word with
                 that many distinct letters is the pangram of every board
                 it fits, and needs CROWD_REMOVE_VOTES to remove however
                 rare it is (James's call: Smush 2026-10-26, Blossom
                 2026-10-28). Pangrams sit at the top of the results, so
                 they draw the most stray flags: 8 of the 9 ✗'d Smush
                 pangrams James had ruled on were real words (committable,
                 a pangram missing from word_pop, went twice in one day at
                 3 players), and 19% of pangram ✗s were taken back against
                 5% for other words.
    board_dates -- for a game that logs its boards (Smush): a function from
                 the report rows' board tags to {tag: (day, basis)}, the day
                 each board was really played, from the game's own board
                 table, and why ('approved', 'players'). Admin reports are
                 then dated and sorted by it (see _redate). Without it, or
                 for a board it doesn't know, the vote date stands (basis
                 'votes').
    """

    def __init__(self, game, on_change, window_days=CROWD_WINDOW_DAYS,
                 pangram_letters=None, board_dates=None):
        if game not in CROWD_GAMES:
            raise ValueError(f'not a crowd game: {game!r}')
        self.game = game
        self.window_days = window_days
        self.pangram_letters = pangram_letters
        self.board_dates = board_dates
        self.votes_table = f'{game}_word_votes'
        self.invalid_table = f'{game}_invalid_words'
        self.added_table = f'{game}_added_words'
        self.log_table = f'{game}_vote_log'
        self.on_change = on_change
        # Bumped by every change (_changed), so a read of the lists that was
        # under way is used once and not kept (see corrected).
        self._changes = 0
        self._changes_lock = threading.Lock()
        # The list a crowd decision lands in, and the list it takes the word out of.
        self.tables = {
            'invalid': (self.invalid_table, self.added_table),
            'missing': (self.added_table, self.invalid_table),
        }

    def threshold(self, word, kind):
        """Players needed before the crowd's `kind` of change to `word` applies."""
        if kind != 'invalid':
            return CROWD_ADD_VOTES
        if len(set(word)) == self.pangram_letters:
            return CROWD_REMOVE_VOTES
        return remove_votes_needed(word)

    def voter_hash(self):
        """Who is voting (see player_hash)."""
        return player_hash(self.game)

    def _changed(self):
        """After any change to the two word tables is committed."""
        with self._changes_lock:
            self._changes += 1
        self.on_change()

    def corrected(self, memo, build, case=str.lower):
        """build(invalid, added) over this game's two word tables, memoized
        in `memo` ({'value', 'expires'}: a module attribute of the game's,
        so tests can reset it, and on_change zeroes 'expires').

        Read again after CORRECTIONS_REFRESH_SECONDS. A failed read keeps
        the last good value (build(set(), set()) if there has never been
        one) and retries after CORRECTIONS_RETRY_SECONDS, so a database blip
        at refresh time can't evict the corrections for hours. Callers share
        the value, so they must only read it.

        A read that a change overtook may predate it, so its own caller gets
        it and the memo doesn't: kept, it would hide the change until the
        next refresh.
        """
        if memo['value'] is not None and time.time() < memo['expires']:
            return memo['value']
        with self._changes_lock:
            changes = self._changes
        try:
            with db_cursor() as (conn, cursor):
                cursor.execute(f"SELECT word FROM {self.invalid_table}")
                invalid = {case(row[0]) for row in cursor.fetchall()}
                cursor.execute(f"SELECT word FROM {self.added_table}")
                added = {case(row[0]) for row in cursor.fetchall()}
        except Exception as e:
            print(f"Error fetching {self.game} word corrections: {e}")
            if memo['value'] is None:
                memo['value'] = build(set(), set())
            with self._changes_lock:
                if self._changes == changes:
                    memo['expires'] = time.time() + CORRECTIONS_RETRY_SECONDS
                return memo['value']
        value = build(invalid, added)
        with self._changes_lock:
            if self._changes == changes:
                memo['value'] = value
                memo['expires'] = time.time() + CORRECTIONS_REFRESH_SECONDS
            elif memo['value'] is None:
                # Something to fall back on if the next read fails.
                memo['value'] = value
        return value

    def _count_players(self, cursor, word, kind):
        """Distinct players behind a change to this word, inside the vote window.

        For Invalid, a vote only counts if its player flagged no more than
        CROWD_MAX_INVALID_PER_DAY words on the Pacific day they cast it.
        """
        sql = (f"SELECT COUNT(*) FROM {self.votes_table} v "
               "WHERE v.word = %s AND v.vote = %s AND v.created_at >= %s")
        params = [word, kind, _pst_days_ago(self.window_days)]
        if kind == 'invalid':
            sql += (f" AND (SELECT COUNT(*) FROM {self.votes_table} d"
                    " WHERE d.voter_hash = v.voter_hash AND d.vote = 'invalid'"
                    " AND d.created_at >= DATE(v.created_at)"
                    " AND d.created_at < DATE(v.created_at) + INTERVAL 1 DAY) <= %s")
            params.append(CROWD_MAX_INVALID_PER_DAY)
        cursor.execute(sql, tuple(params))
        return cursor.fetchone()[0]

    def _log(self, cursor, event, word, vote=None, voter=None, puzzle=None,
             players=None, needed=None, mode=None, detail=None):
        """Append one row to the vote log, in the caller's transaction, so the
        log and the live tables can't disagree.

        Never raises: a lost log row must not cost the vote or the admin
        action. In MySQL a failed statement leaves the transaction open, so
        the change it records still commits. It also overwrites
        cursor.rowcount, so read that before logging.
        """
        pop = word_pop.get(word)
        try:
            cursor.execute(
                f"""INSERT INTO {self.log_table} (event, word, vote, voter_hash, puzzle, players,
                       needed, popularity, mode, detail, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (event, word, vote, voter, puzzle, players, needed,
                 None if pop is None else round(pop, 2), mode, detail, pst_now_str()))
        except Exception as e:
            alerts.alert_throttled(f'{self.game}_vote_log_failed', exc=type(e).__name__, msg=e)

    def _put_back_unsupported(self, cursor, words):
        """Undo crowd removals among `words` that no longer have enough players.

        Called when a player passes CROWD_MAX_INVALID_PER_DAY: their earlier
        flags that day may have helped remove a word before they were known to
        be crossing words off. True if anything was put back.
        """
        put_back = False
        for word in set(words):
            players, needed = self._count_players(cursor, word, 'invalid'), self.threshold(word, 'invalid')
            if players < needed:
                cursor.execute(
                    f"DELETE FROM {self.invalid_table} WHERE word = %s AND source = 'crowd'", (word,))
                if cursor.rowcount > 0:
                    put_back = True
                    self._log(cursor, 'crowd_reverted', word, 'invalid', players=players,
                              needed=needed, detail='crossing_off')
        return put_back

    def _apply_crowd_change(self, cursor, word, kind, players):
        """Move the word into the list the crowd voted for. True if anything changed.

        James's own entry in the other list wins: the crowd never reverses it.
        `players` is the count that carried it, for the log.
        """
        target, other = self.tables[kind]
        cursor.execute(f"SELECT source FROM {other} WHERE word = %s", (word,))
        row = cursor.fetchone()
        if row is not None and row[0] != 'crowd':
            return False
        cursor.execute(f"SELECT 1 FROM {target} WHERE word = %s", (word,))
        if cursor.fetchone() is not None:
            return False
        cursor.execute(f"DELETE FROM {other} WHERE word = %s AND source = 'crowd'", (word,))
        cursor.execute(f"INSERT INTO {target} (word, added_date, source) VALUES (%s, %s, 'crowd')",
                       (word, pst_now_str()))
        # Votes the other way were about the word before this change. Left in
        # place, one more of them would flip it straight back.
        cursor.execute(f"DELETE FROM {self.votes_table} WHERE word = %s AND vote = %s",
                       (word, _CROWD_OPPOSITE[kind]))
        self._log(cursor, 'crowd_applied', word, kind, players=players,
                  needed=self.threshold(word, kind), detail=str(cursor.rowcount))
        return True

    def record_vote(self, word, kind, puzzle, mode=None):
        """Count one player's vote, and apply the change once enough agree.

        Returns True if this vote is the one that applied it. Written inline
        rather than through the write-behind queue because the vote, the count
        and the change must happen together, and the change has to clear this
        process's word-list cache. Best-effort: a database problem costs the
        vote, never the request. `mode` is where on the page the player voted
        from, for the log only.
        """
        voter = self.voter_hash()
        applied = put_back = False
        try:
            with db_cursor() as (conn, cursor):
                cursor.execute(
                    f"SELECT COUNT(*) FROM {self.votes_table} WHERE voter_hash = %s AND created_at >= %s",
                    (voter, _pst_days_ago(1)))
                if cursor.fetchone()[0] >= CROWD_MAX_VOTES_PER_DAY:
                    # Not stored in the votes table, so the log is its only record.
                    self._log(cursor, 'capped', word, kind, voter, puzzle, mode=mode)
                    conn.commit()
                    return False
                # A repeat vote refreshes the old one rather than adding a second.
                # Recorded even when it won't count, so real per-player numbers
                # are there to check CROWD_MAX_INVALID_PER_DAY against later.
                cursor.execute(
                    f"""INSERT INTO {self.votes_table} (word, vote, voter_hash, puzzle, created_at)
                       VALUES (%s, %s, %s, %s, %s) AS new
                       ON DUPLICATE KEY UPDATE created_at = new.created_at, puzzle = new.puzzle""",
                    (word, kind, voter, puzzle, pst_now_str()))
                # 1 for a new row. A repeat is 2, or 0 when it changed nothing
                # (a double tap inside the same second).
                event = 'vote' if cursor.rowcount == 1 else 'repeat_vote'
                needed = self.threshold(word, kind)
                crossing_off = False
                if kind == 'invalid':
                    cursor.execute(
                        f"SELECT COUNT(*) FROM {self.votes_table} "
                        "WHERE voter_hash = %s AND vote = 'invalid' AND created_at >= %s",
                        (voter, _pst_today_start()))
                    crossing_off = cursor.fetchone()[0] > CROWD_MAX_INVALID_PER_DAY
                if crossing_off:
                    self._log(cursor, event, word, kind, voter, puzzle, needed=needed,
                              mode=mode, detail='crossing_off')
                    # None of this player's flags today count, so anything their
                    # earlier ones helped remove goes back if it no longer has
                    # enough players without them.
                    cursor.execute(
                        f"SELECT word FROM {self.votes_table} "
                        "WHERE voter_hash = %s AND vote = 'invalid' AND created_at >= %s",
                        (voter, _pst_today_start()))
                    put_back = self._put_back_unsupported(cursor, [w for (w,) in cursor.fetchall()])
                else:
                    players = self._count_players(cursor, word, kind)
                    self._log(cursor, event, word, kind, voter, puzzle, players, needed, mode)
                    if players >= needed:
                        applied = self._apply_crowd_change(cursor, word, kind, players)
                conn.commit()
        except Exception as e:
            alerts.alert_throttled(f'{self.game}_vote_failed', exc=type(e).__name__, msg=e)
            return False
        if applied or put_back:
            self._changed()
        return applied

    def retract_vote(self, word, kind, puzzle=None, mode=None):
        """Take back this player's vote.

        If that leaves too few players behind a change the crowd made, the
        change is undone too: taking back a mis-tap that tipped a word over
        should put the word back. (Votes only age out of the count; that never
        reverts anything.) `puzzle` and `mode` are for the log only.
        """
        reverted = False
        try:
            with db_cursor() as (conn, cursor):
                voter = self.voter_hash()
                cursor.execute(
                    f"DELETE FROM {self.votes_table} WHERE word = %s AND vote = %s AND voter_hash = %s",
                    (word, kind, voter))
                # Only a vote that was actually counted can undo anything: a
                # flag that never recorded one (the word was already gone, say)
                # can't.
                if cursor.rowcount > 0:
                    players, needed = self._count_players(cursor, word, kind), self.threshold(word, kind)
                    self._log(cursor, 'retract', word, kind, voter, puzzle, players, needed, mode)
                    if players < needed:
                        target = self.tables[kind][0]
                        cursor.execute(f"DELETE FROM {target} WHERE word = %s AND source = 'crowd'", (word,))
                        reverted = cursor.rowcount > 0
                        if reverted:
                            self._log(cursor, 'crowd_reverted', word, kind, players=players, needed=needed)
                conn.commit()
        except Exception as e:
            alerts.alert_throttled(f'{self.game}_vote_failed', exc=type(e).__name__, msg=e)
            return
        if reverted:
            self._changed()

    ##### admin #####

    def admin_set(self, word, kind):
        """Put the word in the list for `kind` ('invalid' = remove it from the
        game's list, 'missing' = add it), as James's own call.

        Your call is the final one: marked 'admin' (upgrading any crowd row)
        so the crowd never reverses it, taken out of the other list so the two
        can't disagree, and the crowd's votes on it start over.
        """
        table, other = self.tables[kind]
        with db_cursor() as (conn, cursor):
            cursor.execute(f"""
                INSERT INTO {table} (word, added_date, source)
                VALUES (%s, CONVERT_TZ(NOW(), 'UTC', 'America/Los_Angeles'), 'admin')
                ON DUPLICATE KEY UPDATE source = 'admin'
            """, (word,))
            cursor.execute(f"DELETE FROM {other} WHERE word = %s", (word,))
            cursor.execute(f"DELETE FROM {self.votes_table} WHERE word = %s", (word,))
            # These are the crowd's labels checked by hand, and the votes
            # just deleted were the only other record of them.
            self._log(cursor, 'admin_set', word, kind, detail=str(cursor.rowcount))
            conn.commit()
        self._changed()

    def admin_set_many(self, words, kind):
        """admin_set for each of `words` (lowercase, each once), as one
        change: all of them, or none if any statement fails. The Bulk Words
        tab's Submit (admin_bulk_words).

        Six statements whatever the count, not four a word: 200 words one
        at a time would be 800 round trips to JawsDB inside one request
        (and one transaction, holding those words' rows the while).
        """
        if not words:
            return
        table, other = self.tables[kind]
        marks = ', '.join(['%s'] * len(words))
        with db_cursor() as (conn, cursor), transaction(conn, cursor):
            cursor.execute(
                f"INSERT INTO {table} (word, added_date, source) VALUES "
                + ', '.join(["(%s, CONVERT_TZ(NOW(), 'UTC', 'America/Los_Angeles'), 'admin')"]
                            * len(words))
                + " ON DUPLICATE KEY UPDATE source = 'admin'", words)
            cursor.execute(f"DELETE FROM {other} WHERE word IN ({marks})", words)
            # Each word's votes, for its log row's detail, as admin_set
            # logs the rows its DELETE took.
            cursor.execute(f"SELECT word, COUNT(*) FROM {self.votes_table} "
                           f"WHERE word IN ({marks}) GROUP BY word", words)
            votes = {str(word).lower(): n for word, n in cursor.fetchall()}
            cursor.execute(f"DELETE FROM {self.votes_table} WHERE word IN ({marks})", words)
            self._log_many(cursor, [('admin_set', word, kind, str(votes.get(word, 0)))
                                    for word in words])
        self._changed()

    def _log_many(self, cursor, rows):
        """_log for several admin rows in one statement: rows are (event,
        word, vote, detail). Like _log, a lost log row can't cost the
        change, with one exception: a deadlock (MySQL error 1213) raises.
        InnoDB ends the whole transaction on one, so admin_set_many's
        commit would save nothing and the page would still say the words
        were saved. A lock wait timeout undoes only the log row on JawsDB
        (innodb_rollback_on_timeout is off), so it stays swallowed."""
        now = pst_now_str()
        values = []
        for event, word, vote, detail in rows:
            pop = word_pop.get(word)
            values += [event, word, vote, None, None, None, None,
                       None if pop is None else round(pop, 2), None, detail, now]
        try:
            # _log's columns, in its order.
            cursor.execute(
                f"INSERT INTO {self.log_table} (event, word, vote, voter_hash, puzzle, players, "
                "needed, popularity, mode, detail, created_at) VALUES "
                + ', '.join(['(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)'] * len(rows)),
                values)
        except Exception as e:
            if getattr(e, 'errno', None) == ER_LOCK_DEADLOCK:
                raise
            alerts.alert_throttled(f'{self.game}_vote_log_failed', exc=type(e).__name__, msg=e)

    def admin_remove(self, word, kind):
        """Take the word out of the list for `kind`.

        Clearing its votes makes this a clean undo of a crowd change too: the
        crowd starts again from zero rather than re-applying it on the next
        vote.
        """
        table = self.tables[kind][0]
        with db_cursor() as (conn, cursor):
            cursor.execute(f"DELETE FROM {table} WHERE word = %s", (word,))
            cursor.execute(f"DELETE FROM {self.votes_table} WHERE word = %s", (word,))
            self._log(cursor, 'admin_remove', word, kind, detail=str(cursor.rowcount))
            conn.commit()
        self._changed()

    def list_rows(self):
        """(invalid rows, added rows), each (word, added_date, source), newest first."""
        with db_cursor() as (conn, cursor):
            cursor.execute(f"""
                SELECT word, added_date, source
                FROM {self.invalid_table}
                ORDER BY added_date DESC
            """)
            invalid_words = cursor.fetchall()
            cursor.execute(f"""
                SELECT word, added_date, source
                FROM {self.added_table}
                ORDER BY added_date DESC
            """)
            added_words = cursor.fetchall()
        return invalid_words, added_words

    def recent_reports(self):
        """Every word players reported in the vote window, for the admin page:
        (word, report, players_7d, last_report, result, first_report, board,
        board_date), one row per board rather than merged across boards,
        newest board first. board_date is the estimated day that board was
        presented, not just the last vote's date."""
        with db_cursor() as (conn, cursor):
            cursor.execute(report_sql(self.game, self.window_days))
            return cursor.fetchall()

    def _redate(self, reports):
        """The report rows dated by board_dates: index 7 becomes the day the
        board was played, and its basis is added as index 8 ('approved',
        'players' or 'votes'). Sorted as report_sql sorts: newest board
        first, each board's rows together, most players, latest report.
        Rows as they came if board_dates fails, so the tab always shows."""
        try:
            dates = self.board_dates(sorted({r[6] for r in reports if r[6]}))
        except Exception as e:
            print(f"Error dating {self.game} report boards: {e}")
            return reports
        rows = []
        for r in reports:
            day, basis = dates.get(r[6]) or (r[7] if len(r) > 7 else None, 'votes')
            rows.append(tuple(r[:7]) + (day, basis) + tuple(r[8:]))
        # Stable sorts, last key first (the dates can't be negated).
        rows.sort(key=lambda r: r[3] or datetime.min, reverse=True)
        rows.sort(key=lambda r: r[2], reverse=True)
        rows.sort(key=lambda r: r[6] or '', reverse=True)
        rows.sort(key=lambda r: r[7] or date.min, reverse=True)
        return rows

    def admin_view(self, args, path, tabs=('reports', 'invalid', 'added')):
        """What an admin page shows of this game's lists, from its query args.

        q filters every list by word, or with a colon the reports by board
        (see _matching). settled=1 shows the reports SETTLED_RESULTS hides.
        rpage / ipage / apage pick a page of the reports, removed and added
        lists. tab is the tab to open, if it is one of `tabs`. `path` is the
        admin page's own path, for the links.
        """
        query = (args.get('q') or '').strip().lower()
        show_settled = args.get('settled') == '1'
        active_tab = args.get('tab') if args.get('tab') in tabs else 'reports'

        invalid_all, added_all = self.list_rows()
        reports_all = self.recent_reports()
        if self.board_dates is not None:
            reports_all = self._redate(reports_all)
        settled = [r for r in reports_all if r[4] in SETTLED_RESULTS]
        open_reports = [r for r in reports_all if r[4] not in SETTLED_RESULTS]
        # Column 6 of a report row is its board (see recent_reports).
        reports, reports_page, reports_pages = _paginate(
            _matching(reports_all if show_settled else open_reports, query, board_col=6),
            args.get('rpage'))
        invalid_words, invalid_page, invalid_pages = _paginate(
            _matching(invalid_all, query), args.get('ipage'))
        added_words, added_page, added_pages = _paginate(
            _matching(added_all, query), args.get('apage'))

        # Normally a word is in one list only (each change clears the other).
        # If one ever is in both, say so rather than let the admin page
        # disagree with the solver: Blossom and Smush still play it (the
        # added list wins), Guess The Phrase leaves it out (OverlayBank drops
        # removed phrases from its added ones too).
        in_both = sorted({w for w, *_ in invalid_all} & {w for w, *_ in added_all})

        return {
            'reports': reports,
            'invalid_words': invalid_words,
            'added_words': added_words,
            'reports_pager': _pager(path, args, 'reports', 'rpage', reports_page, reports_pages),
            'invalid_pager': _pager(path, args, 'invalid', 'ipage', invalid_page, invalid_pages),
            'added_pager': _pager(path, args, 'added', 'apage', added_page, added_pages),
            'open_count': len(open_reports),
            'settled_count': len(settled),
            'invalid_total': len(invalid_all),
            'added_total': len(added_all),
            'show_settled': show_settled,
            'settled_url': _admin_url(path, args, tab='reports',
                                      settled=None if show_settled else '1', rpage=None),
            'query': query,
            'clear_url': _admin_url(path, {'tab': active_tab, 'settled': args.get('settled')}),
            # Hidden fields for every form that changes a list, so the page
            # an action returns to (admin_return_url) keeps its search, tab
            # and pages. The page's script keeps 'tab' on the tab in view.
            'keep': {**{k: args[k] for k in _ADMIN_CARRIED_ARGS if args.get(k)},
                     'tab': active_tab},
            'active_tab': active_tab,
            'in_both': in_both,
            'votes_needed': self.threshold,
            **self._admin_constants(),
        }

    def empty_view(self, path, active_tab):
        """What admin_view gives when this game's tables can't be read, so an
        admin page's other tabs still work (and say what's wrong)."""
        pager = {'page': 1, 'pages': 1, 'prev': None, 'next': None, 'numbers': []}
        return {'reports': [], 'invalid_words': [], 'added_words': [],
                'reports_pager': pager, 'invalid_pager': pager, 'added_pager': pager,
                'open_count': 0, 'settled_count': 0, 'invalid_total': 0, 'added_total': 0,
                'show_settled': False, 'settled_url': path, 'query': '', 'clear_url': path,
                'keep': {'tab': active_tab}, 'active_tab': active_tab, 'in_both': [],
                'votes_needed': self.threshold, **self._admin_constants()}

    def _admin_constants(self):
        """The thresholds an admin page explains, and word_pop for its
        Popularity column."""
        return {'word_pop': word_pop,
                'crowd_remove_bands': CROWD_REMOVE_VOTES_BY_POP,
                'crowd_remove_rare': CROWD_REMOVE_VOTES_RARE,
                'crowd_add_votes': CROWD_ADD_VOTES,
                'crowd_window_days': self.window_days,
                'bulk_max_words': BULK_MAX_WORDS,
                'bulk_word_max_len': BULK_WORD_MAX_LEN}
