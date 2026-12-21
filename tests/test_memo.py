"""memo.DayMemo: the one memo every game's today's boards, words, rounds,
answers and approvals go through (routes/*.py). The mechanics are tested
here once; each game's own tests keep one check that its page reads through
its memo."""

import threading
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import memo
from memo import MISSING, DayMemo, at_most, days_around

DAY = date(2026, 12, 20)
ALERT = 'game_board_read_failed'


@pytest.fixture
def clock(monkeypatch):
    """memo's clock, moved by hand."""
    now = SimpleNamespace(t=1000.0)
    monkeypatch.setattr(memo, 'time', SimpleNamespace(monotonic=lambda: now.t))
    return now


@pytest.fixture
def fired(monkeypatch):
    out = []
    monkeypatch.setattr(memo.alerts, 'alert_throttled', lambda check, **fields: out.append(check))
    return out


class Loads:
    """A load that gives its values in turn, raising any that is an exception."""

    def __init__(self, *values):
        self.values, self.calls = list(values), []

    def __call__(self, key):
        self.calls.append(key)
        value = self.values.pop(0)
        if isinstance(value, Exception):
            raise value
        return value


class Overlap:
    """Loads that can be held mid-read: load n (from 1) waits on held[n]
    when there is one, then gives results[n] (raising an exception)."""

    def __init__(self, results, held=()):
        self.results, self.calls = results, 0
        self.started = {n: threading.Event() for n in results}
        self.held = {n: threading.Event() for n in held}
        self.lock = threading.Lock()

    def __call__(self, key):
        with self.lock:
            self.calls += 1
            n = self.calls
        self.started[n].set()
        if n in self.held:
            assert self.held[n].wait(5)
        result = self.results[n]
        if isinstance(result, Exception):
            raise result
        return result


def _memo(load, **kw):
    # fresh and retry differ here, so each test can see which one applied.
    return DayMemo(load, ALERT, fresh=60, retry=45, **kw)


def _in_thread(m, key=DAY):
    got = []
    t = threading.Thread(target=lambda: got.append(m.get(key)))
    t.start()
    return t, got


def test_a_value_is_read_once_while_fresh(clock):
    load = Loads(['A'], ['B'])
    m = _memo(load)
    assert m.get(DAY) == m.get(DAY) == ['A']
    clock.t += 61
    assert m.get(DAY) == ['B']
    assert load.calls == [DAY, DAY]


def test_a_memo_of_one_value_needs_no_key(clock):
    load = Loads(('boards', 'answers'))
    m = _memo(load)
    assert m.get() == m.get() == ('boards', 'answers')
    assert load.calls == [None]


def test_a_stale_value_is_served_while_one_request_reads_again(clock):
    load = Overlap({1: ['NEW']}, held=[1])
    m = _memo(load)
    m.cache[DAY] = (clock.t - 1, ['OLD'])
    t, got = _in_thread(m)
    assert load.started[1].wait(5)
    assert m.get(DAY) == ['OLD']          # pushed out 15 s: no second read
    assert load.calls == 1
    load.held[1].set()
    t.join(5)
    assert got == [['NEW']] and m.get(DAY) == ['NEW']


def test_a_failed_read_keeps_the_last_value_and_retries_after_the_window(clock, fired):
    load = Loads(['A'], RuntimeError('pool exhausted'), ['B'])
    m = _memo(load)
    assert m.get(DAY) == ['A']
    clock.t += 61
    assert m.get(DAY) == ['A']
    assert fired == [ALERT]
    clock.t += 44
    assert m.get(DAY) == ['A'] and len(load.calls) == 2
    clock.t += 2
    assert m.get(DAY) == ['B']


def test_a_failed_read_with_nothing_known_is_the_empty_value(clock, fired):
    assert _memo(Loads(RuntimeError('down'))).get(DAY) == []
    m = DayMemo(Loads(RuntimeError('down')), ALERT, 60, 45, empty=lambda key: f'none for {key}')
    assert m.get('KEY') == 'none for KEY'
    assert fired == [ALERT, ALERT]


def test_a_failure_never_replaces_a_newer_success(clock, fired):
    load = Overlap({1: RuntimeError('timed out'), 2: ['NEW']}, held=[1])
    m = _memo(load)
    m.cache[DAY] = (clock.t - 1, ['OLD'])
    t, got = _in_thread(m)
    assert load.started[1].wait(5)
    clock.t += 16                          # the first read outlived its grace
    assert m.get(DAY) == ['NEW']
    load.held[1].set()
    t.join(5)
    assert got == [['NEW']]                # the failed one serves what the other found
    assert m.cache[DAY] == (clock.t + 60, ['NEW'])


def test_an_older_read_that_lands_late_is_not_kept(clock):
    load = Overlap({1: ['OLDER'], 2: ['NEWER']}, held=[1])
    m = _memo(load)
    m.cache[DAY] = (clock.t - 1, ['OLD'])
    t, got = _in_thread(m)
    assert load.started[1].wait(5)
    clock.t += 16
    assert m.get(DAY) == ['NEWER']
    load.held[1].set()
    t.join(5)
    assert got == [['OLDER']]              # its own request still gets it
    assert m.peek(DAY) == ['NEWER']


def test_a_read_that_works_is_kept_after_a_later_one_that_failed(clock, fired):
    load = Overlap({1: ['NEW'], 2: RuntimeError('timed out')}, held=[1])
    m = _memo(load)
    m.cache[DAY] = (clock.t - 1, ['OLD'])
    t, got = _in_thread(m)
    assert load.started[1].wait(5)
    clock.t += 16
    assert m.get(DAY) == ['OLD']           # failed: keeps the last good value
    load.held[1].set()
    t.join(5)
    assert m.cache[DAY] == (clock.t + 60, ['NEW'])


def test_an_admin_change_during_a_read_is_not_overwritten(clock):
    load = Overlap({1: ['BEFORE'], 2: ['AFTER']}, held=[1])
    m = _memo(load)
    t, got = _in_thread(m)
    assert load.started[1].wait(5)
    m.forget()
    load.held[1].set()
    t.join(5)
    assert got == [['BEFORE']] and m.cache == {}
    assert m.get(DAY) == ['AFTER']


def test_a_failed_read_after_an_admin_change_keeps_nothing_old(clock, fired):
    m = _memo(Loads(['BEFORE'], RuntimeError('down')))
    assert m.get(DAY) == ['BEFORE']
    m.forget()
    assert m.get(DAY) == []


def test_the_memo_is_read_and_written_under_its_lock(clock):
    """So an admin change can't land between the look and the push, and
    have the entry it cleared put back."""
    m = _memo(lambda day: ['A'])

    class Watched(dict):
        def get(self, key, default=None):
            assert m._lock.locked(), 'read outside the lock'
            return super().get(key, default)

        def __setitem__(self, key, value):
            assert m._lock.locked(), 'written outside the lock'
            super().__setitem__(key, value)

    m.cache = Watched()
    m.get(DAY)                             # a miss, then the store
    clock.t += 61
    m.get(DAY)                             # stale: pushed out, read again
    assert DAY in m.cache


def test_days_around_drops_days_far_from_the_one_read(clock):
    m = _memo(lambda day: day.isoformat(), prune=days_around(2))
    for d in (DAY - timedelta(days=3), DAY + timedelta(days=2), DAY):
        m.get(d)
    assert sorted(m.cache) == [DAY, DAY + timedelta(days=2)]


def test_days_around_can_wait_until_more_are_held(clock):
    m = _memo(lambda day: day.isoformat(), prune=days_around(2, over=3))
    far = [DAY - timedelta(days=n) for n in (30, 20, 10)]
    for d in far:
        m.get(d)
    assert len(m.cache) == 3
    m.get(DAY)
    assert list(m.cache) == [DAY]


def test_at_most_drops_the_expired_entries_then_all_but_the_newest(clock):
    m = _memo(lambda key: key.lower(), prune=at_most(2))
    m.get('A'), m.get('B')
    clock.t += 61
    m.get('C')
    assert sorted(m.cache) == ['C']
    m.get('D'), m.get('E')
    assert sorted(m.cache) == ['E']


@pytest.mark.parametrize('prune, key, other', [(days_around(2), DAY, DAY + timedelta(days=5)),
                                              (at_most(1), 'A', 'B')])
def test_an_older_read_that_lands_after_its_key_was_pruned_is_not_kept(clock, prune, key, other):
    load = Overlap({1: ['OLDER'], 2: ['NEWER'], 3: ['OTHER'], 4: ['AGAIN']}, held=[1])
    m = _memo(load, prune=prune)
    t, got = _in_thread(m, key)
    assert load.started[1].wait(5)
    assert m.get(key) == ['NEWER']         # a cold key: this request reads too
    m.get(other)                           # and its value is pruned away
    assert m.peek(key) is None
    load.held[1].set()
    t.join(5)
    assert got == [['OLDER']]
    assert m.peek(key) is None             # not kept as fresh
    assert list(m._read_of) == [other]     # the mark went once the reads finished
    assert m.get(key) == ['AGAIN']


def test_on_read_runs_only_after_a_stored_success(clock, fired):
    seen = []
    m = _memo(Loads(['A'], RuntimeError('down')), on_read=lambda key, value: seen.append((key, value)))
    m.get(DAY), m.get(DAY)
    clock.t += 61
    m.get(DAY)
    assert seen == [(DAY, ['A'])]


def test_peek_never_reads(clock):
    load = Loads(None)
    m = _memo(load)
    assert m.peek(DAY) is None and m.peek(DAY, MISSING) is MISSING
    m.get(DAY)
    clock.t += 600
    assert m.peek(DAY, MISSING) is None    # read, and there was no word
    assert load.calls == [DAY]
