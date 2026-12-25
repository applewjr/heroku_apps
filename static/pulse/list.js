"use strict";
/* Pulse: the list itself. Dates, the order of the lines, and what each change
   does. functions/pulse_ops.py and functions/pulse_days.py are the server's
   side of this file. Change one and change the other: tests/browser/
   test_pulse_page.py compares them. */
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
  P.partAt = function (day, hhmm) {
    var starts = P.dow(day) < 5 ? ["0600", "1500"] : ["1000", "1800"];
    return hhmm < starts[0] ? "m" : hhmm < starts[1] ? "d" : "e";
  };
  P.timeOf = function (text) { var m = /^\**(([01]\d|2[0-3])[0-5]\d)(-\d{4})? ?- /.exec(text); return m ? m[1] : ""; };

  /* ---------------------------------------------------------------- places and order */
  P.shownOn = function (day) { var t = P.today(); return day < t ? t : day; };      // unfinished lines show today
  function firstPos(day) { return day ? Math.round(ms(day) / DAY) * 1000000 + 500000 : 0; }
  function isIn(row, to) {
    if (row.place !== to.place) return false;
    if (to.place === "sub") return row.parent === to.parent;
    return to.place !== "day" || row.part === to.part && P.shownOn(row.day) === P.shownOn(to.day);
  }
  P.inOrder = function (a, b) { return a.pos - b.pos || (a.id < b.id ? -1 : 1); };
  /* The open lines in one place, in order. */
  P.linesIn = function (book, to) {
    var out = [];
    for (var id in book.rows) if (book.rows[id].state === "open" && isIn(book.rows[id], to)) out.push(book.rows[id]);
    return out.sort(P.inOrder);
  };
  P.placeOf = function (row) {
    return row.place === "sub" ? { place: "sub", parent: row.parent } : row.place === "day" ? { place: "day", day: row.day, part: row.part } : { place: "backlog" };
  };
  /* Where a line is now, as a change would say it: {to, after}. */
  P.where = function (book, row) {
    var to = P.placeOf(row), all = P.linesIn(book, to).filter(function (r) { return r === row || r.pos < row.pos || r.pos === row.pos && r.id < row.id; }), i = all.indexOf(row);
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
    if (day && row.place === "day" && P.shownOn(row.day) === P.shownOn(day)) day = row.day;    // only its order changed: still from Tuesday
    row.place = to.place; row.day = day; row.part = to.place === "day" ? to.part : null; row.parent = to.place === "sub" ? to.parent : null; row.pos = pos;
  }
  function open(book, row) { for (; row; row = row.parent && book.rows[row.parent]) row.state = "open"; }
  P.under = function (book, id) {               // the open lines under a line, at any depth
    var found = [], layer = {}; layer[id] = 1;
    for (var more = true; more;) {
      more = false; var deeper = {};
      for (var k in book.rows) { var r = book.rows[k]; if (r.state === "open" && r.parent && layer[r.parent]) { found.push(k); deeper[k] = 1; more = true; } }
      layer = deeper;
    }
    return found;
  };

  /* ---------------------------------------------------------------- one change */
  P.apply = function (book, op) {
    var row = book.rows[op.line], up;
    if (op.kind === "notes") { book.notes = { text: op.text, rev: book.notes.rev }; return; }
    if (op.kind === "uncheck" || op.kind === "restore") {
      op.closed.forEach(function (id) { var r = book.rows[id]; if (r && r.state === (op.kind === "uncheck" ? "done" : "gone")) open(book, r); });
      return;
    }
    if (op.kind === "add") {
      if (row) return;
      if (op.to.place === "sub") { up = book.rows[op.to.parent]; if (!up) return; open(book, up); }
      row = book.rows[op.line] = { id: op.line, parent: null, place: "", day: null, part: null, pos: 0, text: op.text, state: "open", text_rev: 0 };
      put(book, row, op.to, op.after); return;
    }
    if (!row) return;
    if (op.kind === "text") { if (row.text !== op.text) { row.text = op.text; open(book, row); } }
    else if (op.kind === "move") {
      if (op.to.place === "sub") {
        up = book.rows[op.to.parent]; if (!up || up.state !== "open") return;
        for (; up; up = up.parent && book.rows[up.parent]) if (up === row) return;
      }
      put(book, row, op.to, op.after);
    } else if (row.state === "open") {          // check, remove
      op.closed = [op.line].concat(P.under(book, op.line));
      op.closed.forEach(function (id) { book.rows[id].state = op.kind === "check" ? "done" : "gone"; });
    }
  };
})(window.Pulse);
