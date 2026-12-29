"use strict";
/* Pulse: the Settings page, and the two boxes that can cover the list: signing
   in again, and choosing a list when the server's is older. Loaded last, so it
   also starts the page. */
(function (P) {
  var DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], NAMES = { m: "morning", d: "day", e: "evening" }, FIRST = "2020-01-01", LAST = "2099-12-31";
  var el = P.el, btn = P.btn, file = null, putting = false, sure = false, over = null;
  function key(x, k) { x.dataset.key = k; return x; }
  function md(day) { return +day.slice(5, 7) + "/" + +day.slice(8, 10); }

  /* ---------------------------------------------------------------- repeats: a row for each, with the seven days across */
  function select(what, options, value, act) {
    var x = el("select"); x.setAttribute("aria-label", what); x.dataset.set = act;
    options.forEach(function (o) { var on = String(o[0]) === String(value); x.append(new Option(o[1], o[0], on, on)); }); return x;
  }
  function dateBox(what, value, act, title) {
    var x = el("input"); x.type = "date"; x.min = FIRST; x.max = LAST; x.setAttribute("aria-label", what); x.dataset.set = act; if (title) x.title = title;
    if (value) x.setAttribute("value", value); return x;
  }
  function cell(k, label, on) {                 // M, D and E: on is {m: true, ...}
    var c = key(el("span", "cell"), k); c.dataset.l = label;
    ["m", "d", "e"].forEach(function (p) {
      var b = btn(on[p] ? "on" : "", p.toUpperCase(), "slot", (label === "day" ? "That day's " : label + " ") + NAMES[p]);
      b.setAttribute("aria-pressed", !!on[p]); b.dataset.p = p; if (label !== "day") b.dataset.w = k; c.append(b);
    });
    return c;
  }
  function next(rule) {
    var days = P.coming(rule, rule.how === "week" ? 1 : 3).map(function (d) { return DAYS[P.dow(d)] + "\u00A0" + md(d); });
    if (days.length) return days.join(", ");
    if (rule.ends && rule.ends < P.today()) return "ended " + md(rule.ends);
    var on = rule.ends && P.coming(Object.assign({}, rule, { ends: null }), 1)[0];
    return on ? "ends " + md(rule.ends) + ", before its next day (" + md(on) + ")" : "no day picked";
  }
  var marked = "";                              // the repeat Settings was opened for, from a line's menu
  var ending = {};                              // repeats whose "until" box was asked for and is still empty
  function howOften(id, rule) {
    var c = key(el("div", "how"), "how"), days = [], n;
    c.append(select("How often", [["week", "every week"], ["week2", "every other week"], ["day", "monthly: day N"], ["nth", "monthly: Nth weekday"], ["last", "monthly: last day"]], rule.how, "how"));
    if (rule.how === "week2") c.append(el("span", "", "starting"), dateBox("Start date", rule.starts, "starts", "The first time it's due on or after this date counts. Then it skips a week each time"));
    if (rule.how === "day") {
      for (n = 1; n < 32; n++) days.push([n, n]);
      c.append(select("Day of the month", days, rule.month_day, "month_day")); if (rule.month_day > 28) c.append(el("span", "", "or the month's last day"));
    }
    if (rule.how === "nth") c.append(select("Which one", [[1, "1st"], [2, "2nd"], [3, "3rd"], [4, "4th"], [-1, "last"]], rule.month_nth, "month_nth"), select("Weekday", DAYS.map(function (d, i) { return [i, d]; }), rule.month_wd, "month_wd"));
    if (rule.ends || ending[id]) c.append(el("span", "", "until"), dateBox("Until", rule.ends, "ends", "The last day it can be due"), btn("lnk", "\u2715", "noend", "No end date"));
    else c.append(btn("lnk", "+ until", "until", "Give it an end date"));
    return c;
  }
  /* A time for each part it's in, once there's more than one: "0800 - pills" in
     the morning can be 2000 in the evening. */
  function times(rule, text) {
    var live = rule.slots.filter(function (s) { return s[2].length; }), own = P.timeOf(text);
    if (P.isMonthly(rule) || !live.some(function (s) { return s[1]; }) && !(own && live.length > 1)) return null;
    var c = key(el("div", "times"), "times");
    rule.slots.map(function (s, i) { return [P.PARTS.indexOf(s[0]), i]; }).sort().forEach(function (x) { one(rule.slots[x[1]], x[1]); });
    function one(s, i) {
      if (!s[2].length) return;
      var x = el("input"), l = el("label", "", s[0].toUpperCase() + " "); x.setAttribute("aria-label", "Time in the " + NAMES[s[0]] + (i ? " " + i : "")); x.dataset.set = "time"; x.dataset.i = i; x.maxLength = 5; x.inputMode = "numeric";
      x.placeholder = own || "none"; x.setAttribute("value", s[1]); l.append(x); c.append(l);
    }
    return c;
  }
  function drawRule(to, id, rule, what) {       // the same for a repeat and for one that's only being checked
    var r = key(el("div", id && id === marked ? "rule here" : "rule"), "r:" + id); if (id) r.dataset.rule = id; r.append(what);
    if (P.isMonthly(rule)) { var on = {}; on[rule.month_part] = true; var one = cell("month", "day", on); one.classList.add("month"); r.append(one); }
    else DAYS.forEach(function (name, w) {
      var on = {}; rule.slots.forEach(function (s) { if (s[2].indexOf(w) >= 0) on[s[0]] = true; }); r.append(cell(String(w), name, on));
    });
    if (id) {
      var miss = key(el("div", "miss"), "miss"); miss.append(select("If I miss it", [["carry", "carry it over"], ["drop", "let it go"]], rule.if_missed, "if_missed"));
      r.append(howOften(id, rule), miss, key(el("div", "next", next(rule)), "next"), key(btn("x", "\u2715", "norepeat", "Stop repeating"), "x"));
    } else r.querySelectorAll("button").forEach(function (b) { b.disabled = true; });
    to.append(r);
  }
  function heads(names) { var r = key(el("div", "rule head"), "head"); names.forEach(function (t, i) { r.append(key(el("span", i && i < 8 ? "c" : "", t), i)); }); return r; }
  function drawRepeats(set) {
    var S = P.book(), all = P.lines().rule, t = key(el("div", "rules"), "rules");
    set.append(key(el("p", "", all.length ? "One row for each line that repeats. M, D and E put it in that day's morning, day or evening. Your days change as you click, except what you typed in, moved or checked off." : "Nothing repeats yet. Add a line here, use \u22EF on any line of the list, or paste your template below."), "p"));
    if (all.length) t.append(heads(["Line"].concat(DAYS, ["How often", "If I miss it", "Next", ""])));
    all.forEach(function (l) {
      var rule = S.rules[l.id] || P.newRule(), what = key(el("div", "what"), "what"), when = times(rule, l.text); P.drawRepeat(what, l); if (when) what.append(when);
      drawRule(t, l.id, rule, what);
    });
    if (all.length) set.append(t);
    set.append(key(btn("btn", "+ Add a repeat", "addrepeat"), "add"));
  }
  /* Changing how often keeps as much as it can of when it was due. */
  function newHow(rule, how) {
    var live = rule.slots.filter(function (s) { return s[2].length; })[0], due = P.coming(rule, 1)[0] || P.today(), set = { how: how }, month = how !== "week" && how !== "week2";
    if (how === "week2") set.starts = rule.starts || due;
    if (month && !rule.month_part) set.month_part = live ? live[0] : "m";
    if (how === "day" && !rule.month_day) set.month_day = +due.slice(8, 10);
    if (how === "nth" && !rule.month_nth) { var nth = Math.ceil(+due.slice(8, 10) / 7); set.month_nth = nth > 4 ? -1 : nth; set.month_wd = P.dow(due); }
    return set;
  }
  function ruleOf(x) { var id = x.closest("[data-rule]").dataset.rule; return { id: id, rule: P.book().rules[id] || P.newRule() }; }
  function copied(slots) { return slots.map(function (s) { return [s[0], s[1], s[2].slice()]; }); }
  /* The time typed in a box, or null when it isn't one: the box has its old one back then. */
  function timeIn(x, blank) {
    var v = x.value.replace(":", "").trim(); if (/^\d{3}$/.test(v)) v = "0" + v;
    if (v ? /^([01]\d|2[0-3])[0-5]\d$/.test(v) : blank) return x.value = v;
    x.value = x.getAttribute("value"); P.toast("A time is four digits, like 0800"); return null;
  }
  function setTo(x) {                           // a list or box in a row was changed
    var r = ruleOf(x), name = x.dataset.set, set = {}, v = x.value;
    if (name === "how") set = newHow(r.rule, v);
    else if (name === "time") {
      if ((v = timeIn(x, true)) === null) return;
      set.slots = copied(r.rule.slots); set.slots[+x.dataset.i][1] = v === P.timeOf(P.book().rows[r.id].text) ? "" : v;
    } else if (x.type === "date") { if (v < FIRST || v > LAST) return; set[name] = v; delete ending[r.id]; }
    else set[name] = name === "if_missed" ? v : +v;
    // Between the month, the day and the year Chrome says that no box has the focus.
    if (x.tagName === "INPUT") P.using = x;
    try { P.setRule(r.id, set); } finally { P.using = null; }
  }

  /* ---------------------------------------------------------------- the 7-day template from the Doc, turned into repeats */
  var found = null;                             // {rows: [{text, subs, slots}], here: how many were there, left: [words]}, while it is being checked
  var DAY = /^[^a-z]*(mon|tue|wed|thu|fri|sat|sun)(s|r|rs|day|sday|nesday|rsday|urday)?[^a-z]*$/i, PART = /^(morning|morn|work|day|evening|eve)$/i;
  function dayOf(text) { var m = DAY.exec(P.plain(text)); return m ? ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].indexOf(m[1].toLowerCase()) : -1; }
  function partOf(text) { var m = PART.exec(P.plain(text).replace(/[*:\s]+$|^[*\s]+/g, "")); return m ? { mor: "m", wor: "d", day: "d", eve: "e" }[m[1].slice(0, 3).toLowerCase()] : ""; }
  function range(text) { var head = text.slice(0, text.length - P.plain(text).length); return /-\d{4}/.test(head) ? head : ""; }
  /* Two lines are the same repeat when the words and everything under them are.
     The time may differ, and so may the same time on the lines under it. */
  function same(n) {
    var time = range(n[0]) ? "" : P.timeOf(n[0]);
    function under(k) { return [time && !range(k[0]) && P.timeOf(k[0]) === time ? "~" + P.plain(k[0]) : k[0], k[1].map(under)]; }
    return JSON.stringify([range(n[0]), P.plain(n[0]), n[1].map(under)]);
  }
  function readTemplate(tree) {
    var rows = [], seen = {}, left = [], lists = [];
    function has(n) { return dayOf(n[0]) >= 0 || n[1].some(has); }
    function aDay(w, nodes) {
      var list = { m: [], d: [], e: [] }, times = {};
      function take(n, p) {
        var k = same(n), time = range(n[0]) ? "" : P.timeOf(n[0]), at = p + time + k, row = seen[k]; if (!row) rows.push(row = seen[k] = { at: rows.length, spots: [], after: [] });
        times[at] = (times[at] || 0) + 1; row.spots.push({ w: w, p: p, time: time, n: times[at], line: n }); list[p].push(row);
      }
      nodes.forEach(function (n) { var p = partOf(n[0]); if (p) n[1].forEach(function (x) { take(x, p); }); else take(n, "m"); });
      lists.push(list.m, list.d, list.e);
    }
    (function look(nodes) { nodes.forEach(function (n) { var w = dayOf(n[0]); if (w >= 0) aDay(w, n[1]); else if (n[1].some(has)) look(n[1]); else left.push(n[0]); }); })(tree);
    rows.forEach(function (row) {
      var first = row.spots.filter(function (s) { return !s.time; })[0] || row.spots[0], slots = {}; row.text = first.line[0]; row.subs = first.line[1];
      row.spots.forEach(function (s) { var k = s.p + s.time + "/" + s.n, slot = slots[k] = slots[k] || [s.p, s.time === first.time ? "" : s.time, []]; if (slot[2].indexOf(s.w) < 0) slot[2].push(s.w); });
      row.slots = Object.keys(slots).map(function (k) { slots[k][2].sort(); return slots[k]; });
    });
    return { rows: inOrder(rows, lists), left: left };
  }
  /* One order that fits every day: a row goes after everything that stands
     above it on any day. Where two days disagree, the earlier one wins. */
  function inOrder(rows, lists) {
    function comes(a, b, been) { return a === b || a.after.some(function (x) { if (been[x.at]) return false; been[x.at] = 1; return comes(x, b, been); }); }      // b is somewhere above a
    lists.forEach(function (list) { list.forEach(function (row, i) { for (var j = i - 1; j >= 0; j--) if (row.after.indexOf(list[j]) < 0 && !comes(list[j], row, {})) row.after.push(list[j]); }); });
    var out = [], done = {};
    while (out.length < rows.length) {
      var row = rows.filter(function (r) { return !done[r.at] && r.after.every(function (x) { return done[x.at]; }); })[0]; done[row.at] = 1; out.push(row);
    }
    return out;
  }
  /* What a line of the repeat says in a slot with a time of its own. */
  function words(text, top, time) { var was = P.timeOf(top); return !time ? text : !was ? (text === top ? time + " - " + text : text) : P.timeOf(text) === was ? text.replace(was, time) : text; }
  /* Lines James typed by hand that say the same on a day it's due: they become
     the repeat's, or everything would be there twice. */
  function twins(row, used) {
    var rule = Object.assign(P.newRule(), { slots: row.slots }), out = [];
    for (var n = 0; n < 14; n++) {
      var day = P.plus(P.today(), n);
      P.slotsOn(rule, day).forEach(function (s) {
        var text = words(row.text, row.text, s[2]), all = []; [s[1]].concat(P.PARTS).forEach(function (p) { all = all.concat(P.linesIn(P.book(), { place: "day", day: day, part: p })); });
        var line = all.filter(function (l) { return !l.series && !l.cal && !used[l.id] && l.text === text; })[0]; if (line) { used[line.id] = 1; out.push([line.id, s[2]]); }
      });
    }
    return out;
  }
  function pairs(line, subs, top, time, into) {
    var there = P.kids(line);
    subs.forEach(function (sub) { var l = there.filter(function (x) { return !x.series && !x.cal && !into[x.id] && x.text === words(sub.text, top, time); })[0]; if (l) { into[l.id] = sub.id; pairs(l.id, sub.subs, top, time, into); } });
    return into;
  }
  function saveTemplate() {
    var rows = found.rows, used = {}, theirs = rows.map(function (row) { return twins(row, used); }); found = null; P.endEdit();
    P.act(function () {
      rows.forEach(function (row, i) {
        var made = P.addRepeat(row.text, row.subs), set = { how: "week", slots: row.slots }; if (!theirs[i].length) P.op({ kind: "rule", line: made.id, set: set });
        theirs[i].forEach(function (x, n) { P.op({ kind: "rule", line: made.id, set: n ? {} : set, first: x[0], subs: pairs(x[0], made.subs, row.text, x[1], {}) }); });
      });
    });
    P.draw(); P.toast(rows.length + " repeats added. The coming days are filled in", true);
  }
  function many(n, what) { return n + " " + what + (n === 1 ? "" : "s"); }
  function drawFound(set) {
    var t = key(el("div", "rules found"), "found"), used = {}, twin = 0; t.append(heads(["Line"].concat(DAYS))); found.rows.forEach(function (row) { twin += twins(row, used).length; });
    set.append(key(el("p", "", (found.rows.length ? "Your template makes " + many(found.rows.length, "repeat") + ". Nothing is saved yet: check them, then add them. Anything can be changed after." : "Everything in it repeats already.") +
      (found.here && found.rows.length ? " The ones that repeat already (" + found.here + ") stay as they are." : "") +
      (twin ? " " + many(twin, "line") + " on your days already " + (twin === 1 ? "says" : "say") + " the same and " + (twin === 1 ? "becomes" : "become") + " the repeat's, so nothing shows twice." : "")), "p"));
    if (found.left.length) set.append(key(el("p", "", "Left out, because they aren't under a day: " + found.left.join(" / ")), "left"));
    var bar = key(row(), "bar"); if (found.rows.length) bar.append(btn("btn on", "Add " + many(found.rows.length, "repeat"), "savetemplate")); bar.append(btn("btn", "Cancel", "notemplate")); set.append(bar);
    found.rows.forEach(function (row, i) {
      var what = key(el("div", "what"), "what"), rule = Object.assign(P.newRule(), { slots: row.slots });
      (function lines(n, d) { var x = key(el("div", d ? "sub" : ""), what.childNodes.length); x.style.setProperty("--d", d); P.format(x, n[0]); what.append(x); n[1].forEach(function (k) { lines(k, d + 1); }); })([row.text, row.subs], 0);
      var at = row.slots.filter(function (s) { return s[1]; }); if (at.length) what.append(el("div", "times", at.map(function (s) { return s[1] + " in the " + NAMES[s[0]]; }).join(", ")));
      drawRule(t, "", rule, what); t.lastChild.dataset.key = i;
    });
    if (found.rows.length) set.append(t);
  }
  document.addEventListener("paste", function (e) {
    if (e.target.id !== "template") return; e.preventDefault();
    var tree = P.pasted(e.clipboardData), got = tree && readTemplate(tree), have = {}; if (!got || !got.rows.length) { P.toast("No days in that. It needs a heading for each day, like Mon, with the lines under it"); return; }
    P.lines().rule.forEach(function (l) { have[same(P.treeOf(l.id))] = 1; });
    var fresh = got.rows.filter(function (row) { return !have[same([row.text, row.subs])]; });
    found = { rows: fresh, here: got.rows.length - fresh.length, left: got.left }; e.target.blur(); P.draw(); document.querySelector(".set").scrollTop = 0;
  });

  /* ---------------------------------------------------------------- checked off and deleted lately, and earlier Notes */
  var checked = null, most = 12;                // null: not here yet, "": no answer
  var versions = null, reading = null;          // Notes as they were, the same way, and the one that's open: {rev, text}
  P.openSettings = async function (rule) {
    checked = found = calendar = versions = reading = null; most = 12; sure = false; ending = {}; marked = rule || "";
    P.call("/pulse/calendar").then(function (a) { calendar = a.status === 200 ? a.json : ""; P.draw(); });
    P.call("/pulse/notes").then(function (a) { versions = a.status === 200 ? a.json.versions : ""; P.draw(); });
    var answer = await P.call("/pulse/checked"); checked = answer.status === 200 ? answer.json.lines : ""; P.draw();
  };
  function stamp(at) { return new Date(at).toLocaleString("en-US", { timeZone: "America/Los_Angeles", weekday: "short", month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).replace(/,/g, ""); }
  function noneOf(some) { return some ? "Nothing yet." : some === null ? "Loading" : "The server didn't answer. Open Settings again to try once more."; }
  function drawChecked() {
    var b = key(el("div", "opt panel checked"), "checked"); b.append(el("b", "", "Checked off and deleted lately"));
    if (!checked || !checked.length) { b.append(el("span", "", noneOf(checked))); return b; }
    checked.slice(0, most).forEach(function (x) {
      var one = el("div", "one"), text = el("span", "words"); P.format(text, x.text, x.cal); if (x.under) { var up = el("span", "kids", "under "); P.format(up, x.under, x.under_cal); text.append(up); }
      if (x.kind === "remove") text.append(el("span", "tag", x.repeat ? "stopped repeating" : "deleted"));
      var back = btn("btn", "Put back", "putback"); back.value = x.op;
      one.append(el("span", "at", stamp(x.at)), text, back); b.append(one);
    });
    if (checked.length > most) b.append(btn("lnk", "show " + (checked.length - most) + " more", "morechecked"));
    return b;
  }

  function drawVersions() {
    var b = key(el("div", "opt panel versions"), "versions"); b.append(el("b", "", "Earlier Notes"));
    if (!versions || !versions.length) { b.append(el("span", "", noneOf(versions))); return b; }
    b.append(el("span", "", "Notes as they were before each time you typed there, up to 90 days back. Open one to read it or copy from it."));
    var all = el("div", "sizes"); b.append(all);
    versions.forEach(function (v) { var on = reading && reading.rev === v.rev, x = btn("btn" + (on ? " on" : ""), (v.tab ? v.tab + ": " : "") + stamp(v.at) + ", " + many(v.lines, "line"), "readnotes"); x.value = v.rev; x.setAttribute("aria-expanded", !!on); all.append(x); });
    if (reading) b.append(el("div", "old", reading.text === null ? "Loading" : reading.text), row(btn("btn", "Copy all of it", "copynotes")));
    return b;
  }

  /* ---------------------------------------------------------------- Google Calendar */
  var calendar = null;                          // what /pulse/calendar said; null: not here yet, "": no answer
  function drawCalendar() {
    var hidden = P.book().hidden || {}, keys = Object.keys(hidden), set = calendar && calendar.set_up;
    if (!set && !keys.length) return null;
    var b = key(el("div", "opt panel calendar"), "calendar"); b.append(el("b", "", "Google Calendar"));
    if (set) {
      b.append(el("span", "", "View only. " + (calendar.read_at ? "Last read " + when(calendar.read_at) + "." : "Not read yet.")));
      if (calendar.problem) b.append(el("span", "bad", calendar.problem));
      calendar.calendars.forEach(function (c) { if (c.problem) b.append(el("span", "bad", c.name + ": " + c.problem)); });
    }
    if (keys.length) b.append(el("span", "", "Hidden from Pulse:"));
    keys.sort(function (a, c) { return hidden[a].localeCompare(hidden[c]); }).forEach(function (k) {
      var one = el("div", "one"), words = el("span", "words"), show = btn("btn", "Show again", "calshow");
      P.format(words, hidden[k], true); show.value = k; one.append(words, show); b.append(one);
    });
    return b;
  }

  /* ---------------------------------------------------------------- when the parts of a day end */
  var WEEK = [["week", "Mon to Fri", { m: "MORN", d: "WORK" }], ["weekend", "Sat and Sun", { m: "MORN", d: "DAY" }]];
  function drawEnds() {
    var b = key(el("div", "opt panel ends"), "ends"), ends = P.book().ends;
    b.append(el("b", "", "Parts of the day"), el("span", "", "When each one ends. EVE goes on until 0300."));
    WEEK.forEach(function (w) {
      var one = el("div", "one"); one.append(el("span", "", w[1])); b.append(one);
      ["m", "d"].forEach(function (p) {
        var x = el("input"), l = el("label", "", w[2][p] + " ends "); x.dataset.end = w[0] + "_" + p; x.maxLength = 5; x.inputMode = "numeric";
        x.setAttribute("aria-label", w[1] + ", " + w[2][p] + " ends"); x.setAttribute("value", ends[x.dataset.end]); l.append(x); one.append(l);
      });
    });
    return b;
  }
  function setEnd(x) {
    var name = x.dataset.end, was = P.book().ends, to = timeIn(x); if (to === null || to === was[name]) return;
    var w = WEEK[+/^weekend/.test(name)], ends = Object.assign({}, was), at = function (p) { return P.late(ends[w[0] + "_" + p]); }; ends[name] = to;
    if (!("0300" < at("m") && at("m") < at("d"))) { x.value = was[name]; P.toast("MORN has to end after 0300, and before " + w[2].d + " does"); return; }
    x.setAttribute("value", to);                // so draw() leaves the box alone, and Tab gets to the next one
    var n = P.setEnd(name, to); P.toast(w[1] + ": " + w[2][name.slice(-1)] + " ends at " + to + (n ? ". " + many(n, "line") + " with a time went along" : ""), true);
  }

  /* ---------------------------------------------------------------- keyboard shortcuts */
  /* What view.js does with each key: change one and change it here. */
  var KEYS = [
    ["Anywhere, when not typing", [["N", "Add a line"], ["/", "Search lines and Notes"], ["Ctrl+Z", "Undo"]]],
    ["In a line", [["Enter", "New line below. At the start: above"], ["Ctrl+Enter", "Check off"], ["Tab, Shift+Tab", "Indent, outdent"],
      ["Alt+Up, Alt+Down", "Move the line"], ["Up, Down", "The line above or below"], ["Shift+Up, Shift+Down", "Pick several lines"],
      ["Backspace at the start", "Join the line above"], ["Ctrl+B", "Bold what's selected"], ["Ctrl+Z", "Undo typing, then the last step"], ["Esc", "Done typing"]]],
    ["With lines picked (Shift+click)", [["Ctrl+Enter", "Check them off"], ["Delete", "Delete them"], ["Tab, Shift+Tab", "Indent, outdent"],
      ["Alt+Up, Alt+Down", "Move them"], ["Ctrl+C", "Copy them"], ["Esc", "Pick none"]]],
    ["In Notes", [["Tab, Shift+Tab", "Indent, outdent"], ["- then Space", "Start a bullet"], ["Esc", "Done typing"]]]
  ];
  function drawKeys() {
    var b = key(el("div", "opt panel keyhelp"), "keyhelp"), all = el("div", "groups"); b.append(el("b", "", "Keyboard shortcuts"), all);
    KEYS.forEach(function (group) {
      var g = el("div"); g.append(el("i", "", group[0])); all.append(g);
      group[1].forEach(function (k) { var one = el("div", "one"); one.append(el("kbd", "", k[0]), el("span", "", k[1])); g.append(one); });
    });
    return b;
  }

  /* ---------------------------------------------------------------- the rest of the page */

  /* Each has a key of its own, so one that changes leaves the others as they
     are: a file being picked, or a caret in the template, would be lost. */
  function box(title, text) { var b = key(el("div", "opt panel"), title); b.append(el("b", "", title), el("span", "", text)); for (var i = 2; i < arguments.length; i++) if (arguments[i]) b.append(arguments[i]); return b; }
  function row() { var r = el("div", "sizes"); r.append.apply(r, arguments); return r; }
  function choice(act, value, now) { var b = btn("btn" + (value === now ? " on" : ""), value, act); b.value = value; return b; }

  P.drawSettings = function () {
    var set = key(el("div", "set"), "set"), all = key(el("div", "others"), "others"), root = document.documentElement.dataset, input = null, ask = null, paper = el("textarea");
    set.append(key(el("h2", "", found ? "Check your template" : "Repeats"), "h"));
    if (found) { drawFound(set); return set; }
    drawRepeats(set);
    paper.id = "template"; paper.rows = 2; paper.placeholder = "Paste here"; paper.setAttribute("aria-label", "Paste my template");
    if (file) { ask = row(btn("btn", "Put this list back", "restore"), btn("btn", "Cancel", "restorenot")); ask.childNodes.forEach(function (b) { b.disabled = putting; }); }
    else { input = el("input"); input.type = "file"; input.accept = ".json,.zip,application/json,application/zip"; input.id = "restorefile"; input.setAttribute("aria-label", "A file from Download everything"); }
    all.append(
      box("Paste my template", "Copy the 7 days in the Google Doc and paste them here. The same line on several days becomes one repeat. You check them before anything is saved.", paper),
      drawChecked(), drawVersions(), drawEnds(),
      box("Text size", "On this device.", row(choice("size", "small", root.size), choice("size", "normal", root.size), choice("size", "large", root.size))),
      box("Colors", "On this device.", row(choice("theme", "dark", root.theme), choice("theme", "light", root.theme))),
      box("Download everything", "One file with every line and Notes, which you can put back later.", row(btn("btn", "Download", "download"))),
      box("Put a list back", file ? "From " + when(file.saved_at) + ": " + file.lines.length + " lines. It takes the place of the list you have now, on every device. The list you have now is downloaded first." : "From a file you downloaded here, or the one in the morning email.", input || ask),
      box("Sign out", root.mine === "1" ? "This is your device: it stays signed in for 60 days after you last used it." : "This isn't marked as your device: nothing stays on it once this tab is closed.",
        row(btn("btn", "Sign out here", "signout"), btn("btn" + (sure ? " on" : ""), sure ? "Yes, sign out every device" : "Sign out everywhere", "signoutall")), sure ? el("span", "", "Each device forgets its copy of the list the next time it has signal.") : null),
      drawKeys());
    var google = drawCalendar(); if (google) all.insertBefore(google, all.children[3]);    // under Earlier Notes
    set.append(key(el("h2", "", "Settings"), "h2"), all); return set;
  };
  function when(iso) { var d = new Date(iso); return isNaN(d) ? "an unknown date" : d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" }); }

  function save(name, data) {                   // hand the browser a file
    var a = el("a"); a.download = name; a.href = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: "application/json" }));
    document.body.append(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(a.href); }, 60000);
  }
  function download() { var a = el("a"); a.href = "/pulse/download"; a.download = ""; document.body.append(a); a.click(); a.remove(); }
  /* What isn't on the server yet wouldn't be in a download, and would be done
     again on a list that was put back. */
  function unsaved() { P.settle(); var some = P.waiting().length > 0; if (some) P.toast("Some changes aren't saved yet. Wait for Saved first."); return some; }
  function mayLeave() {
    if (unsaved()) return false;
    if (P.draft()) { P.quickAdd(); P.toast("There are words in the add box. Add them or clear the box first."); return false; }
    if (P.refused().length) { P.toast("Some words weren't saved. Copy or close them first, under Not saved on the list."); return false; }
    return true;
  }
  function stuck(b, ok) { if (!ok) { b.disabled = false; P.toast("The server didn't answer. Try again."); } }

  Object.assign(P.acts, {
    slot: function (b) {
      var r = ruleOf(b), p = b.dataset.p, w = +b.dataset.w; if (P.isMonthly(r.rule)) { P.setRule(r.id, { month_part: p }); return; }
      var slots = copied(r.rule.slots), here = slots.filter(function (s) { return s[0] === p; }), on = here.some(function (s) { return s[2].indexOf(w) >= 0; });
      if (on) here.forEach(function (s) { s[2] = s[2].filter(function (x) { return x !== w; }); }); else if (here.length) here[0][2].push(w); else slots.push([p, "", [w]]);
      P.setRule(r.id, { slots: slots });
    },
    until: function (b) { var id = ruleOf(b).id; ending[id] = 1; P.draw(); var x = document.querySelector('[data-rule="' + id + '"] [data-set=ends]'); if (x) x.focus(); },
    noend: function (b) { var r = ruleOf(b); delete ending[r.id]; document.activeElement.blur(); if (r.rule.ends) P.setRule(r.id, { ends: null }); else P.draw(); },
    norepeat: function (b) { P.removeRepeat(ruleOf(b).id); },
    addrepeat: function () { P.newRepeat(); },
    savetemplate: saveTemplate,
    notemplate: function () { found = null; P.draw(); },
    morechecked: function () { most = 1000; P.draw(); },
    putback: function (b) {
      var x = checked.filter(function (c) { return c.op === b.value; })[0]; checked = checked.filter(function (c) { return c !== x; });
      P.act(function () { P.op({ kind: x.kind === "remove" ? "restore" : "uncheck", undoes: x.op, closed: x.closed }); }); P.draw(); P.toast(x.repeat ? "It repeats again" : "It's back on the list", true);
    },
    readnotes: async function (b) {
      var rev = +b.value, mine; if (reading && reading.rev === rev) { reading = null; P.draw(); return; }
      reading = mine = { rev: rev, text: null }; P.draw();
      var answer = await P.call("/pulse/notes?before=" + rev); if (reading !== mine) return;
      if (answer.status === 200) mine.text = answer.json.text; else { reading = null; P.toast("The server didn't answer. Try again."); }
      P.draw();
    },
    copynotes: function (b) { if (reading && reading.text !== null) P.copy(reading.text, b); },
    calshow: function (b) { P.act(function () { P.op({ kind: "cal_show", key: b.value }); }); P.draw(); P.toast("Shown again"); },
    size: function (b) { document.documentElement.dataset.size = b.value; P.write("size", b.value); P.draw(); },
    theme: function (b) { P.setTheme(b.value); P.draw(); },
    download: function () { if (!unsaved()) download(); },
    signout: function (b) {
      if (!mayLeave()) return;
      b.disabled = true; P.signOut(false).then(function (ok) { stuck(b, ok); });
    },
    signoutall: function (b) {
      if (!mayLeave()) return;
      if (!sure) { sure = true; P.draw(); return; }
      b.disabled = true; P.signOut(true).then(function (ok) { stuck(b, ok); });
    },
    restore: async function () {
      if (putting || unsaved()) return;
      var picked = file; putting = true; P.draw();
      try {
        var now = await P.call("/pulse/download");
        if (now.status !== 200) { P.toast("The server didn't answer. Try again."); return; }
        if (unsaved()) return;                  // typed since, so that download may not have it
        if (P.base().rev > now.json.rev) { P.toast("The list changed just now. Try again."); return; }
        save("pulse-before-restore.json", now.json);
        var why = await P.restore(picked); file = null; P.toast(why || "The list is back");
      } finally { putting = false; P.draw(); }
    },
    restorenot: function () { file = null; P.draw(); }
  });
  /* What's in a file James picked. The morning email's is a zip with one file in
     it: the list at a zip's end says where that one starts and how long it is. */
  async function textOf(picked) {
    var all = await picked.arrayBuffer(), v = new DataView(all); if (all.byteLength < 22 || v.getUint32(0) !== 0x504B0304) return picked.text();
    var end = all.byteLength - 22; while (v.getUint32(end) !== 0x504B0506) end--;
    var list = v.getUint32(end + 16, true), at = v.getUint32(list + 42, true), from = at + 30 + v.getUint16(at + 26, true) + v.getUint16(at + 28, true);
    return new Response(new Blob([all.slice(from, from + v.getUint32(list + 20, true))]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).text();
  }
  document.addEventListener("change", async function (e) {
    if (e.target.dataset.set) { setTo(e.target); return; }
    if (e.target.dataset.end) { setEnd(e.target); return; }
    if (e.target.id !== "restorefile" || !e.target.files.length) return;
    try { file = JSON.parse(await textOf(e.target.files[0])); } catch (x) { file = null; }
    e.target.value = "";                        // so the same one can be picked again
    if (!file || !file.pulse || !Array.isArray(file.lines)) { file = null; P.toast("That isn't a file from Pulse"); }
    P.draw();
  });

  /* ---------------------------------------------------------------- over the list */
  P.drawOver = function () {
    var want = P.signedOut ? "signin" : P.behind ? "behind" : ""; if (over === want || !want && !over) return;
    var old = document.getElementById("over"); if (old) old.remove(); over = want; if (!want) return;
    var o = el("div", "over"), b = el("form", "panel"); o.id = "over"; o.append(b); document.body.append(o);
    if (want === "signin") {
      b.append(el("b", "", "Sign in again"), el("span", "", P.erased ? "Pulse was signed out on this device." : "Your list is still here, and so is what you typed."));
      P.signInForm(b, document.documentElement.dataset.mine === "1");
      return;
    }
    var n = Object.keys(P.base().lines).filter(function (id) { return P.base().lines[id].state === "open"; }).length;
    b.append(el("b", "", "Which list do you want to keep?"), el("span", "", "The server's list is older than the one on this device, as if a backup was put back. This device has " + n + " lines, the server " + P.behind.open + "."));
    function pick(name, fn) { var x = el("button", "btn", name); x.type = "button"; x.onclick = fn; return x; }
    b.append(row(pick("This device's list", async function () { var why = await P.restore(P.ownCopy()); if (why) P.toast(why); }),
      pick("The server's list", async function () { save("pulse-this-device.json", P.ownCopy(true)); var why = await P.useServers(); if (why) P.toast(why); })),
      el("span", "", "If you pick the server's, this device's list is downloaded as a file first."));
  };
  P.begin();
})(window.Pulse);
