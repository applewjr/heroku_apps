"""The malloc threshold pin (helpers.pin_malloc_thresholds) and where app.py
calls it.

The pin is the fix for the dyno's memory creep: without it, glibc keeps each
thread arena's freed memory, ratcheting up to the largest block freed so far.
It only works if it runs before data.py and pandas allocate, so the order in
app.py is tested too.

Also the memory readings (rss_mb, proc_status_mb), app.py's mem_jump lines
and how long browsers may keep /static files.
"""

from datetime import date
from pathlib import Path

import helpers

APP_PY = Path(__file__).resolve().parents[1] / "app.py"


class _FakeLibc:
    def __init__(self):
        self.calls = []

    def mallopt(self, param, value):
        self.calls.append((param, value))
        return 1


def test_pin_sets_both_thresholds_to_128_kb(monkeypatch):
    libc = _FakeLibc()
    monkeypatch.setattr(helpers.ctypes, "CDLL", lambda name: libc)
    helpers.pin_malloc_thresholds()
    # M_TRIM_THRESHOLD (-1) and M_MMAP_THRESHOLD (-3). Setting either one
    # also turns off glibc's dynamic raising, which is the point.
    assert libc.calls == [(-1, 131072), (-3, 131072)]


def test_pin_does_nothing_without_glibc(monkeypatch):
    def no_glibc(name):
        raise OSError("libc.so.6: cannot open shared object file")
    monkeypatch.setattr(helpers.ctypes, "CDLL", no_glibc)
    helpers.pin_malloc_thresholds()   # Windows and macOS: no error


def test_release_memory_does_nothing_without_glibc(monkeypatch):
    def no_glibc(name):
        raise OSError("no glibc")
    monkeypatch.setattr(helpers.ctypes, "CDLL", no_glibc)
    helpers.release_memory()


STATUS = "Name:\tgunicorn\nVmHWM:\t  420000 kB\nVmRSS:\t  378880 kB\n"


def test_rss_counts_what_herokus_quota_counts(tmp_path):
    # RssAnon, not VmRSS: VmRSS also counts shared library pages, which read
    # 50-70 MB over Heroku Metrics and held ICE COLD builds back (2026-11-21).
    status = tmp_path / "status"
    status.write_text(STATUS + "RssAnon:\t  307200 kB\nRssFile:\t   71680 kB\n")
    assert helpers.rss_mb(status) == 300


def test_rss_falls_back_to_vmrss_without_rssanon(tmp_path):
    status = tmp_path / "status"
    status.write_text(STATUS)
    assert helpers.rss_mb(status) == 370


def test_rss_is_none_without_proc(tmp_path):
    assert helpers.rss_mb(tmp_path / "missing") is None


def test_status_reads_swap_too(tmp_path):
    status = tmp_path / "status"
    status.write_text(STATUS + "RssAnon:\t  307200 kB\nVmSwap:\t   71680 kB\n")
    assert helpers.proc_status_mb(status) == {"rss": 300, "swap": 70}


def test_status_without_swap_line_counts_none(tmp_path):
    status = tmp_path / "status"
    status.write_text(STATUS)
    assert helpers.proc_status_mb(status) == {"rss": 370, "swap": 0.0}


def test_status_is_none_when_missing_or_garbled(tmp_path):
    garbled = tmp_path / "status"
    garbled.write_text("RssAnon:\tlots\n")
    assert helpers.proc_status_mb(tmp_path / "missing") is None
    assert helpers.proc_status_mb(garbled) is None
    assert helpers.rss_mb(garbled) is None


class _Memory:
    """A fake /proc reading for MemJumpLog: set .rss and .swap between calls."""

    def __init__(self, rss=250.0, swap=0.0):
        self.rss, self.swap, self.fail = rss, swap, False

    def __call__(self):
        if self.fail:
            raise OSError("gone")
        return {"rss": self.rss, "swap": self.swap}


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _jumps(memory, clock=None, day=None):
    return helpers.MemJumpLog(status=memory, clock=clock or _Clock(),
                              today=day or (lambda: date(2026, 12, 17)))


def test_mem_jump_quiet_below_threshold(capsys):
    memory = _Memory()
    log = _jumps(memory)
    token = log.start()
    memory.rss += 19
    memory.swap += 19
    assert log.check(token, "GET", "/strands", 200) is None
    log.end(token)
    assert "mem_jump" not in capsys.readouterr().out


def test_mem_jump_logs_one_line_without_query_or_ip(capsys):
    memory, clock = _Memory(), _Clock()
    log = _jumps(memory, clock)
    other = log.start()          # a neighbour still running
    token = log.start()
    memory.rss, memory.swap = 310, 70
    clock.now += 2.4
    line = log.check(token, "POST", "/strands", 200)
    assert line == "mem_jump: POST /strands 200 in 2.4 s, rss 250->310 MB, swap 0->70 MB, 2 in flight"
    assert capsys.readouterr().out.strip() == line
    log.end(token)
    log.end(other)


def test_mem_jump_swap_alone_counts():
    memory = _Memory()
    log = _jumps(memory)
    token = log.start()
    memory.swap += 25
    assert log.check(token, "GET", "/connections", 200).startswith("mem_jump: GET /connections")


def test_mem_jump_one_line_per_path_per_ten_minutes():
    memory, clock = _Memory(), _Clock()
    log = _jumps(memory, clock)

    def jump(path):
        token = log.start()
        memory.rss += 30
        line = log.check(token, "GET", path, 200)
        log.end(token)
        return line

    assert jump("/strands")
    clock.now += helpers.MEM_JUMP_PATH_SECONDS - 1
    assert jump("/strands") is None
    assert jump("/connections")          # another path isn't held back
    clock.now += 1
    assert jump("/strands")


def test_mem_jump_daily_cap_then_next_day(capsys):
    memory, clock = _Memory(), _Clock()
    day = {"value": date(2026, 12, 17)}
    log = _jumps(memory, clock, lambda: day["value"])
    lines = []
    for i in range(helpers.MEM_JUMP_DAY_MAX + 5):
        token = log.start()
        memory.rss += 30
        lines.append(log.check(token, "GET", f"/page{i}", 200))
        log.end(token)
    kept = [line for line in lines if line]
    assert len(kept) == helpers.MEM_JUMP_DAY_MAX
    assert "no more until tomorrow" in kept[-1]
    day["value"] = date(2026, 12, 18)
    token = log.start()
    memory.rss += 30
    assert log.check(token, "GET", "/page0", 200)


def test_mem_jump_never_raises():
    memory = _Memory()
    log = _jumps(memory)
    memory.fail = True
    assert log.start() is None                   # unreadable at the start
    assert log.check(None, "GET", "/", 200) is None
    log.end(None)
    memory.fail = False
    token = log.start()
    memory.fail = True                           # unreadable at the end
    assert log.check(token, "GET", "/", 200) is None
    assert log.check(("not", "a token"), "GET", "/", 200) is None
    log.end(token)


def test_mem_jump_line_strips_control_characters():
    memory = _Memory()
    log = _jumps(memory)
    token = log.start()
    memory.rss += 30
    line = log.check(token, "GET", "/a\nJJ_ALERT check=x", 200)
    assert "\n" not in line and " check=x" not in line


def test_mem_jump_adds_disk_cache_when_cgroup_readable(tmp_path):
    stat = tmp_path / "memory.stat"
    stat.write_text("anon 1000\nfile 209715200\n")
    source = helpers.cgroup_cache_source([("v1", str(tmp_path / "nope"), "cache"), ("v2", str(stat), "file")])
    assert source == ("v2", str(stat), "file")
    memory = _Memory()
    log = helpers.MemJumpLog(status=memory, cache_source=source, clock=_Clock(), today=lambda: date(2026, 12, 17))
    token = log.start()
    memory.rss += 30
    assert log.check(token, "GET", "/", 200).endswith(", cache 200 MB")


def test_no_cgroup_source_where_none_readable(tmp_path):
    assert helpers.cgroup_cache_source([("v2", str(tmp_path / "missing"), "file")]) is None


def test_requests_still_work_with_memory_hooks(client, monkeypatch):
    # Where /proc exists the hooks read it twice a request; here they're fed
    # a fake that jumps, and the page must come back as usual.
    import app as app_module
    memory = _Memory()

    def jumpy():
        memory.rss += 15
        return {"rss": memory.rss, "swap": memory.swap}
    jumps = helpers.MemJumpLog(status=jumpy)
    monkeypatch.setattr(app_module, "mem_jumps", jumps)
    assert client.get("/about").status_code == 200
    assert jumps._in_flight == 0


def test_static_cache_lifetimes(client):
    font = client.get("/static/fonts/inter-v20-latin.woff2")
    assert font.status_code == 200
    assert font.cache_control.max_age == helpers.STATIC_YEAR
    assert font.cache_control.immutable
    icon = client.get("/static/favicon.ico")
    assert icon.cache_control.max_age == helpers.STATIC_WEEK
    assert not icon.cache_control.immutable
    # Unversioned files keep revalidating, so a change reaches browsers at once.
    robots = client.get("/static/robots.txt")
    assert robots.cache_control.max_age is None


def test_robots_blocks_only_the_bare_doghorse_data_call(client):
    # Google's rules: a Disallow path is a prefix, and a trailing $ ends it.
    import re
    groups = client.get("/robots.txt").get_data(as_text=True).replace("\r", "").split("\n\n")
    everyone = next(g for g in groups if g.startswith("User-agent: *"))
    rules = [line.split(":", 1)[1].strip() for line in everyone.splitlines() if line.startswith("Disallow:")]

    def blocked(path):
        return any(re.match(re.escape(r).replace(r"\$", "$") if r.endswith("$") else re.escape(r), path)
                   for r in rules if r)

    assert blocked("/doghorse/puzzle")
    # The page's own call: blocking it would leave Google's render of /doghorse empty.
    assert not blocked("/doghorse/puzzle?day=2026-12-20")
    assert not blocked("/doghorse")


def test_every_touch_icon_ask_gets_the_one_icon(client):
    for asked in ("/apple-touch-icon-precomposed.png", "/apple-touch-icon-240x240.png", "/apple-touch-icon.png"):
        response = client.get(asked)
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/static/apple-touch-icon.png"), asked


def test_only_versioned_fonts_are_kept_a_year():
    assert helpers.static_max_age("fonts/inter-v20-latin-ext.woff2") == helpers.STATIC_YEAR
    assert helpers.static_max_age("fonts\\inter-v20-latin.woff2") == helpers.STATIC_YEAR
    assert helpers.static_max_age("fonts/inter-latin.woff2") is None
    assert helpers.static_max_age("apple-touch-icon.png") == helpers.STATIC_WEEK
    assert helpers.static_max_age("ads.txt") is None
    assert helpers.static_max_age(None) is None


def test_app_pins_before_anything_big_loads():
    # The routes import data.py (the word lists) and pandas. A pin after them
    # would leave whatever they freed while loading to the old thresholds.
    src = APP_PY.read_text(encoding="utf-8")
    pin = src.index("pin_malloc_thresholds()")
    for later in ("from extensions import", "from routes import"):
        assert pin < src.index(later), later
