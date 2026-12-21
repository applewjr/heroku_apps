"""One memo for what a game page reads from MySQL at most once a minute:
today's boards (or word, starter, rounds), a board's crowd answers, James's
approvals.

Each game used to keep its own copy of this, and the copies had drifted into
three generations. One failed read cost Blossom, Smush and Chainle their
board for five minutes, and in nine others a failure that landed late could
write an old value over a newer one. The rules here are the newest copy's:

- A fresh value is served from memory.
- When it goes stale, the first request pushes it out `grace` seconds and
  reads again; the others keep the stale value meanwhile, so a slow database
  holds up one request, not all of them.
- A failed read alerts, keeps the last good value (or `empty` if there was
  none) and tries again after `retry` seconds.
- Two reads of one key can overlap (the first lookup of a day, or a read
  slower than the grace). Whichever order they finish in, the one that
  started last is kept, and a failure never replaces what another request
  stored.
- forget() (an admin change) drops everything. A read already running is
  used by its own request but not kept, since it may predate the change.
- get() never raises.
"""

import threading
import time

from monitoring import alerts

# peek()'s answer for a key never read, where None is a real value (a day
# looked up that has no word).
MISSING = object()


def _no_value(_key):
    return []


class DayMemo:
    """A value per key (a date, a board key, or None for a memo of one
    value), read through load(key) and kept `fresh` seconds. A failed load
    alerts under the name `alert` and is tried again after `retry` seconds.
    empty(key) is the value when a read fails with nothing known yet.
    prune(cache, key) runs after each value is stored, to keep the memo
    small. on_read(key, value) runs after a successful read is stored (never
    for a hit or a failure), outside the lock; it must never raise."""

    def __init__(self, load, alert, fresh, retry, grace=15, empty=_no_value,
                 prune=None, on_read=None):
        self.load, self.alert = load, alert
        self.fresh, self.retry, self.grace = fresh, retry, grace
        self.empty, self.prune, self.on_read = empty, prune, on_read
        # key -> (expires, value), time.monotonic() clock.
        self.cache = {}
        # key -> which read its value came from (reads are numbered as they
        # start). A key not here counts as read 0.
        self._read_of = {}
        # key -> how many reads of it are running. A pruned key keeps its
        # _read_of mark until they finish, so an older one can't land late
        # and be kept as fresh.
        self._running = {}
        self._reads = 0
        self._gen = 0
        self._lock = threading.Lock()

    def get(self, key=None):
        """The value for `key`: from the memo while fresh, else read again.
        The look, the push and the generation it notes are one step under
        the lock, so an admin change can't land between them and have the
        entry it cleared put back."""
        with self._lock:
            now = time.monotonic()
            entry = self.cache.get(key)
            if entry is not None and now < entry[0]:
                return entry[1]
            if entry is not None:
                entry = self.cache[key] = (now + self.grace, entry[1])
            gen = self._gen
            self._reads += 1
            read = self._reads
            self._running[key] = self._running.get(key, 0) + 1
        ok = False
        try:
            value = self.load(key)
            ok = True
        except Exception as e:
            alerts.alert_throttled(self.alert, exc=type(e).__name__, msg=e)
            value = entry[1] if entry is not None else self.empty(key)
        kept = False
        with self._lock:
            there = self.cache.get(key)
            if self._gen != gen:
                pass
            elif ok:
                kept = self._read_of.get(key, 0) < read
            elif there is entry:
                kept = True
            elif there is not None:
                # Another request got through meanwhile: serve what it found.
                value = there[1]
            if kept:
                self.cache[key] = (time.monotonic() + (self.fresh if ok else self.retry), value)
                if ok:
                    self._read_of[key] = read
                if self.prune is not None:
                    self.prune(self.cache, key)
                    for gone in [k for k in self._read_of if k not in self.cache and k not in self._running]:
                        del self._read_of[gone]
            self._running[key] -= 1
            if not self._running[key]:
                del self._running[key]
                if key not in self.cache:
                    self._read_of.pop(key, None)
        if kept and ok and self.on_read is not None:
            self.on_read(key, value)
        return value

    def peek(self, key=None, missing=None):
        """The value for `key` as the last read left it, fresh or not, or
        `missing` if it hasn't been read. Never reads the database: first
        paint depends on that."""
        entry = self.cache.get(key)
        return missing if entry is None else entry[1]

    def forget(self):
        """After an admin change: the next request reads again."""
        with self._lock:
            self._gen += 1
            self.cache.clear()
            self._read_of.clear()


def days_around(n, over=0):
    """prune for a memo keyed by date: once more than `over` days are held,
    drop those more than `n` days from the one just read."""
    def prune(cache, day):
        if len(cache) > over:
            for old in [d for d in cache if abs((d - day).days) > n]:
                del cache[old]
    return prune


def at_most(n):
    """prune for a memo keyed by board: past `n` entries, drop the expired
    ones, or if none has expired every one but the key just read."""
    def prune(cache, key):
        if len(cache) > n:
            now = time.monotonic()
            expired = [k for k, (until, _v) in cache.items() if until < now and k != key]
            for old in expired or [k for k in cache if k != key]:
                del cache[old]
    return prune
