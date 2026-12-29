"use strict";
/* Pulse: the list itself. Dates, the order of the lines, what each change does,
   and what a new day does to the repeats. functions/pulse_ops.py and
   functions/pulse_days.py are the server's side of this file. Change one and
   change the other: tests/browser/test_pulse_page.py compares them. Only the
   server makes the lines of a repeat (functions/pulse_repeats.py), two weeks
   ahead. */
(function (P) {
  var STEP = 1024, DAY = 864e5;

  /* ---------------------------------------------------------------- days, as "2027-01-05" */
  function ms(day) { return Date.UTC(+day.slice(0, 4), +day.slice(5, 7) - 1, +day.slice(8, 10)); }
  P.plus = function (day, n) { return new Date(ms(day) + n * DAY).toISOString().slice(0, 10); };
  P.gap = function (a, b) { return Math.round((ms(b) - ms(a)) / DAY); };
  P.dow = function (day) { return (new Date(ms(day)).getUTCDay() + 6) % 7; };       // 0 is Monday

  /* Pacific time, wherever the device is, and a new day starts at 0300. */
  var pacific = new Intl.DateTimeFormat("en-CA", { timeZone: "America/Los_Angeles", hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
  var known = null, knownAt = 0;
  function wall() {
    if (known && Math.abs(P.now() - knownAt) < 500) return known;
    knownAt = P.now(); known = look(); return known;
  }
  function look() {
    var w = {}; pacific.formatToParts(new Date(P.now())).forEach(function (x) { w[x.type] = x.value; });
    var day = w.year + "-" + w.month + "-" + w.day, early = +w.hour < 3;
    // 0130 is still last night: 2530, later than anything that day.
    return { day: early ? P.plus(day, -1) : day, clock: (early ? +w.hour + 24 : w.hour) + w.minute };
  }
  P.today = function () { return wall().day; };
  P.clock = function () { return wall().clock; };

  P.PARTS = ["a", "m", "d", "e"];               // top of the day, morning, day, evening
  /* A time as Pulse's day counts it: 0030 is 2430, the end of the evening. */
  P.late = function (hhmm) { return hhmm && hhmm < "0300" ? +hhmm.slice(0, 2) + 24 + hhmm.slice(2) : hhmm; };
  /* When the morning and the day end, until James sets it in Settings (book.ends).
     The evening goes on until the new day. */
  P.ENDS = { week_m: "0600", week_d: "1500", weekend_m: "1000", weekend_d: "1800" };
  P.partAt = function (day, hhmm, ends) {
    var which = P.dow(day) < 5 ? "week" : "weekend"; hhmm = P.late(hhmm); ends = ends || P.ENDS;
    return hhmm < P.late(ends[which + "_m"]) ? "m" : hhmm < P.late(ends[which + "_d"]) ? "d" : "e";
  };
  var TIME = /^\**(([01]\d|2[0-3])[0-5]\d)(-\d{4})? ?- /;
  P.timeOf = function (text) { var m = TIME.exec(text); return m ? m[1] : ""; };
  P.plain = function (text) { return text.replace(TIME, ""); };

  /* ---------------------------------------------------------------- repeats: when one is due */
  P.newRule = function () { return { how: "week", slots: [], month_part: null, month_day: null, month_nth: null, month_wd: null, starts: null, ends: null, if_missed: "carry" }; };
  P.isMonthly = function (rule) { return /^(day|nth|last)$/.test(rule.how); };
  function inMonth(rule, day) {
    var d = +day.slice(8, 10), last = new Date(Date.UTC(+day.slice(0, 4), +day.slice(5, 7), 0)).getUTCDate();
    if (rule.how === "last") return d === last;
    if (rule.how === "day") return d === Math.min(rule.month_day, last);           // the 31st of a shorter month is its last day
    if (P.dow(day) !== rule.month_wd) return false;
    return rule.month_nth === -1 ? d + 7 > last : Math.ceil(d / 7) === rule.month_nth;
  }
  /* Every other week: the Monday of the first time it's due, on or after the start date. */
  function firstWeek(rule) {
    for (var n = 0; n < 7; n++) {
      var day = P.plus(rule.starts, n), w = P.dow(day);
      if (rule.slots.some(function (s) { return s[2].indexOf(w) >= 0; })) return P.plus(day, -w);
    }
    return P.plus(rule.starts, -P.dow(rule.starts));
  }
  /* Where a repeat lands on a day: [[slot, part, time], ...]. A slot's name is its part, and "e2" for a second one there. */
  P.slotsOn = function (rule, day) {
    if (rule.ends && day > rule.ends) return [];
    if (P.isMonthly(rule)) return inMonth(rule, day) ? [[rule.month_part, rule.month_part, ""]] : [];
    if (rule.how === "week2" && (day < rule.starts || Math.floor(P.gap(firstWeek(rule), day) / 7) % 2)) return [];
    var found = [], seen = {}, w = P.dow(day);
    rule.slots.forEach(function (s) {
      seen[s[0]] = (seen[s[0]] || 0) + 1;
      if (s[2].indexOf(w) >= 0) found.push([s[0] + (seen[s[0]] > 1 ? seen[s[0]] : ""), s[0], s[1]]);
    });
    return found;
  };
  /* The next days it's due, from today on. */
  P.coming = function (rule, most) {
    var out = [];
    for (var n = 0; n < 400 && out.length < most; n++) { var day = P.plus(P.today(), n); if (P.slotsOn(rule, day).length) out.push(day); }
    return out;
  };

  /* ---------------------------------------------------------------- places and order */
  P.shownOn = function (day) { var t = P.today(); return day < t ? t : day; };      // unfinished lines show today
  function firstPos(day) { return day ? Math.round(ms(day) / DAY) * 1000000 + 500000 : 0; }
  function isIn(row, to) {
    if (row.place !== to.place) return false;
    if (to.place === "sub") return row.parent === to.parent;
    return to.place !== "day" || !row.parent && row.part === to.part && P.shownOn(row.day) === P.shownOn(to.day);       // with a parent: a missed copy, folded
  }
  P.inOrder = function (a, b) { return a.pos - b.pos || (a.id < b.id ? -1 : 1); };
  /* The open lines in one place, in order. */
  P.linesIn = function (book, to) {
    var out = [];
    for (var id in book.rows) if (book.rows[id].state === "open" && isIn(book.rows[id], to)) out.push(book.rows[id]);
    return out.sort(P.inOrder);
  };
  P.placeOf = function (row) {
    return row.place === "sub" ? { place: "sub", parent: row.parent } : row.place === "day" ? { place: "day", day: row.day, part: row.part } : { place: row.place };
  };
  /* Where a line is now, as a change would say it: {to, after}. In Backlog also
     since when, which a line put next to it must not get. */
  P.where = function (book, row) {
    var to = P.placeOf(row); if (to.place === "backlog") to.day = row.day;
    var all = P.linesIn(book, to).filter(function (r) { return r === row || r.pos < row.pos || r.pos === row.pos && r.id < row.id; }), i = all.indexOf(row);
    var before = i < 0 ? all[all.length - 1] : all[i - 1];
    return { to: to, after: before ? before.id : null };
  };

  function put(book, row, to, after) {
    var there = P.linesIn(book, to).filter(function (r) { return r !== row; }), anchor = after && after !== row.id ? book.rows[after] : null;
    if (anchor && !isIn(anchor, to)) anchor = null;
    if (anchor && there.indexOf(anchor) < 0) { there.push(anchor); there.sort(P.inOrder); }
    var at = anchor ? there.indexOf(anchor) + 1 : 0, before = there[at - 1], behind = there[at], pos;
    if (!before) pos = behind ? behind.pos - STEP : firstPos(to.place === "day" ? to.day : null);
    else if (!behind) pos = before.pos + STEP;
    else if (behind.pos - before.pos > 1) pos = Math.floor((before.pos + behind.pos) / 2);
    else {                                      // no number left between them: push the next ones down
      pos = before.pos + STEP;
      for (var last = pos; at < there.length && there[at].pos <= last; at++) there[at].pos = last += STEP;
    }
    var day = to.place === "day" ? to.day : null;
    // Since when it waits there. Without a day only its order changed, or it's new there.
    if (to.place === "backlog") day = "day" in to ? to.day : row.place === "backlog" ? row.day : P.today();
    else if (day && row.place === "day" && P.shownOn(row.day) === P.shownOn(day)) day = row.day;    // only its order changed: still from Tuesday
    row.place = to.place; row.day = day; row.part = to.place === "day" ? to.part : null; row.parent = to.place === "sub" ? to.parent : null; row.pos = pos;
  }
  /* Open a line, and whatever it sits in. */
  function open(book, row) {
    if (row.state === "off") allBack(book, row);
    for (; row; row = row.parent && book.rows[row.parent]) {
      row.state = "open"; if (row.place === "day") row.parent = null;              // a missed copy: a line of its own, until tidy() folds it again
    }
  }
  P.reopen = open;
  /* A line of a calendar event's note. Any other calendar line is an event. */
  P.isNote = function (row) { return row.slot === "note"; };
  function allBack(book, row) { row.state = "open"; for (var id in book.rows) { var r = book.rows[id]; if (r.parent === row.id && r.state === "off") allBack(book, r); } }
  function isLive(row) { return row.state === "open" || row.state === "miss"; }
  /* The repeat in Settings that a line is, or is under. */
  P.template = function (book, row) {
    while (row && row.place === "sub") row = book.rows[row.parent];
    return row && row.place === "rule" ? row : null;
  };
  /* Undo gives a copy its old words back, and says it's untouched again. A
     calendar line's words are always Google's. */
  function asMade(book, row, text) { if (row.cal) return true; var like = row.series && book.rows[row.series]; return !!like && P.plain(like.text) === P.plain(text); }
  P.under = function (book, id) {               // the lines under a line that aren't closed, at any depth
    var found = [], layer = {}; layer[id] = 1;
    for (var more = true; more;) {
      more = false; var deeper = {};
      for (var k in book.rows) { var r = book.rows[k]; if (isLive(r) && r.parent && layer[r.parent]) { found.push(k); deeper[k] = 1; more = true; } }
      layer = deeper;
    }
    return found;
  };

  /* A calendar line, and every one like it, comes off the list for good. */
  function hide(book, op, row) {
    if (!row.cal) return;
    var key = row.series || row.id, ids = isLive(row) ? [row.id].concat(P.under(book, row.id)) : [];
    for (var id in book.rows) { var r = book.rows[id]; if (r.cal && isLive(r) && (r.series || r.id) === key) ids = ids.concat(id, P.under(book, id)); }
    op.closed = ids.filter(function (x, i) { return ids.indexOf(x) === i; });
    op.closed.forEach(function (x) { book.rows[x].state = "gone"; });
    book.hidden[key] = P.plain(row.text);
  }
  /* What a check or a remove closes: the line and all that's under it. What was
     put there on another device, and wasn't on the screen yet (op.seen), stays
     open with what it's under. */
  function closing(book, op) {
    var ids = [op.line].concat(P.under(book, op.line)), stays = {};
    if (op.seen && !P.template(book, book.rows[op.line])) ids.slice(1).forEach(function (id) {
      var r = book.rows[id]; if (op.seen.indexOf(id) >= 0 || !(r.own || r.cal && !P.isNote(r))) return;
      for (; r && !stays[r.id]; r = r.id === op.line ? null : book.rows[r.parent]) stays[r.id] = 1;
    });
    return ids.filter(function (id) { return !stays[id]; });
  }
  /* What a change closed, open again. */
  function reopenAll(book, ids, was) {
    ids.forEach(function (id) {
      var r = book.rows[id]; if (!r || r.state !== was) return;
      if (r.place === "day" && r.parent) r.state = "miss"; else open(book, r);     // it was folded, and so it is again
    });
  }

  /* ---------------------------------------------------------------- the tabs above Notes */
  /* book.tabs: [{id, name, gone}], in order. The first tab, the one with Backlog,
     is only in it when James named it, as "". Its notes are book.notes, and
     those of the others are in book.pads. */
  P.FIRST = "Notes + Backlog"; P.TAB_MAX = 40; P.TABS_MAX = 20;
  P.tabsOf = function (book) {                  // the ones that show
    var mine = book.tabs.filter(function (t) { return t.id && !t.gone; }), first = book.tabs.filter(function (t) { return !t.id; })[0];
    return [{ id: "", name: first ? first.name : P.FIRST }].concat(mine);
  };
  P.padOf = function (book, tab) { return tab ? book.pads[tab] || { text: "", rev: 0 } : book.notes; };
  function applyTab(book, op) {
    var tab = op.tab || "", old = book.tabs.filter(function (t) { return t.id === tab; })[0];
    if (op.kind === "tab") {
      var one = { id: tab, name: op.name };
      if (old) book.tabs = book.tabs.map(function (t) { return t === old ? one : t; }); else if (tab) book.tabs = book.tabs.concat(one); else book.tabs = [one].concat(book.tabs);
    } else if (old && tab) book.tabs = book.tabs.map(function (t) { return t === old ? Object.assign({ id: tab, name: t.name }, op.kind === "tab_gone" ? { gone: 1 } : {}) : t; });
  }

  /* ---------------------------------------------------------------- one change */
  P.apply = function (book, op) {
    var row = book.rows[op.line], up;
    if (op.kind === "notes") {
      if (!op.tab) { book.notes = { text: op.text, rev: book.notes.rev }; return; }
      applyTab(book, { kind: "tab_back", tab: op.tab });         // typed there on a device that didn't know it was taken off
      book.pads[op.tab] = { text: op.text, rev: P.padOf(book, op.tab).rev }; return;
    }
    if (/^tab/.test(op.kind)) { applyTab(book, op); return; }
    if (op.kind === "ends") { Object.assign(book.ends, op.set); return; }
    if (op.kind === "uncheck" || op.kind === "restore") { reopenAll(book, op.closed, op.kind === "uncheck" ? "done" : "gone"); return; }
    // Undo knows what hiding closed. From Settings only the server does.
    if (op.kind === "cal_show") { delete book.hidden[op.key]; reopenAll(book, op.closed || [], "gone"); return; }
    if (op.kind === "add") {
      if (row) return;
      if (op.to.place === "sub") { up = book.rows[op.to.parent]; if (!up) return; open(book, up); }
      row = book.rows[op.line] = { id: op.line, parent: null, place: "", day: null, part: null, pos: 0, text: op.text, state: "open", text_rev: 0, own: 1, series: null, series_day: null, slot: null, once: 0, cal: null, cal_day: null };
      put(book, row, op.to, op.after); return;
    }
    if (!row) return;
    if (op.kind === "text") {
      if (row.cal || row.text === op.text) return;
      row.text = op.text; row.own = op.own === 0 && asMade(book, row, op.text) ? 0 : 1; open(book, row);
    } else if (op.kind === "rule") applyRule(book, op, row);
    else if (op.kind === "cal_hide") hide(book, op, row);
    else if (op.kind === "move") {
      var place = op.to.place, was = [row.place, row.parent];
      if ((place === "rule" || row.place === "rule") && place !== row.place && place !== "sub" && row.place !== "sub") return;
      if (op.to.place === "sub") {
        up = book.rows[op.to.parent]; if (!up || up.state !== "open") return;
        for (; up; up = up.parent && book.rows[up.parent]) if (up === row) return;
      }
      put(book, row, op.to, op.after);
      if (row.state === "miss" || row.state === "off") open(book, row);
      if (place === "sub") open(book, book.rows[op.to.parent]);
      // A copy put in Backlog or under another line is James's from here on. A
      // line of an event's note stays wherever he puts it.
      if (row.series && (was[0] !== place || P.isNote(row) || place === "sub" && was[1] !== op.to.parent)) row.own = 1;
      if (op.own === 0 && asMade(book, row, row.text)) row.own = 0;
    } else if (isLive(row) && !(op.kind === "check" && P.template(book, row))) {       // check, remove
      op.closed = closing(book, op);
      op.closed.forEach(function (id) { book.rows[id].state = op.kind === "check" ? "done" : "gone"; });
    }
  };

  /* When a repeat is due (op.set). op.first: an ordinary line becomes its first
     copy, op.subs the ones under it, when it's due that day. op.apart: copies go
     back to being lines of James's own. */
  function applyRule(book, op, row) {
    if (row.place !== "rule") return;
    var rule = book.rules[op.line] = Object.assign(P.newRule(), book.rules[op.line], op.set, { id: op.line });
    (op.apart || []).forEach(function (id) {
      var r = book.rows[id]; if (!r || !r.series) return;
      r.own = 1; r.series = r.series_day = r.slot = null; if (isLive(r) || r.state === "off") open(book, r);
    });
    var top = op.first && book.rows[op.first]; if (!top || top.cal || top.place !== "day" || top.state !== "open") return;
    var day = P.shownOn(top.day), due = P.slotsOn(rule, day), at = due.filter(function (s) { return s[1] === top.part; })[0] || due[0], slot = at && at[0]; if (!slot) return;
    makeLike(top, row, day, slot);
    for (var id in op.subs || {}) { var line = book.rows[id], like = book.rows[op.subs[id]]; if (line && like && P.template(book, like) === row) makeLike(line, like, day, "-" + slot); }
  }
  function makeLike(line, like, day, slot) { line.own = P.plain(line.text) === P.plain(like.text) ? 0 : 1; line.series = like.id; line.series_day = day; line.slot = slot; }

  /* ---------------------------------------------------------------- the copies of one repeat, as days go by */
  /* The ones that weren't done fold under the newest that is due, and what was
     typed in or under them moves over to it first. newDay: the ones set to be
     let go when their day is over are, unless something was typed there. */
  P.tidy = function (book, newDay) {
    var today = P.today(), series = {}, kids = null, id, r;
    function below(row) {
      if (!kids) { kids = {}; for (var k in book.rows) { var x = book.rows[k]; if (x.state === "open" && x.parent) (kids[x.parent] = kids[x.parent] || []).push(x); } }
      return (kids[row.id] || []).slice().sort(P.inOrder);
    }
    function typed(row) { return !!row.own && !P.isNote(row) || below(row).some(typed); }
    function handOver(old, now) {
      below(old).forEach(function (kid) {
        if (!typed(kid)) return;
        var there = below(now), twin = kid.series && there.filter(function (x) { return x.series === kid.series && (P.isNote(kid) || !kid.own && !x.own); })[0];
        if (twin) { handOver(kid, twin); return; }
        kids[old.id] = kids[old.id].filter(function (x) { return x !== kid; }); (kids[now.id] = kids[now.id] || []).push(kid);
        kid.pos = there.length ? there[there.length - 1].pos + STEP : 0; kid.parent = now.id; kid.own = 1;
      });
    }
    for (id in book.rows) { r = book.rows[id]; if (r.state === "miss" && !(r.parent && book.rows[r.parent] && isLive(book.rows[r.parent]))) { r.state = "open"; r.parent = null; } }
    Object.keys(book.rows).filter(function (k) { return book.rows[k].state === "open"; }).forEach(function (k) {
      var row = book.rows[k]; if (row.place !== "day" || !row.series || row.own || row.day > today) return;
      if (newDay && row.once && row.day < today && !typed(row)) { P.under(book, k).concat(k).forEach(function (x) { book.rows[x].state = "gone"; }); }
      else if (row.series_day <= today) (series[row.series] = series[row.series] || []).push(row);
    });
    for (id in series) {
      var copies = series[id].sort(function (a, b) { return a.series_day < b.series_day ? -1 : a.series_day > b.series_day ? 1 : P.PARTS.indexOf(a.part) - P.PARTS.indexOf(b.part) || P.inOrder(a, b); });
      var newest = copies[copies.length - 1].series_day, first = copies.filter(function (x) { return x.series_day === newest; })[0];
      copies.forEach(function (x) { if (x.series_day < newest) { handOver(x, first); x.state = "miss"; x.parent = first.id; } });
    }
  };
})(window.Pulse);
