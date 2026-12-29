"use strict";
/* Pulse: what this device keeps, and how it gets to the server.

   Every change goes on a waiting list on the device first, then to the server.
   It leaves the waiting list only when the server says it's saved. The screen
   is always `base` (the last copy from the server) with the waiting changes
   done on top, so nothing on it can be lost by a dead spot, a closed laptop or
   a restart.

   In storage, each key starting with "pulse:":
     base          {rev, list, day, lines, rules, notes, holidays, hidden, ends, tabs, pads};
                   written only under the sync lock. day: the one the server last
                   filled in for. hidden: what James hid from the calendar. ends:
                   when the parts of a day end, once he changed them. tabs and
                   pads: the tabs above Notes, and what's on all but the first
     wait:<tab>    one waiting list per open tab, so two tabs never overwrite
                   each other's. A closed tab's list is taken over by another
     refused       what the server wouldn't take, until James closes it
     draft         words in the add box that weren't added yet: {text, day}
     out           how often "Sign out everywhere" had been used

   Loaded before the page is drawn, for the theme and the text size. */
window.Pulse = {};
(function (P) {
  var page = document.documentElement.dataset, KEY = "pulse:";
  // Not James's own device: nothing stays on it once the tab is closed.
  var box = page.mine === "1" ? localStorage : sessionStorage;
  var TIMEOUT = 8000, RETRY = [1000, 2000, 5000, 10000], RETRY_MAX = 30000, TYPING = 800;
  // How often to ask for news, which is only ever what another device changed.
  // Each time is a line in the site's log, which has a daily limit. A screen
  // nobody has touched for IN_USE asks seldom: it asks at once when they're back.
  var IN_USE = 60000, NEWS = 30000, NEWS_IDLE = 300000;
  var OPS_MOST = 200, CHARS_MOST = 300000, LEAVING_MOST = 60000, KEEP_CLOSED = 3600000;

  function read(key) { try { return JSON.parse(box.getItem(KEY + key)); } catch (e) { return null; } }
  var unkept = {};         // what there was no room for: key -> value. It's only on this page
  function write(key, value) {
    try { box.setItem(KEY + key, JSON.stringify(value)); P.full = false; delete unkept[key]; } catch (e) { P.full = true; unkept[key] = value; }
    return !P.full;
  }
  function drop(key) { delete unkept[key]; try { box.removeItem(KEY + key); } catch (e) { /* storage is off */ } }
  function newId() {                            // 24 letters and digits
    var out = "c", bytes = crypto.getRandomValues(new Uint8Array(23));
    bytes.forEach(function (b) { out += (b % 36).toString(36); });
    return out;
  }

  P.read = read; P.write = write; P.drop = drop; P.newId = newId;
  P.full = false;          // the browser has no room left
  P.signedOut = false;
  P.erased = false;        // signed out by James, here or everywhere: this device let go of its copy
  P.behind = null;         // the server's list is older than ours: James has to choose
  P.calendar = "";         // what's wrong with Google Calendar, as the server last said
  P.draft = function () { return ""; };         // view.js: the words in the add box
  P.changed = function () {};   // view.js: the list moved on, from outside this page or by a save
  P.told = function () {};      // view.js: the word next to the dot may have changed
  P.lost = function () {};      // view.js: moves, checks and deletes the server wouldn't take, as [{op, why}]
  P.busy = function () { return true; };        // view.js: is James in the middle of something?

  page.theme = read("theme") || "dark";
  page.size = read("size") || "normal";
  if (page.out !== undefined) write("out", +page.out);

  /* ---------------------------------------------------------------- the clock, set right by the server's */
  var skew = 0, lastAt = 0;
  P.now = function () { return Date.now() + skew; };

  /* ---------------------------------------------------------------- the two copies */
  var V = 2, tab = newId(), mine = [], others = {}, lastKey = 0, base = readBase() || blank(), refused = read("refused") || [];
  function blank() { return { v: V, rev: 0, list: "", day: "", lines: {}, rules: {}, notes: { text: "", rev: 0 }, holidays: {}, hidden: {}, ends: {}, tabs: [], pads: {} }; }
  /* A copy kept by an older Pulse is shown, and then asked for whole. One
     without `ends` or `tabs` is too: that Pulse let them pass, so they'd never be
     sent again. */
  function readBase() {
    var b = read("base"); if (b && b.v !== V) { b.v = V; b.rev = 0; b.rules = {}; b.day = ""; }
    if (b && !(b.ends && b.tabs)) { b.rev = 0; b.tabs = b.tabs || []; b.pads = b.pads || {}; }
    return b;
  }
  function keep() { if (mine.length) write("wait:" + tab, mine); else drop("wait:" + tab); }
  function otherTabs() {
    var ids = [];
    for (var i = 0; i < box.length; i++) if (box.key(i).indexOf(KEY + "wait:") === 0) ids.push(box.key(i).slice(KEY.length + 5));
    return ids.filter(function (id) { return id !== tab; });
  }
  /* What this device's other tabs have waiting. Each holds a lock while it's
     open (adopt()), so asking for that lock tells us the moment it's closed. */
  var watched = {};
  function lookAround() {
    others = {};
    otherTabs().forEach(function (id) {
      others[id] = read("wait:" + id) || [];
      if (watched[id]) return; watched[id] = 1;
      navigator.locks.request("pulse-tab-" + id, function () { delete watched[id]; }).then(function () { cycle(); });
    });
  }
  function byTime(a, b) { return a.at - b.at; }
  function waiting() { return Object.keys(others).reduce(function (all, id) { return all.concat(others[id]); }, []).concat(mine).sort(byTime); }
  P.waiting = waiting;
  P.refused = function () { return refused; };
  /* Something was let go, so there may be room now for words there wasn't room for. */
  function tryAgain() {
    if (refused.length && unkept.refused) write("refused", refused);
    if (P.draft() && unkept.draft) write("draft", unkept.draft);
  }
  P.closeRefused = function (id) { refused = refused.filter(function (x) { return x.id !== id; }); write("refused", refused); };
  P.base = function () { return base; };

  /* The list as James sees it. */
  P.replay = function () {
    var book = { rows: {}, rules: Object.assign({}, base.rules), notes: { text: base.notes.text, rev: base.notes.rev }, holidays: base.holidays || {}, hidden: Object.assign({}, base.hidden), ends: Object.assign({}, P.ENDS, base.ends), tabs: base.tabs, pads: Object.assign({}, base.pads) };
    Object.keys(base.lines).forEach(function (id) { book.rows[id] = Object.assign({}, base.lines[id]); });
    if (P.today() > base.day) P.tidy(book, true);             // the server hasn't had this day yet
    waiting().forEach(function (op) { P.apply(book, op); });
    P.tidy(book);
    return book;
  };

  /* ---------------------------------------------------------------- a new change */
  P.push = function (op, typing) {
    op.id = newId(); op.by = tab; op.at = lastAt = Math.max(P.now(), lastAt + 1);
    mine.push(op); keep();
    lastKey = typing ? Date.now() : 0;
    P.told(); next(); return op;
  };
  /* Typing changes one waiting change on every key, until it has been sent
     once. After that it may be saved already, so it's never touched again. */
  P.type = function (op) {
    var last = mine[mine.length - 1];
    if (last && !last.tried && last.line === op.line && last.tab === op.tab && (last.kind === op.kind || last.kind === "add" && op.kind === "text")) {
      last.text = op.text; keep(); lastKey = Date.now(); P.told(); next(); return last;
    }
    return P.push(op, true);
  };
  P.settle = function () { if (lastKey) { lastKey = 0; next(); } };      // done typing: send it now
  /* What a new text for a line is typed over: the last change to it that's
     still waiting, or else the version the server gave us. Without a line, for
     the notes on a tab. */
  P.over = function (line, tab) {
    var row = line ? base.lines[line] : null, on = null;
    waiting().forEach(function (op) { if (line ? op.line === line && (op.kind === "text" || op.kind === "add") : op.kind === "notes" && (op.tab || "") === (tab || "")) on = op.id; });
    return { over: line ? (row ? row.text_rev : 0) : P.padOf(base, tab).rev, on: on };
  };

  /* ---------------------------------------------------------------- talking to the server */
  async function call(path, body) {
    var stop = new AbortController(), timer = setTimeout(function () { stop.abort(); }, TIMEOUT), from = Date.now();
    try {
      var answer = await fetch(path, {
        method: body ? "POST" : "GET", body: body && JSON.stringify(body), signal: stop.signal, cache: "no-store",
        headers: body ? { "Content-Type": "application/json", "X-Pulse": "1" } : {}
      });
      var json = answer.status === 204 ? null : await answer.json().catch(function () { return null; });
      var clock = +answer.headers.get("X-Pulse-Now"), version = answer.headers.get("X-Pulse-Version");
      if (clock) { var off = clock - (from + Date.now()) / 2; skew = Math.abs(off) > 2000 ? Math.round(off) : 0; }
      if (version) P.newVersion = version !== page.version;
      var calendar = answer.headers.get("X-Pulse-Cal");       // only there when signed in
      if (calendar !== null) P.calendar = calendar;
      if (answer.status === 200 && !json) return { status: 0 };        // not Pulse's answer: a hotel's sign-in page, say
      return { status: answer.status, json: json };
    } catch (e) { return { status: 0 }; } finally { clearTimeout(timer); }
  }
  P.call = call;

  /* Changes left by a tab that's closed. A tab holds a lock for as long as
     it's open, so a list whose lock is free belongs to nobody. */
  navigator.locks.request("pulse-tab-" + tab, function () { return new Promise(function () {}); });
  async function adopt() {
    for (var id of otherTabs()) {
      await navigator.locks.request("pulse-tab-" + id, { ifAvailable: true }, function (lock) {
        if (!lock) return;
        var have = {}; mine.forEach(function (op) { have[op.id] = 1; });
        var left = (read("wait:" + id) || []).filter(function (op) { return !have[op.id]; });
        left.forEach(function (op) { op.tried = 1; });
        mine = left.concat(mine).sort(byTime);
        if (!mine.length || write("wait:" + tab, mine)) drop("wait:" + id);
        delete others[id];
      });
    }
  }

  function typing() { return lastKey && Date.now() - lastKey < TYPING; }
  function ready() {
    var ops = typing() ? mine.slice(0, -1) : mine, size = 0;
    if (single) return ops.slice(0, 1);
    return ops.filter(function (op, i) { size += JSON.stringify(op).length; return !i || i < OPS_MOST && size < CHARS_MOST; });
  }

  var running = false, again = false, timer = 0, fails = 0, failedAt = 0, bad = 0, single = false, strikes = {}, used = Date.now(), asked = 0;
  async function cycle() {
    clearTimeout(timer);
    if (running) { again = true; return; }
    if (P.signedOut || P.behind) return;
    running = true; again = false; asked = Date.now();
    try { await navigator.locks.request("pulse-sync", run); } finally { running = false; }
    P.told();
    if (again) cycle(); else next();
  }
  P.sync = cycle;

  async function run() {
    await adopt();
    var ops = ready(), answer;
    base = readBase() || base;                  // another tab may have moved it on
    if (ops.length) {
      ops.forEach(function (op) { op.tried = 1; }); keep();
      answer = await call("/pulse/ops", { since: base.rev, list: base.list, ops: ops });
    } else answer = await call("/pulse/state?since=" + base.rev + "&list=" + encodeURIComponent(base.list));
    if (answer.status === 401) return signedOut(answer.json);
    if (answer.status === 204 || answer.status === 200 && take(answer.json, ops)) { fails = bad = 0; if (!mine.length) single = false; return; }
    fails++; failedAt = Date.now();
    var refusing = answer.status >= 400 && answer.status !== 429 && ops.length;
    if (!refusing) return;
    if (!single) { single = ++bad >= 3; return; }
    // One change at a time, and this one failed. Is it this change, or the
    // server? An empty batch goes the same way without it. Three rounds of
    // that, with the usual waits between, before giving up on the change.
    var test = await call("/pulse/ops", { since: base.rev, list: base.list, ops: [] });
    if (test.status !== 200) return;
    answer = await call("/pulse/ops", { since: base.rev, list: base.list, ops: ops });
    if (answer.status === 200 && take(answer.json, ops)) { fails = 0; return; }
    if (answer.status < 400 || answer.status === 401 || answer.status === 429) return;
    var id = ops[0].id, n = (strikes[id] || 0) + 1; strikes = {}; strikes[id] = n; if (n < 3) return;
    fails = 0; refuse(ops[0], "the server couldn't save it"); done([id]); P.changed();
  }

  /* The server's answer. False when it isn't one we can use. */
  function take(json, sent) {
    if (P.erased) return true;                  // it was on its way when James signed out
    if (json.behind) { P.behind = json; P.changed(); return true; }
    var whole = json.whole || json.list !== base.list, results = json.results || [], now = Date.now();
    if (sent.length && !results.length && !whole) return false;
    var was = base;
    base = whole ? blank() : Object.assign({}, base, { lines: Object.assign({}, base.lines), rules: Object.assign({}, base.rules) });
    json.lines.forEach(function (row) { if (row.state !== "open" && row.state !== "miss") row.t = now; base.lines[row.id] = row; });
    (json.rules || []).forEach(function (rule) { base.rules[rule.id] = rule; });
    if (json.notes) base.notes = json.notes;
    if (json.holidays) base.holidays = json.holidays;
    if (json.hidden) base.hidden = json.hidden;
    if (json.ends) base.ends = json.ends;
    if (json.tabs) base.tabs = json.tabs;
    if (json.pads) base.pads = Object.assign({}, base.pads, json.pads);
    base.rev = json.rev; base.list = json.list; base.day = json.day || "";
    // Checked off lines stay a while, so Undo shows them at once. A repeat's
    // stay until their day is over: ownCopy() needs them.
    Object.keys(base.lines).forEach(function (id) { var r = base.lines[id]; if (r.t && now - r.t > KEEP_CLOSED && !(r.series && r.series_day >= base.day)) delete base.lines[id]; });
    write("base", base);
    var lost = [];
    results.forEach(function (r) {
      if (r.ok) return; var op = sent.filter(function (x) { return x.id === r.id; })[0];
      refuse(op, r.why); if (op && /^(move|check|remove)$/.test(op.kind)) lost.push({ op: op, why: r.why });
    });
    done(results.map(function (r) { return r.id; }));
    P.aside = results.filter(function (r) { return r.aside; }).map(function (r) { return r.id; });
    if (whole || json.lines.length || json.notes || json.holidays || json.hidden || json.ends || json.tabs || json.pads || results.length || was.rev !== base.rev || was.day !== base.day) P.changed();
    if (lost.length) P.lost(lost);
    return true;
  }
  function done(ids) { mine = mine.filter(function (op) { return ids.indexOf(op.id) < 0; }); keep(); tryAgain(); }
  /* Nothing typed is thrown away: words the server won't take stay on the page. */
  function refuse(op, why) {
    if (!op || typeof op.text !== "string" || !op.text.trim()) return;
    refused = refused.filter(function (x) { return x.id !== op.on; });       // typed on from that one: this has it all
    refused.push({ id: op.id, line: op.line, text: op.text, why: why }); write("refused", refused);
  }

  function next() {
    clearTimeout(timer);
    if (running) { again = again || !!mine.length && !typing(); return; }
    if (P.signedOut || P.behind) return;
    var ms;
    if (fails) ms = Math.max(0, failedAt + (RETRY[fails - 1] || RETRY_MAX) - Date.now());      // from the failure, or typing on would keep putting it off
    else if (ready().length) ms = 0;
    else if (mine.length) ms = TYPING;
    else ms = Date.now() - used < IN_USE ? NEWS : NEWS_IDLE;
    if (document.hidden && !mine.length) return;       // nothing to send and nobody looking
    timer = setTimeout(cycle, ms);
  }

  /* What the dot says: [look, words]. */
  var CALENDAR = { setup: "Calendar isn't set up right", role: "Calendar isn't view only", old: "Calendar not read lately" };
  P.status = function () {
    var n = waiting().length, some = n ? ", " + n + " waiting" : "";
    if (P.full) return ["off", "This browser is out of room" + some];
    if (P.signedOut) return ["off", "Signed out" + some];
    if (P.behind) return ["off", "Which list?"];
    if (fails) return ["off", "Offline" + some];
    if (n) return ["busy", "Saving"];
    return P.calendar ? ["warn", "Saved. " + (CALENDAR[P.calendar] || "Calendar has a problem")] : ["ok", "Saved"];
  };

  /* ---------------------------------------------------------------- signing in and out */
  /* James signed out, so this device forgets the list, in every open tab. What
     it hadn't sent yet stays, and goes out after the next sign-in here. */
  var tabs = new BroadcastChannel("pulse"); tabs.onmessage = letGo;
  function letGo() { P.signedOut = P.erased = true; base = blank(); drop("base"); tryAgain(); others = {}; P.changed(); return forgetPage(); }
  /* The page sw.js kept goes too: signed out, Pulse doesn't open without signal. */
  function forgetPage() {
    if (!window.caches) return Promise.resolve();
    return ourStores().then(function (names) { return Promise.all(names.map(function (n) { return caches.delete(n); })); }).catch(function () {});
  }
  function ourStores() { return caches.keys().then(function (names) { return names.filter(function (n) { return n.indexOf("pulse-") === 0; }); }); }
  function signedOut(json) {
    if (json && json.out > +page.out) { tabs.postMessage("out"); letGo(); return; }      // "Sign out everywhere"
    P.signedOut = true; P.changed();            // it only ran out: the list stays
  }
  P.signIn = async function (username, password, own, code) {
    var answer = await call("/pulse/signin", { username: username, password: password, mine: own, code: code });
    if (answer.status !== 200) return answer.status === 401 ? "wrong" : "offline";
    if (P.erased) { reload(); return ""; }
    page.out = answer.json.out; write("out", +page.out);
    P.signedOut = false; fails = 0; P.changed(); cycle(); return "";         // changed: the box goes away also when there's no news
  };
  /* Under the lock, so no tab has an answer on its way then: it could bring the
     list back, or a renewed sign-in. */
  P.signOut = function (everywhere) {
    return navigator.locks.request("pulse-sync", async function () {
      var answer = await call("/pulse/signout", { everywhere: everywhere });
      if (answer.status !== 200) return false;
      tabs.postMessage("out"); await letGo(); reload(); return true;
    });
  };

  /* ---------------------------------------------------------------- putting a list back */
  P.restore = async function (file) {
    var answer = await call("/pulse/restore", file);
    if (answer.status !== 200) {
      if (answer.status && answer.status < 500) return answer.status === 400 && answer.json && answer.json.error || "The server didn't take it, so nothing was changed.";
      cycle(); return "The server didn't answer, so the list may or may not be back. Look at it before you try again.";
    }
    await navigator.locks.request("pulse-sync", function () {
      // What's still waiting was typed over the lines just put back.
      mine.forEach(function (op) { if ("over" in op) op.over = answer.json.rev; });
      P.behind = null; take(answer.json, []);
    });
    cycle(); return "";
  };
  P.useServers = async function () {            // the server's list is older, and it's the one James wants
    var why = await navigator.locks.request("pulse-sync", async function () {     // locked, like every call that renews the sign-in
      var answer = await call("/pulse/state?since=0&list=");
      if (answer.status !== 200 && answer.status !== 204) return "The server didn't answer. Try again.";
      P.behind = null; take(answer.json || { whole: true, rev: 0, list: "", lines: [] }, []); return "";
    });
    if (!why) cycle(); return why;
  };
  /* The device's copy, as a file Restore can read. asShown: with the changes
     still waiting, as James sees it. Not for a restore from here: they're sent
     after it, and the server would refuse to add a line it already has. */
  P.ownCopy = function (asShown) {
    var book = asShown ? P.replay() : { rows: base.lines, rules: base.rules, notes: base.notes, hidden: base.hidden, ends: base.ends, tabs: base.tabs, pads: base.pads };
    var lines = Object.keys(book.rows).map(function (id) { return book.rows[id]; }).filter(function (r) {
      return r.state === "open" || r.state === "miss" || r.series && r.series_day >= base.day && /^(done|gone)$/.test(r.state);
    }), there = {}; lines.forEach(function (r) { there[r.id] = 1; });
    return { pulse: 2, saved_at: new Date(P.now()).toISOString(), notes: book.notes.text, hidden: book.hidden || {}, ends: book.ends || {},
      tabs: book.tabs.filter(function (t) { return !t.gone; }).map(function (t) { return t.id ? { id: t.id, name: t.name, notes: P.padOf(book, t.id).text } : { id: "", name: t.name }; }),
      rules: Object.keys(book.rules).filter(function (id) { return there[id]; }).map(function (id) { return book.rules[id]; }),
      lines: lines.map(function (r) { r = Object.assign({}, r); delete r.t; delete r.text_rev; return r; }) };
  };

  /* ---------------------------------------------------------------- when to look */
  function wake() {                             // coming back to the page is two or three events at once: ask only once
    if (document.hidden) return;
    used = Date.now(); if (fails || used - asked > 1000) cycle(); else next();
  }
  function touched() { var idle = Date.now() - used; used = Date.now(); if (idle >= IN_USE) cycle(); }
  /* Leaving: what's still waiting goes out with a request that outlives the
     page. The answer goes nowhere, so it's all sent again on the next visit,
     and the server skips what it already has. */
  function leave() {
    lastKey = 0;
    if (P.signedOut || P.behind || !mine.length) return;
    var ops = mine.slice(0, OPS_MOST), body;
    while (ops.length && new Blob([body = JSON.stringify({ since: base.rev, list: base.list, ops: ops })]).size > LEAVING_MOST) ops.pop();
    if (!ops.length) return;
    ops.forEach(function (op) { op.tried = 1; }); keep();
    // Leaving: this one holds no lock, so its answer mustn't renew the sign-in.
    fetch("/pulse/ops", { method: "POST", keepalive: true, body: body, headers: { "Content-Type": "application/json", "X-Pulse": "1", "X-Pulse-Leaving": "1" } }).catch(function () {});
  }
  /* Words that aren't saved yet and that the browser had no room to keep. */
  function onlyHere() { return !!(mine.length && unkept["wait:" + tab] || refused.length && unkept.refused || P.draft() && unkept.draft); }
  /* The browser's own "Leave site?", only when leaving would lose something:
     those, or any words that aren't saved yet on a device that isn't James's. */
  var going = false;
  function reload() { going = !onlyHere(); location.reload(); }
  addEventListener("beforeunload", function (e) {
    if (!going && (onlyHere() || page.mine !== "1" && (waiting().length || refused.length || P.draft()))) e.preventDefault();
  });
  addEventListener("focus", wake); addEventListener("online", wake); addEventListener("pageshow", wake);
  addEventListener("offline", function () { cycle(); });
  addEventListener("pagehide", leave);
  document.addEventListener("visibilitychange", function () { if (document.hidden) leave(); else wake(); });
  ["pointerdown", "pointermove", "keydown"].forEach(function (k) { addEventListener(k, touched, { passive: true, capture: true }); });
  addEventListener("storage", function (e) {   // another tab on this device
    if (e.storageArea !== box || !e.key) return;
    if (e.key === KEY + "base" && e.newValue) base = readBase() || base;
    else if (e.key.indexOf(KEY + "wait:") === 0) lookAround();
    else if (e.key === KEY + "refused") {
      var ours = unkept.refused ? refused : [];             // one of these may be nowhere else
      refused = read("refused") || [];
      ours.forEach(function (x) { if (!refused.some(function (y) { return y.id === x.id; })) refused.push(x); });
    }
    else return;
    P.changed(); P.told();
  });
  /* A new version of Pulse: load it once nothing is being typed or waiting.
     At most once every few minutes, since two versions answer during a deploy. */
  function mayReload() { return !waiting().length && !P.busy() && !onlyHere(); }
  setInterval(function () {
    if (!P.newVersion || !mayReload() || Date.now() - (read("reloaded") || 0) < 180000) return;
    write("reloaded", Date.now()); newest().then(function () { if (mayReload()) reload(); });
  }, 3000);
  /* Ask sw.js for the server's page this once. The kept one can still be the
     old one, and it stays for when there's no signal. */
  function newest() {
    if (!window.caches) return Promise.resolve();
    return ourStores().then(function (names) { return Promise.all(names.map(function (n) { return caches.open(n).then(function (s) { return s.put("/pulse/newest", new Response("")); }); })); }).catch(function () {});
  }

  /* ---------------------------------------------------------------- when Pulse itself breaks */
  var told = 0;
  function tell(kind, name, place) {            // the error's name and place only: a message can quote a line
    var at = /([\w.]+\.js)[^:]*:(\d+)(?::(\d+))?/.exec(place || "") || [];
    if (told++ < 3) fetch("/js-error", { method: "POST", keepalive: true, body: JSON.stringify({ kind: kind, path: "/pulse", message: (name || "Error") + " in " + (at[1] || "?"), line: +at[2] || 0, col: +at[3] || 0 }) }).catch(function () {});
  }
  addEventListener("error", function (e) { if (e.error) tell("error", e.error.name, e.filename + ":" + e.lineno + ":" + e.colno); });
  addEventListener("unhandledrejection", function (e) { tell("rejection", e.reason && e.reason.name, e.reason && String(e.reason.stack).split("\n").slice(1).join(" ")); });

  lookAround();
  if (navigator.storage && navigator.storage.persist && page.mine === "1") navigator.storage.persist().catch(function () {});
  /* So the Home Screen app opens without signal (sw.js). Only on James's own
     device: nothing is to stay on any other. */
  function keepPage() {
    if (page.mine !== "1" || page.offline !== "1" || !navigator.serviceWorker) return;
    navigator.serviceWorker.register("/pulse/sw.js", { scope: "/pulse" }).catch(function () {});       // no signal, or the browser won't
  }
  P.start = function () { cycle(); keepPage(); };
})(window.Pulse);
