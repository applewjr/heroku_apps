"use strict";
/* Pulse: drawing the list, and typing in it.

   Everything James does goes through op(): the change is put on the waiting
   list (sync.js), done on the page's copy (list.js), and what takes it back is
   remembered for Undo. draw() then builds the page anew and patch() moves only
   what differs into the real one, so the line being typed in is never touched. */
(function (P) {
  var DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"], NAMES = { m: "MORN", d: "DAY", e: "EVE" };
  var MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], calm = matchMedia("(prefers-reduced-motion: reduce)");
  var LONG_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"], LONG_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];
  var small = matchMedia("(max-width: 700px)"), $ = function (id) { return document.getElementById(id); }, root = $("root");
  var S = { rows: {}, notes: { text: "", rev: 0 }, tabs: [], pads: {} };     // the list as shown: P.replay(), and a new line not typed in yet
  var view = "week", hist = [], today = P.today();
  P.grace = 3000;                               // a checked line and its message stay this long after the last check
  P.stay = 6000;                                // any other message with Undo
  var touch = matchMedia("(pointer: coarse)").matches;

  function el(tag, cls, text) { var x = document.createElement(tag); if (cls) x.className = cls; if (text != null) x.textContent = text; return x; }
  function btn(cls, text, act, title) { var b = el("button", cls, text); b.type = "button"; b.dataset.act = act; if (title) { b.title = title; b.setAttribute("aria-label", title); } return b; }
  function key(x, k) { x.dataset.key = k; return x; }
  function nice(day) { return DAYS[P.dow(day)] + " " + +day.slice(8, 10); }
  function md(day) { return +day.slice(5, 7) + "/" + +day.slice(8, 10); }
  /* The days that show: today and the seven after it, so next week's same day is in view. */
  function week() { return [0, 1, 2, 3, 4, 5, 6, 7].map(function (n) { return P.plus(today, n); }); }
  P.el = el; P.btn = btn;

  /* ---------------------------------------------------------------- changes, and taking them back */
  var group = null;
  function refresh() {
    S = P.replay();
    if (noting && noting.tab && !hasTab(noting.tab)) { P.apply(S, { kind: "tab_back", tab: noting.tab }); noting.held = true; }      // taken off on another device: like a line, below
    if (!edit) return;
    if (edit.draft) { P.apply(S, edit.draft); if (edit.rule) P.apply(S, { kind: "rule", line: edit.id, set: edit.rule }); return; }
    // Closed on another device, or a day its repeat isn't due anymore. It stays
    // while the caret is in it, and typing in it brings it back.
    var row = S.rows[edit.id]; if (row && row.state !== "open" && !isStruck(edit.id)) { P.reopen(S, row); edit.held = true; }
  }
  function op(o) {
    var row = S.rows[o.line], back = null; if (o.to && !(row && row.place === "backlog")) o.to = waits(o.to);
    if (o.kind === "add") back = { kind: "remove", line: o.line };
    if (o.kind === "text") { back = { kind: "text", line: o.line, text: row.text, from: o.text }; if (!("over" in o)) Object.assign(o, P.over(o.line)); }
    if (o.kind === "move") { back = P.where(S, row); back.kind = "move"; back.line = o.line; }
    if (back && row && untouched(row)) back.own = 0;
    if (o.kind === "rule") back = unrule(o);
    if (o.kind === "notes") { back = noteOp(o.tab, { text: noteText(o.tab), from: o.text }); Object.assign(o, P.over("", o.tab)); }
    if (o.kind === "tab") back = o.tab && !hasTab(o.tab) ? { kind: "tab_gone", tab: o.tab } : { kind: "tab", tab: o.tab, name: tabName(o.tab) };
    if (o.kind === "tab_gone" || o.kind === "tab_back") back = { kind: o.kind === "tab_gone" ? "tab_back" : "tab_gone", tab: o.tab };
    if (o.kind === "ends") { back = { kind: "ends", set: {} }; for (var name in o.set) back.set[name] = S.ends[name]; }
    if (o.kind === "check" || o.kind === "remove") o.seen = seenAt(o.line);
    P.push(o); P.apply(S, o); if (o.kind !== "add") P.tidy(S);
    if (o.kind === "check") back = { kind: "uncheck", undoes: o.id, closed: o.closed || [] };
    if (o.kind === "remove") back = { kind: "restore", undoes: o.id, closed: o.closed || [] };
    if (o.kind === "cal_hide") back = { kind: "cal_show", key: row.series || row.id, every: true, closed: o.closed || [] };
    if (o.kind === "uncheck" && o.closed.length) back = { kind: "check", line: o.closed[0] };
    if (group && back) group.unshift(back);
    return o;
  }
  /* A line that gets to Backlog waits there from today on. */
  function waits(to) { return to.place === "backlog" && !("day" in to) ? { place: "backlog", day: P.today() } : to; }
  /* The lines a check or remove is about, as this screen has them now. */
  function seenAt(id) { return [id].concat(P.under(S, id)); }
  function untouched(row) { return !!row.series && !row.own; }         // a repeat's line that was never changed by hand
  function unrule(o) {
    var old = S.rules[o.line] || P.newRule(), back = { kind: "rule", line: o.line, set: {} };
    for (var name in old) if (name !== "id") back.set[name] = old[name];
    if (o.first) back.apart = [o.first].concat(Object.keys(o.subs));
    if (o.apart) { back.subs = {}; o.apart.forEach(function (id) { var r = S.rows[id]; if (r.series === o.line) back.first = id; else back.subs[id] = r.series; }); }
    return back;
  }
  function remember(back) { if (back.length) { hist.push(back); if (hist.length > 80) hist.shift(); } }
  /* Everything inside is one step for Undo. */
  function act(fn) { var outer = group; group = []; try { fn(); } finally { var back = group; group = outer; if (outer) outer.unshift.apply(outer, back); else remember(back); } }
  function undo() {
    endEdit(); var back = hist.pop(), looked = {}; if (!back) return;
    // Another device added to these words since, or closed the line: undoing
    // would drop what was added, or open the line again.
    var moved = back.some(function (o) { var first = o.kind === "text" && !looked[o.line], row = S.rows[o.line]; looked[o.line] = 1; return first && (!row || row.text !== o.from || !/^(open|miss)$/.test(row.state)); });
    if (moved) { draw(); toast("That line has changed since, so it stays as it is"); return; }
    if (back[0].kind === "notes" && noteText(back[0].tab) !== back[0].from) { draw(); toast("Notes have changed since, so they stay as they are"); return; }
    back.forEach(function (o) { if (o.line && !S.rows[o.line] && o.kind !== "check") return; delete o.from; op(o); if (o.kind === "uncheck") delete struck[o.undoes]; });
    if (/^(notes|tab|tab_back)$/.test(back[0].kind)) goTab(back[0].tab);
    hideToast(); draw(); return back;
  }
  P.undo = undo;
  function isUndo(e) { return (e.ctrlKey || e.metaKey) && !e.shiftKey && !e.altKey && e.key.toLowerCase() === "z"; }
  /* Ctrl+Z in a line with no typing left for the browser to take back: the last
     step, a Tab or Enter say, and the caret stays where that was done. */
  function undoHere() {
    var id = edit.id, pos = edit.pos, was = S.rows[id].text, to = null, isNew = edit.draft || edit.added && !was.trim();
    if (isNew) { var at = P.where(S, S.rows[id]); to = at.after || at.to.parent; pos = 1e6; stopEdit(); }      // a line just opened goes away again
    else {
      var texts = {}; for (var k in S.rows) texts[k] = S.rows[k].text;
      var back = undo() || [], text = back.filter(function (o) { return o.kind === "text"; })[0], put = back.filter(function (o) { return o.kind === "restore"; })[0];
      if (text && put) { to = put.closed[0]; pos = 0; }                                         // two lines that were joined
      else if (isOpen(id)) { to = id; pos = slide(was, S.rows[id].text, pos); }
      else if (text) { to = text.line; pos = texts[to].length; }                                // one that was split
    }
    if (isOpen(to) && !S.rows[to].cal) startEdit(to, pos);
  }
  function isOpen(id) { return !!S.rows[id] && S.rows[id].state === "open"; }

  function kids(id) { return P.linesIn(S, { place: "sub", parent: id }); }
  function siblings(row) { return P.linesIn(S, P.placeOf(row)); }
  /* Is it still there? A line left empty goes away when typing in it ends. */
  function here(id) { return !!S.rows[id] && S.rows[id].state !== "gone"; }
  /* The repeat a line comes from, while it still repeats. */
  function repeatOf(row) { var like = row.series && S.rows[row.series]; return like && like.state === "open" && like.place === "rule" ? like : null; }
  /* A new or moved line with a time goes after the last one that's earlier;
     any other goes on top. */
  function spot(to, text, not) {
    var time = P.late(P.timeOf(text)), after = null;
    if (time) P.linesIn(S, to).forEach(function (r) { var t = P.late(P.timeOf(r.text)); if (r.id !== not && t && t <= time) after = r.id; });
    return after;
  }
  function landing(day, text) {
    if (day === "backlog") return { place: "backlog" };
    var time = P.timeOf(text);
    return { place: "day", day: day, part: time ? P.partAt(day, time, S.ends) : day === today ? P.partAt(day, P.clock(), S.ends) : "a" };
  }
  /* From the add box: lines as pasted() has them. One with a time goes by that.
     The others go on top, each under the one added before it while the box is
     open, so they stay in the order they were typed. */
  var lastAdded = "";
  function add(lines, day) {
    endEdit(); var n = 0, night = "";
    act(function () {
      lines.forEach(function (x) {
        // 0030 on Thursday is Wednesday night, and Wednesday is what's on the page then.
        var early = day > today && day !== "backlog" && P.late(P.timeOf(x[0])) >= "2400"; if (early) night = P.plus(day, -1);
        var to = landing(early ? night : day, x[0]), timed = to.place === "day" && !!P.timeOf(x[0]), id = P.newId();
        var after = timed ? spot(to, x[0]) : P.linesIn(S, to).some(function (r) { return r.id === lastAdded; }) ? lastAdded : null;
        op({ kind: "add", line: id, text: x[0], to: to, after: after }); if (!timed) lastAdded = id;
        n += 1 + lay(x[1], { place: "sub", parent: id }, null);
      });
    });
    draw(); var late = night && "at the end of " + nice(night) + ", which lasts until 0300";
    if (n > 1) toast("Pasted " + n + " lines" + (late ? ". After midnight is " + late : ""), true); else if (late) toast("Added " + late, true); else if (day === "backlog" && !$("backlog")) toast("Added to Backlog", true);
  }
  /* Lines with the ones under them, one after another. Says how many. */
  function lay(lines, to, after) {
    var n = 0; lines.forEach(function (x) { after = op({ kind: "add", line: P.newId(), text: x[0], to: to, after: after }).line; n += 1 + lay(x[1], { place: "sub", parent: after }, null); });
    return n;
  }
  function sendTo(ids, day) {
    endEdit();
    act(function () {
      ids.slice().reverse().forEach(function (id) {
        var row = S.rows[id]; if (!row) return;
        var to = landing(day, row.text); if (day !== "backlog" && row.place === "day") to.part = row.part;
        op({ kind: "move", line: id, to: to, after: day === "backlog" ? null : spot(to, row.text, id) });
      });
    });
    pickNone(); draw(); toast("Moved to " + (day === "backlog" ? "Backlog" : day === today ? "today" : week().indexOf(day) < 0 ? nice(day) + ", " + md(day) + ". It waits under Later" : nice(day)), true);
  }
  function hide(id) {
    endEdit(); act(function () { op({ kind: "cal_hide", line: id }); });
    pickNone(); draw(); toast("Hidden from Pulse", true);
  }
  /* stay: how many picked lines are from the calendar. Those are never deleted:
     Google wouldn't bring one back, and an appointment would be missed. */
  function remove(ids, stay) {
    endEdit(); act(function () { ids.forEach(function (id) { op({ kind: "remove", line: id }); }); });
    pickNone(); draw();
    if (!stay) toast(ids.length === 1 ? "Deleted" : ids.length + " deleted", true);
    else if (ids.length) toast(ids.length + " deleted. " + stay + " from your calendar stay" + (stay === 1 ? "s" : ""), true);
    else toast("Nothing deleted. A line from your calendar can only be hidden, with \u22EF");
  }
  function removePicked() { remove(tops(true), sel.ids.filter(function (id) { return S.rows[id] && S.rows[id].cal; }).length); }

  /* ---------------------------------------------------------------- checking off: nothing leaves until 3 s after the last check */
  var struck = {}, sweeper = 0;                 // the check's id -> the lines it closed, still shown
  function isStruck(id) { for (var k in struck) if (struck[k].indexOf(id) >= 0) return k; return ""; }
  function check(ids) {
    endEdit(); if (view === "set") { draw(); return; }        // a repeat isn't done, only its lines are
    var by = ids.length === 1 && isStruck(ids[0]);
    act(function () {
      if (by) { op({ kind: "uncheck", undoes: by, closed: struck[by] }); delete struck[by]; }
      else ids.forEach(function (id) { if (S.rows[id] && S.rows[id].state === "open") { var o = op({ kind: "check", line: id }); struck[o.id] = o.closed; } });
    });
    pickNone(); draw(); P.gem.glow();
    var n = Object.keys(struck).length;
    if (n) toast(n === 1 ? "Checked off" : n + " checked off", true, P.grace); else if (by) hideToast();
    clearTimeout(sweeper); sweeper = setTimeout(sweep, P.grace);
  }
  function sweep() {
    clearTimeout(sweeper); var going = Object.keys(struck); if (!going.length) return;
    var todays = going.some(function (k) { var r = S.rows[struck[k][0]]; return r && r.place === "day" && P.shownOn(r.day) === today; });
    document.querySelectorAll(".ln.done").forEach(function (x) { x.classList.add("bye"); });
    setTimeout(function () { going.forEach(function (k) { delete struck[k]; }); draw({ hold: true }); if (todays && !openToday()) toast("That's everything for today"); }, 170);
  }
  function openToday() { var n = 0; for (var id in S.rows) { var r = S.rows[id]; if (r.state === "open" && r.place === "day" && P.shownOn(r.day) === today) n++; } return n; }

  /* ---------------------------------------------------------------- folding: on this device only, kept */
  var fold = {}, shut = {};
  function foldKey() { return "folds-" + (small.matches ? "phone" : "pc"); }
  function readFolds() { var f = P.read(foldKey()) || [{}, {}]; fold = f[0]; shut = f[1]; }
  function keepFolds() { P.write(foldKey(), [fold, shut]); }
  var unfolded = {};                            // in Settings it's the other way around: folded until opened
  function isRepeat(id) { return !!S.rows[id] && S.rows[id].place === "rule"; }
  /* What a line's fold is kept under. A repeat's lines share one, so folding it
     today folds it every day. */
  function foldOf(id) { var r = S.rows[id]; return r && r.series || id; }
  function isFolded(id) { var f = fold[foldOf(id)]; return isRepeat(id) ? !unfolded[id] : f ? f === FOLDED : startsFolded(S.rows[id]); }
  var FOLDED = 1, OPENED = 2, LONG = 5;         // what fold holds: James folded it, or opened a calendar line
  /* An event with a long note, or it would push the day off the screen. Not
     with a line of James's own in it: that has to be in view. */
  function startsFolded(l) {
    var n = 0, his = false; if (!l || !l.cal || P.isNote(l)) return false;
    (function look(x) { subs(x).forEach(function (y) { n++; if (!P.isNote(y)) his = true; look(y); }); })(l);
    return n > LONG && !his;
  }
  function setFold(id, on) {
    if (isRepeat(id)) { unfolded[id] = !on; return; } if (on === isFolded(id)) return;
    var k = foldOf(id); if (on) fold[k] = FOLDED; else if (S.rows[id].cal) fold[k] = OPENED; else delete fold[k]; keepFolds();
  }
  /* A line is about to go under it, and has to be in view. */
  function makeRoom(id) { if (isRepeat(id)) unfolded[id] = true; else if (fold[foldOf(id)] === FOLDED) { delete fold[foldOf(id)]; keepFolds(); } }

  /* ---------------------------------------------------------------- drawing */
  /* Where an address in the words ends: before the full stop, comma or bracket
     that follows it. A bracket opened in the address itself is part of it. */
  function address(url) {
    while (/[.,;:!?"'>]$/.test(url) || /\)$/.test(url) && url.split(")").length > url.split("(").length) url = url.slice(0, -1);
    return url;
  }
  var NAMED = "\\[([^\\]]+)\\]\\((https?:(?:\\([^()\\s]*\\)|[^)\\s])+)\\)";           // [words](address)
  /* Words to nodes: links, bold, a leading time and commands. Never as HTML.
     theirs: a calendar title, which anyone who sends an invitation can write.
     Only a full address is a link there, so it always shows where it goes.
     from: where `raw` starts in the whole line. Every piece of text gets its own
     start there as .at, for spotIn(). */
  function format(to, raw, theirs, from) {
    from = from || 0;
    function say(into, text, at) { var t = document.createTextNode(text); t.at = at; into.append(t); return into; }
    if (!theirs && /^(& )?([A-Z]:\\|\.venv\\)/.test(raw)) { to.append(say(el("span", "cmd"), raw, from), btn("cp", "copy", "copy", "Copy the whole command")); return; }
    var time = /^(\**)((?:[01]\d|2[0-3])[0-5]\d(?:-\d{4})? ?-)(?= )/.exec(raw), rest = raw;
    if (time) { to.append(say(el("span", "tm"), time[2], from + time[1].length)); rest = time[1] + raw.slice(time[0].length); }
    function start(i) { return from + i + (time && i >= time[1].length ? time[2].length : 0); }       // of a place in `rest`
    var re = theirs ? /()()()(https?:\/\/[^\s]+)/g : new RegExp("\\*\\*(.+?)\\*\\*(?!\\*)|" + NAMED + "|(https?:\\/\\/[^\\s]+)", "g"), at = 0, m;
    while ((m = re.exec(rest))) {
      if (m.index > at) say(to, rest.slice(at, m.index), start(at));
      if (m[1]) { var b = el("b"); format(b, m[1], false, start(m.index + 2)); to.append(b); }
      else if (m[3]) to.append(say(link(m[3], ""), m[2], start(m.index + 1)));
      else { var url = address(m[4]); to.append(say(link(url, ""), url, start(m.index))); re.lastIndex = m.index + url.length; }
      at = re.lastIndex;
    }
    if (at < rest.length) say(to, rest.slice(at), start(at));
  }
  /* The place in a line's words that's at a spot on the screen, where they show
     without the stars and addresses. */
  function spotIn(tx, raw, x, y) {
    function pieces(of) { var all = [], walk = document.createTreeWalker(of, NodeFilter.SHOW_TEXT); while (walk.nextNode()) all.push(walk.currentNode); return all; }
    var r = document.caretRangeFromPoint && document.caretRangeFromPoint(x, y), like = el("span"), at = r ? pieces(tx).indexOf(r.startContainer) : -1; format(like, raw);
    var all = pieces(like), t = all[at]; if (!t || t.at === undefined || at === all.length - 1 && r.startOffset >= t.length) return raw.length;
    return t.at + r.startOffset;
  }
  function link(url, text) { var a = el("a", "", text); a.href = url; a.target = "_blank"; a.rel = "noopener noreferrer"; a.title = url; return a; }
  P.format = format;
  function ago(day) { return P.gap(day, today) < 7 ? "from " + DAYS[P.dow(day)] : "since " + md(day); }
  /* What a line on today's list says about the days before. The missed ones of
     a repeat are folded under the newest. */
  function tagOf(l) {
    var missed = {}, late = l.day < today;
    (function look(id) { (L.miss[id] || []).forEach(function (r) { missed[r.series_day] = 1; look(r.id); }); })(l.id);
    var days = Object.keys(missed).sort(), last = days[days.length - 1];
    if (!untouched(l) || !days.length) return late && l.series_day !== today ? ago(l.day) : "";
    var n = days.length + (late && l.series_day < today ? 1 : 0), gap = P.gap(last, today);
    return n > 1 ? "missed " + n + " in a row" : gap === 1 ? "not done yesterday" : gap <= 7 ? "not done last " + DAYS[P.dow(last)] : "not done on " + md(last);
  }

  /* A calendar line that isn't on the day Google has it, in Backlog too. A
     note's lines don't say so: their event does. */
  function googles(l) {
    var top = l; while (top && top.place === "sub") top = S.rows[top.parent];
    if (!l.cal || P.isNote(l) || !l.cal_day || !top || top.place === "day" && (l.cal_day === top.day || l.cal_day === P.shownOn(top.day))) return "";
    return "Google: " + DAYS[P.dow(l.cal_day)] + " " + md(l.cal_day);
  }

  /* Every line that shows, by where it shows. */
  function sorted() {
    var out = { sub: {}, days: {}, backlog: [], later: [], rule: [], miss: {} }, last = week()[7];
    week().forEach(function (d) { out.days[d] = { a: [], m: [], d: [], e: [] }; });
    for (var id in S.rows) {
      var r = S.rows[id];
      if (r.place === "day" && r.parent) { if (r.state === "miss") (out.miss[r.parent] = out.miss[r.parent] || []).push(r); continue; }
      if (r.state !== "open" && !isStruck(id)) continue;
      if (r.place === "sub") (out.sub[r.parent] = out.sub[r.parent] || []).push(r);
      else if (r.place === "backlog" || r.place === "rule") out[r.place].push(r);
      else { var d = P.shownOn(r.day); if (d > last) out.later.push(r); else out.days[d][r.part].push(r); }
    }
    for (var p in out.sub) out.sub[p].sort(P.inOrder);
    for (var day in out.days) P.PARTS.forEach(function (part) { out.days[day][part].sort(P.inOrder); });
    out.backlog.sort(P.inOrder); out.rule.sort(P.inOrder);
    // Repeats and the calendar are filled in for two weeks. Past the last day shown their lines only show when something was done to them.
    function touched(r) { return !(r.series || r.cal) || r.own || (out.sub[r.id] || []).some(touched); }
    out.later = out.later.filter(function (r) { return touched(r) || r.day !== (r.cal ? r.cal_day : r.series_day); });
    out.later.sort(function (a, b) { return a.day < b.day ? -1 : a.day > b.day ? 1 : P.PARTS.indexOf(a.part) - P.PARTS.indexOf(b.part) || P.inOrder(a, b); });
    return out;
  }
  var L;                                        // sorted(), while drawing
  function subs(l) { return L.sub[l.id] || []; }
  function count(l) { return subs(l).reduce(function (s, x) { return s + 1 + count(x); }, 0); }
  function arrow(open, what, act) { return btn("fold" + (open ? " open" : ""), "", act, (open ? "Fold " : "Open ") + what); }
  function drawHead(to, k, name, lines, extra, still) {       // still: it doesn't fold by itself
    var closed = !still && !!shut[k], head = key(el("div", "dayh"), "h"), more = lines.filter(function (l) { return subs(l).length; }), open = more.some(function (l) { return !isFolded(l.id); });
    if (still) head.append(el("b", "nm", name)); else head.append(arrow(!closed, name, "shut"), btn("nm", name, "shut", (closed ? "Open " : "Fold ") + name));
    extra.forEach(function (x) { if (x) head.append(x); });
    if (!closed && more.length) head.append(btn("lnk", open ? "fold" : "open", "foldall", open ? "Fold every line here" : "Open every line here"));
    to.append(head); return closed;
  }
  function drawLine(to, l, d, day) {
    var more = subs(l), open = !isFolded(l.id), editing = edit && edit.id === l.id, late = d === 0 && l.place === "day" && l.day < today, set = day === "rule";
    var row = key(el("div", "ln" + (d ? " sub" : "") + (l.state === "done" ? " done" : "") + (editing ? " ed" : "") + (sel.ids.indexOf(l.id) >= 0 ? " sel" : "") + (flash === l.id ? " hit" : "")), "l:" + l.id);
    row.style.setProperty("--d", d); row.dataset.id = l.id;
    var gut = el("div", "gut"), body = el("div", "body"), tx = el("span", "tx"), grip = btn("grip", "\u283F", "", "Drag to move");
    if (set) gut.append(grip, more.length ? arrow(open, "this line", "fold") : el("span", "fold"), el("span", "box none"));
    else gut.append(grip, btn("box", "", "check", l.state === "done" ? "Put back" : "Check off"));
    if (editing) { tx.textContent = l.text; tx.contentEditable = "plaintext-only"; tx.spellcheck = touch; tx.setAttribute("role", "textbox"); tx.setAttribute("aria-label", "Line"); } else format(tx, l.text, l.cal);
    body.append(tx);
    if (more.length && !set) body.append(arrow(open, "this line", "fold"));
    if (l.cal) { body.classList.add("cal"); body.title = "From Google Calendar (" + l.cal + ")"; }
    if (day === "later" && d === 0) body.append(el("span", "tag", nice(l.day) + ", " + md(l.day)));
    [d === 0 && day === today && tagOf(l), googles(l)].forEach(function (tag) { if (tag) body.append(el("span", "tag", tag)); });
    if (more.length && !open) body.append(el("span", "kids", "+" + count(l)));
    if (late && P.gap(l.day, today) >= 3 && (l.own || !repeatOf(l)) && !(l.cal && l.series)) body.append(btn("tob", "to Backlog", "tobacklog", "It has been moving along for " + P.gap(l.day, today) + " days"));
    if ((d === 0 || l.cal) && !set) {            // under another line only the calendar's: his own he can click
      var tools = el("span", "tools"), next = day === "backlog" || day === "later" ? today : P.plus(day, 1);
      if (d === 0 && week().indexOf(next) >= 0) { var b = btn("", "\u2192", "send", "Move to " + (next === today ? "today" : DAYS[P.dow(next)])); b.dataset.to = next; tools.append(b); }
      tools.append(btn("", "\u22EF", "menu", "Move or repeat")); body.append(tools);
    }
    row.append(gut, body); if (day === "backlog" && d === 0 && l.day) row.append(drawAge(l)); to.append(row);
    if (open) more.forEach(function (x) { drawLine(to, x, d + 1, day); });
  }
  /* How many days a line has been in Backlog, red past a week. James can set it,
     or have a line not counted (its day is null then). */
  var OLD = 7;
  function waited(l) { return Math.max(0, P.gap(l.day, today)); }
  function drawAge(l) { var n = waited(l); return btn("age" + (n > OLD ? " old" : ""), n + "d", "age", "Waiting for " + n + (n === 1 ? " day" : " days") + ". Click to change it"); }
  function drawDay(day) {
    var to = key(el("div", "panel" + (day === today ? " big" : "") + (day === seen ? " seen" : "")), "d:" + day), d = L.days[day], all = d.a.concat(d.m, d.d, d.e), now = day === today ? P.partAt(day, P.clock(), S.ends) : "";
    to.dataset.day = day; to.dataset.p = "e"; to.id = "d" + day;
    var holiday = (S.holidays || {})[day];
    var left = all.filter(function (l) { return l.state === "open"; }).length;
    var closed, about = holiday ? el("span", "hol", holiday) : null; if (about) about.title = holiday;
    if (!small.matches) {       // for the top row, where it shows while this day is in view
      closed = drawHead(to, day, nice(day), all, [el("span", "mon", LONG_MONTHS[+day.slice(5, 7) - 1]), about && about.cloneNode(true), el("span", "ct", left + " open")]);
      var head = key(to.lastChild, "tophead"); head.classList.add("tophead");
      head.querySelector(".nm").replaceChildren(DAYS[P.dow(day)], el("span", "rest", LONG_DAYS[P.dow(day)].slice(3)), " " + +day.slice(8, 10));       // a narrow window has room for "Sat" only
    }
    if (small.matches || !now) closed = drawHead(to, day, nice(day) + (now ? " Today" : ""), all, [about, el("span", "ct", left + (now ? " open" : ""))]);       // today needs no bar
    to.classList.toggle("shut", closed);
    if (closed) return to;
    d.a.forEach(function (l) { drawLine(to, l, 0, day); });
    ["m", "d", "e"].forEach(function (p) {
      if (!d[p].length && now && "mde".indexOf(p) < "mde".indexOf(now)) return;       // over, with nothing left in it
      var h = key(el("div", "part" + (now === p ? " now" : ""), p === "d" && P.dow(day) < 5 ? "WORK" : NAMES[p]), "p:" + day + p); h.dataset.day = day; h.dataset.p = p;
      h.append(btn("", "+", "newline", "Add a line here")); to.append(h);
      d[p].forEach(function (l) { drawLine(to, l, 0, day); });
    });
    return to;
  }
  P.drawRepeat = function (to, l) { drawLine(to, l, 0, "rule"); };      // for Settings
  function drawBox(k, name, lines, button, still) {        // Backlog, Later
    var b = key(el("div", "panel"), k); b.dataset.day = k; b.id = k;
    if (!drawHead(b, k, name, lines, [el("span", "ct", String(lines.length)), button], still)) lines.forEach(function (l) { drawLine(b, l, 0, k); });
    return b;
  }
  function drawRefused() {
    var b = key(el("div", "panel refused"), "refused"); b.append(key(el("b", "", "Not saved"), "h"));
    P.refused().forEach(function (x) {
      var one = key(el("div", "one"), x.id); one.dataset.id = x.id;
      one.append(el("div", "why", "Pulse couldn't take this: " + x.why + "."), el("div", "words", x.text), btn("btn", "Copy", "refusedcopy"), btn("btn", "Close", "refusedclose")); b.append(one);
    });
    return b;
  }
  var drawing = false, dragging = false, scrolls = {};
  function draw(how) {
    if (dragging) return;
    how = how || {}; today = P.today(); L = sorted(); drawing = true; if (!hasTab(tab)) tab = ""; if (naming && !naming.fresh && !hasTab(naming.tab)) naming = null;
    var layout = view + (small.matches ? "-phone" : "-pc") + (P.erased ? "-erased" : ""), fresh = document.createDocumentFragment();
    if (P.erased) { /* nothing: this device let go of the list */ } else if (view === "set") fresh.append(P.drawSettings()); else {
      var wrap = key(el("div", "wrap"), "wrap"), left = small.matches ? wrap : key(el("div", "col days"), "days"), right = small.matches ? wrap : key(el("div", "col side"), "side");
      if (P.refused().length) right.append(drawRefused());
      right.append(drawNotes());
      if (!tab && !(small.matches && shut.notes)) right.append(drawBox("backlog", "Backlog", L.backlog, btn("lnk", "+ add", "newline", "Add a line to Backlog"), small.matches));      // on the phone it opens and closes with Notes
      if (!tab && L.later.length) right.append(drawBox("later", "Later", L.later));
      week().forEach(function (day) { left.append(drawDay(day)); });
      if (!small.matches) wrap.append(left, drawSplit(), right);
      fresh.append(wrap);
    }
    var hold = how.hold ? holdStill() : null, on = document.activeElement, inRule = on.closest("[data-rule]");
    if (root.dataset.layout !== layout) {
      root.querySelectorAll("[data-key]").forEach(function (x) { if (x.scrollTop) scrolls[root.dataset.layout + x.dataset.key] = x.scrollTop; });
      var pen = $("notes"), from = pen && pen.selectionStart, till = pen && pen.selectionEnd;
      root.replaceChildren(fresh); root.dataset.layout = layout;
      root.querySelectorAll("[data-key]").forEach(function (x) { var y = scrolls[layout + x.dataset.key]; if (y) x.scrollTop = y; });
      if (noting && $("notes")) penAt(from, till); else leaveNotes();       // turned the phone while typing. Notes may be folded there
    } else patch(root, fresh);
    if (hold) hold();
    if (inRule && !on.isConnected) {            // the button or list just used was built anew
      var same = root.querySelector('[data-rule="' + inRule.dataset.rule + '"] [aria-label="' + on.getAttribute("aria-label") + '"]'); if (same) same.focus({ preventScroll: true });
    }
    drawAround(); drawing = false;
    if (edit) focusEdit();
  }
  P.draw = draw;
  P.using = null;                               // settings.js: the box in a repeat's row being typed in
  /* Only what differs changes in the page. The line being typed in is never
     moved or rebuilt: the ones around it are. */
  function patch(old, fresh) {
    var have = {}, at = old.firstChild, box = P.using || document.activeElement, typed = old.querySelector(":scope > .ln.ed, :scope > .nt");
    old.childNodes.forEach(function (c) { have[c.dataset.key] = c; });
    Array.from(fresh.childNodes).forEach(function (n) {
      var was = have[n.dataset.key];
      if (!was) { old.insertBefore(n, at); return; }
      delete have[n.dataset.key];
      if (was !== at && was === typed) while (at && at !== was) { var gone = at; at = at.nextSibling; gone.remove(); }
      if (was === at) at = at.nextSibling; else old.insertBefore(was, at);
      if (was.className === "nt" && n.className === "nt") return;
      if (/^(wrap|col|panel|tabs|set|others|rules|rule|what)\b/.test(n.className)) {
        if (was.className !== n.className) was.className = n.className;
        patch(was, n);
      } else if (was === typed && n.classList.contains("ed")) {
        was.className = n.className; was.style.cssText = n.style.cssText; was.firstChild.replaceWith(n.firstChild);
      } else if (!was.isEqualNode(n) && !(box.tagName === "INPUT" && box.closest(".rule") && was.contains(box))) was.replaceWith(n);      // a date being typed keeps its place
    });
    for (var k in have) have[k].remove();
  }
  /* Another device's change, or a line leaving, must not move what James is
     looking at: the first line in view stays where it is. scrollTop is only set
     when something moved: setting it stops a glide to another day halfway. */
  function holdStill() {
    var held = Array.from(root.querySelectorAll(small.matches ? ".wrap" : ".col")).filter(function (c) { return c.scrollTop > 0; }).map(function (c) {
      var top = c.getBoundingClientRect().top, rows = Array.from(c.querySelectorAll(".ln, .part, .nv, .nt")), ed = c.querySelector(".ln.ed, .nt");
      var x = ed || rows.filter(function (r) { return !r.classList.contains("bye") && r.getBoundingClientRect().bottom > top + 30; })[0];
      return x && { c: c, k: x.dataset.key, y: x.getBoundingClientRect().top };
    }).filter(Boolean);
    return function () { held.forEach(function (h) { var x = h.c.querySelector('[data-key="' + h.k + '"]'); var by = x ? x.getBoundingClientRect().top - h.y : 0; if (by) h.c.scrollTop += by; }); };
  }
  /* The head stays where it is, instead of the list landing a few days on. Folding a
     repeat folds it on every day, so what's above can get shorter too. */
  function fromHead(b, change) {
    var p = b.closest(".panel"), c = b.closest(small.matches ? ".wrap" : ".col"), k = p.dataset.key, y = p.getBoundingClientRect().top, top = c.getBoundingClientRect().top;
    change(); p = root.querySelector('.panel[data-key="' + k + '"]'); if (p) c.scrollTop += p.getBoundingClientRect().top - Math.max(y, top + (small.matches ? 0 : parseFloat(getComputedStyle(p).scrollMarginTop)));
  }
  /* The bar between the days and Notes: drag it, or use the arrow keys on it. A
     double-click puts it back. A share of the width, kept on this device; how
     narrow a column may get is in pulse.css, so it holds in any window. */
  var SHARE = 5 / 9, share = P.read("share") || SHARE;
  function drawSplit() {
    var s = key(el("div", "split"), "split"); s.tabIndex = 0; s.title = "Drag to change the widths. Double-click puts them back.";
    [["role", "separator"], ["aria-orientation", "vertical"], ["aria-label", "Width of the days"], ["aria-valuenow", Math.round(share * 100)]].forEach(function (a) { s.setAttribute(a[0], a[1]); });
    return s;
  }
  function widths() { return Array.from(root.querySelectorAll(".wrap > .col")).map(function (c) { return c.offsetWidth; }); }
  function setShare(x) {
    document.documentElement.style.setProperty("--share", share = Math.min(.95, Math.max(.05, x))); var s = root.querySelector(".split"); if (!s) return;
    var w = widths(); share = w[0] / (w[0] + w[1]); s.setAttribute("aria-valuenow", Math.round(share * 100)); mark();       // what fits, so dragging back starts at once
  }
  function keepShare() { P.write("share", share); }
  document.documentElement.style.setProperty("--share", share);
  root.addEventListener("pointerdown", function (e) {
    if (e.button || !e.target.closest(".split")) return;
    var x = e.clientX, w = widths(); e.preventDefault(); document.body.classList.add("sizing");
    function move(e) { setShare((w[0] + e.clientX - x) / (w[0] + w[1])); }
    function done() { document.body.classList.remove("sizing"); removeEventListener("pointermove", move); removeEventListener("pointerup", done); removeEventListener("pointercancel", done); keepShare(); }
    addEventListener("pointermove", move); addEventListener("pointerup", done); addEventListener("pointercancel", done);
  });
  root.addEventListener("dblclick", function (e) { if (e.target.closest(".split")) { setShare(SHARE); P.drop("share"); } });
  root.addEventListener("keydown", function (e) {
    if (!e.target.closest(".split") || !/^Arrow(Left|Right)$/.test(e.key)) return;
    e.preventDefault(); e.stopPropagation(); setShare(share + (e.key === "ArrowLeft" ? -.02 : .02)); keepShare();
  });
  /* The bars around the list. */
  function drawAround() {
    document.body.classList.toggle("editing", !!edit); document.body.classList.toggle("noting", !!noting); document.body.classList.toggle("set-open", view === "set");
    var strip = document.createDocumentFragment();
    week().forEach(function (day, i) {
      if (!i || day.slice(8) === "01") strip.append(key(el("span", "mo", MONTHS[+day.slice(5, 7) - 1]), "mo:" + day));
      var b = key(btn(day === today ? "on" : "", DAYS[P.dow(day)], "jump", "Go to " + nice(day)), day); b.append(el("b", "", String(+day.slice(8, 10)))); strip.append(b);
    });
    var at = $("strip").querySelector(".at"); if (at) strip.childNodes.forEach(function (b) { if (b.dataset.key === at.dataset.key) b.classList.add("at"); });
    patch($("strip"), strip); mark(); makeWay();
    ["where", "where2"].forEach(function (id) {
      var s = $(id); if (s.dataset.day === today) return;
      var was = s.value; s.textContent = ""; s.dataset.day = today;
      week().forEach(function (day) { s.append(new Option(day === today ? "Today" : nice(day), day)); }); s.append(new Option("Backlog", "backlog"));
      s.value = was === "backlog" || week().indexOf(was) >= 0 ? was : today;
    });
    $("setb").classList.toggle("on", view === "set");
    sync(); drawPicked(); P.drawOver();
  }
  var seen = today;                             // the day the top row names (PC)
  var pinned = "";                              // the day just asked for: the line goes straight to it
  function mark() {                             // the day at the top of the list, in the strip
    var c = root.querySelector(small.matches ? ".wrap" : ".col.days"), on = "", at = null;
    if (!c) { underline($("strip").querySelector(".at")); return; }      // Settings: it stays under its day
    var top = c.getBoundingClientRect().top + (small.matches ? 40 : 4);
    week().forEach(function (day) { var x = $("d" + day); if (x && x.getBoundingClientRect().top <= top) on = day; });
    if (week().indexOf(pinned) < 0) pinned = "";          // a new day can leave it behind
    if (pinned) on = pinned;
    if (on) { seen = on; root.querySelectorAll(".col.days > .panel").forEach(function (x) { x.classList.toggle("seen", x.dataset.day === seen); }); }
    $("strip").childNodes.forEach(function (b) { var is = b.dataset.key === on; b.classList.toggle("at", is); if (is) at = b; });
    underline(at);
  }
  /* How wide the day's name in the top row may get (PC): up to what comes next
     there. A long holiday goes on up to three lines then, and a name that still doesn't
     fit goes without the month, then "Wed" for "Wednesday", then without the
     count (data-less in pulse.css). Measured, since a wide font needs more room. */
  function makeWay() {
    var names = root.querySelectorAll(".tophead"), name = names[0]; if (!name) return;
    var next = Array.from(document.querySelectorAll(".top > :not(.brand, .grow)")).filter(function (x) { return x.offsetWidth; }).map(function (x) { return x.getBoundingClientRect().left; });
    document.documentElement.style.setProperty("--room", Math.min.apply(null, next) - name.getBoundingClientRect().left - 6 + "px");
    names.forEach(function (x) { x.parentNode.dataset.less = 0; });
    names.forEach(function (x) {
      var hol = x.querySelector(".hol");
      for (var n = 1; n < 4 && (x.scrollWidth > x.clientWidth + 1 || hol && hol.scrollHeight > hol.clientHeight + 1); n++) x.parentNode.dataset.less = n;
    });
  }
  /* One line for the whole strip (pulse.css), so it can slide from day to day. */
  function underline(b) {
    var s = $("strip"); s.classList.toggle("nowhere", !b); if (!b || !b.offsetWidth) return;
    s.style.setProperty("--at-x", b.offsetLeft + "px"); s.style.setProperty("--at-w", b.offsetWidth + "px");
    if (!s.classList.contains("slides")) { void s.offsetWidth; s.classList.add("slides"); }       // the first time it's just there
  }
  /* On every key while typing. The words change in place: when anything on the
     page is replaced, Chrome's Ctrl+Z takes back one letter at a time. */
  function sync() { var s = P.status(), x = $("sync"), words = x.lastElementChild.firstChild; if (x.className !== "sync " + s[0]) x.className = "sync " + s[0]; if (words.data !== s[1]) words.data = s[1]; }
  function glide(x, block) { x.scrollIntoView({ block: block, behavior: calm.matches ? "auto" : "smooth" }); }
  function jump(day) { if (shut[day]) { delete shut[day]; keepFolds(); draw(); } pinned = day; mark(); glide($("d" + day), "start"); }
  function show(what, rule) { endNaming(true); endEdit(); endNotes(); pickNone(); view = what; if (what === "set") P.openSettings(rule); draw(); }      // rule: the repeat to mark there
  P.show = show;

  /* ---------------------------------------------------------------- the tabs above Notes */
  /* The first one has Notes and Backlog, the ones James adds have notes only.
     The one that shows folds what's under it, like a day's name does: on the
     phone Backlog too. Which one that is, each device keeps for itself. */
  var tab = P.read("tab") || "", naming = null;  // while a name is typed: {tab, fresh: not added yet, was}
  function hasTab(id) { return P.tabsOf(S).some(function (t) { return t.id === (id || ""); }); }
  function tabName(id) { return P.tabsOf(S).filter(function (t) { return t.id === (id || ""); })[0].name; }
  function goTab(id) { tab = id || ""; P.write("tab", tab); if (shut.notes) { delete shut.notes; keepFolds(); } }
  function drawTabs(closed) {
    var row = key(el("div", "tabs dayh"), "h"), all = P.tabsOf(S); if (naming && naming.fresh) all.push({ id: naming.tab });
    all.forEach(function (t) {
      var on = t.id === tab, x;
      if (naming && naming.tab === t.id) { x = key(el("input", "tab on"), "name:" + t.id); x.id = "tabname"; x.maxLength = P.TAB_MAX; x.placeholder = "Name"; x.autocomplete = "off"; x.setAttribute("aria-label", "Name of the tab"); row.append(x); return; }
      x = key(btn("tab" + (on ? " on" : ""), t.name, "tab"), "t:" + t.id); x.value = t.id; row.append(x); if (!on) return;
      x.setAttribute("aria-current", "true"); x.setAttribute("aria-expanded", String(!closed));
      if (closed && small.matches && !t.id) x.append(" ", el("span", "ct", String(L.backlog.length)));
      x.append(el("i", closed ? "" : "open"));
    });
    if (!closed && !small.matches) row.append(key(btn("more", "+", "addtab", "Add a tab"), "+"));        // the phone has it in the menu: a row has room for one button there
    if (!closed) row.append(key(btn("more", "\u22EF", "tabmenu", "Change the tabs"), "menu"));
    return row;
  }
  function setTab(id) { endNaming(true); endEdit(); endNotes(); pickNone(); goTab(id); draw(); }
  function nameTab(id, fresh) {
    endNaming(true); endEdit(); endNotes(); pickNone(); naming = { tab: id, fresh: fresh, was: fresh ? "" : tabName(id) }; draw();
    var x = $("tabname"); x.value = naming.was; x.focus({ preventScroll: true }); x.select(); inSight();
  }
  function endNaming(keep) {
    if (!naming) return; var n = naming, x = $("tabname"), name = x ? x.value.replace(/\s+/g, " ").trim() : ""; naming = null;
    if (keep && name && name !== n.was) {
      act(function () { op({ kind: "tab", tab: n.tab, name: name }); });
      if (n.fresh && !noting && !edit) goTab(n.tab);
    }
    draw();
  }
  function dropTab(id) { var name = tabName(id); act(function () { op({ kind: "tab_gone", tab: id }); }); goTab(""); draw(); toast("Deleted " + name, true); }
  function tabMenu(at) {
    closeMenu(); endNaming(true); stopEdit(); endNotes(); var m = el("div", "menu"), id = tab;
    function to(name, fn) { var b = el("button", "", name); b.type = "button"; b.onclick = function () { closeMenu(); if (hasTab(id)) fn(id); }; m.append(b); }
    m.append(el("b", "", tabName(id))); to("Rename", function () { nameTab(id, false); }); if (id) to("Delete", dropTab); to("Add a tab", acts.addtab); showMenu(m, at);
  }

  /* ---------------------------------------------------------------- Notes: free text. Tab, bullets and Enter work as in a Word doc */
  var noting = null;                            // while typing: {tab, over, on, text, was: what they said before, held: the tab is gone on another device}
  function noteText(tab) { return P.padOf(S, tab).text; }
  function setNote(tab, text) { if (tab) S.pads[tab] = { text: text, rev: P.padOf(S, tab).rev }; else S.notes.text = text; }
  function noteOp(tab, more) { var o = Object.assign({ kind: "notes" }, more); if (tab) o.tab = tab; return o; }
  function drawNotes() {
    var closed = !!shut.notes, a = key(el("div", "panel notes" + (closed ? " shut" : tab ? "" : " first")), "notes"), name = tab ? tabName(tab) : "Notes", text = noteText(tab); a.id = "notesbox";
    a.append(drawTabs(closed)); if (closed) return a;
    if (noting) { var t = key(el("textarea", "nt"), "t"); t.id = "notes"; t.value = text; t.setAttribute("aria-label", name); a.append(t); return a; }
    var v = key(el("div", "nv"), "t"), at = 0; v.tabIndex = 0; v.setAttribute("role", "textbox"); v.setAttribute("aria-label", name);
    if (!text) v.append(el("span", "ph", small.matches ? "Stray notes" : "Stray notes. Tab indents, - and a space starts a bullet"));
    else text.split("\n").forEach(function (raw) {
      var tabs = /^\t*/.exec(raw)[0].length, bullet = raw.slice(tabs, tabs + 2) === "\u2022 ", row = el("div");
      row.style.paddingLeft = tabs * 26 + (bullet ? 10 : 0) + "px"; if (bullet) row.style.textIndent = "-10px"; row.dataset.at = at + tabs; if (flash === "note" + (at + tabs)) row.className = "hit";
      noteLinks(row, raw.slice(tabs)); v.append(row); at += raw.length + 1;
    });
    a.append(v); return a;
  }
  /* A line of Notes, with its addresses as links: a bare one, or [words](address).
     Every piece of text gets where it starts in the line as .at, for startNotes(). */
  function noteLinks(row, raw) {
    var re = new RegExp(NAMED + "|(https?:\\/\\/[^\\s]+)", "g"), from = 0, m;
    function say(into, text, at) { if (!text) return into; var t = document.createTextNode(text); t.at = at; into.append(t); return into; }
    while ((m = re.exec(raw))) {
      say(row, raw.slice(from, m.index), from);
      if (m[1]) row.append(say(link(m[2], ""), m[1], m.index + 1));
      else { var url = address(m[3]); row.append(say(link(url, ""), url, m.index)); re.lastIndex = m.index + url.length; }
      from = re.lastIndex;
    }
    say(row, raw.slice(from), from);
  }
  function startNotes(e) {
    var pos = noteText(tab).length, r = e && document.caretRangeFromPoint && document.caretRangeFromPoint(e.clientX, e.clientY), row = r && (r.startContainer.nodeType === 3 ? r.startContainer.parentElement : r.startContainer).closest("[data-at]");
    if (row) {                                  // the words up to there, and what doesn't show of the ones before
      var pre = document.createRange(), walk = document.createTreeWalker(row, NodeFilter.SHOW_TEXT), t, n, start = +row.dataset.at, end = noteText(tab).indexOf("\n", start);
      pre.selectNodeContents(row); pre.setEnd(r.startContainer, r.startOffset); n = pre.toString().length; if (end >= 0) pos = end;
      if (n < row.textContent.length) while ((t = walk.nextNode())) { if (n < t.length) { pos = start + t.at + n; break; } n -= t.length; }
    }
    endEdit(); pickNone(); noting = P.over("", tab); noting.tab = tab; noting.text = noting.was = noteText(tab); draw(); penAt(pos, pos);
  }
  function penAt(from, till) { var t = $("notes"); grow(t); t.focus({ preventScroll: true }); t.setSelectionRange(from, till); }
  /* Done typing there. All of it is one step for Undo. */
  function leaveNotes() {
    if (!noting) return; var n = noting; noting = null; P.settle();
    if (n.aside || n.held) refresh(); if (!n.aside && noteText(n.tab) !== n.was) remember([noteOp(n.tab, { text: n.was, from: noteText(n.tab) })]);
  }
  function endNotes() { if (noting) { leaveNotes(); draw(); } }
  function typedNotes(t) {
    grow(t); noting.text = t.value; setNote(noting.tab, t.value);
    noting.on = P.type(noteOp(noting.tab, { text: t.value, over: noting.over, on: noting.on })).id;
  }
  function grow(t) { if (!CSS.supports("field-sizing", "content")) { t.style.height = "auto"; t.style.height = t.scrollHeight + "px"; } }
  function put(text) { document.execCommand("insertText", false, text); }      // through the browser, so its own Ctrl+Z still works. In a line too
  function noteKey(e) {
    var t = e.target, v = t.value, a = t.selectionStart, b = t.selectionEnd, from = v.lastIndexOf("\n", a - 1) + 1, before = v.slice(from, a), lead = /^\t*(?:\u2022 )?/.exec(v.slice(from))[0];
    if (e.key === "Escape") { e.preventDefault(); endNotes(); }
    else if (e.key === "Tab") { e.preventDefault(); shiftNotes(t, e.shiftKey); }
    else if (e.key === " " && a === b && /^\t*[-*]$/.test(before)) { e.preventDefault(); t.setSelectionRange(a - 1, a); put("\u2022 "); }
    else if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && lead && a - from >= lead.length) {
      e.preventDefault();
      if (a === b && /\u2022/.test(lead) && v.slice(from).split("\n")[0] === lead) { t.setSelectionRange(from, from + lead.length); document.execCommand("delete"); }   // Enter on an empty bullet ends the list
      else put("\n" + lead);
    }
  }
  function shiftNotes(t, out, line) {           // line: the phone's button, which always means the whole line
    var v = t.value, a = t.selectionStart, b = t.selectionEnd, from = v.lastIndexOf("\n", a - 1) + 1, to = v.indexOf("\n", b > a && v[b - 1] === "\n" ? b - 1 : b); if (to < 0) to = v.length;
    var was = v.slice(from, to);
    if (!out && !line && a === b && v.slice(from, a).trim() && !/^\t*\u2022 /.test(was)) { put("\t"); return; }      // in the middle of a sentence: just a tab
    var now = was.split("\n").map(function (x) { return out ? x.replace(/^(\t| {1,4})/, "") : "\t" + x; }).join("\n"); if (now === was) return;
    t.setSelectionRange(from, to); if (now) put(now); else document.execCommand("delete");
    var first = now.split("\n")[0].length - was.split("\n")[0].length, start = Math.max(from, a + first);
    t.setSelectionRange(start, a === b ? start : b + now.length - was.length);
  }

  /* ---------------------------------------------------------------- typing, like a Google Doc */
  // {id, was: its words before, typed: the last ones typed here, or null,
  //  over and on: what they're typed over, pos: the caret, aside: what's typed
  //  goes into a line under it, since another device's words won this one,
  //  draft: a new line's add, kept back until there is something in it, added: it's new,
  //  clean: no typing here for the browser's own Ctrl+Z to take back}
  var edit = null, pressed = false;
  function editor() { return root.querySelector(".ln.ed .tx"); }
  function startEdit(id, pos, draft) {
    if (edit && edit.id !== id) endEdit();
    leaveNotes(); pickNone(); var o = P.over(id);
    if (!edit) edit = { id: id, was: draft ? "" : S.rows[id].text, typed: null, over: o.over, on: o.on, draft: draft || null, added: false, made: untouched(S.rows[id]), clean: true };
    edit.pos = pos; edit.place = true; draw();
  }
  function newLine(to, after) {
    endEdit(); var o = { kind: "add", line: P.newId(), text: "", to: waits(to), after: after };
    if (to.place === "sub") makeRoom(to.parent);
    P.apply(S, o); startEdit(o.line, 0, o);
  }
  function setText(text) {
    S.rows[edit.id].text = edit.typed = text; S.rows[edit.id].own = 1;
    if (!edit.draft) { edit.on = P.type({ kind: "text", line: edit.id, text: text, over: edit.over, on: edit.on }).id; return; }
    edit.draft.text = text; if (!text.trim()) return;
    edit.on = P.push(edit.draft, true).id; edit.draft = null; edit.added = true;
    if (edit.rule) P.push({ kind: "rule", line: edit.id, set: edit.rule });
  }
  /* Undo for what was typed. `from` is what was typed here, not the line's
     words now: those can be another device's, and Undo leaves them alone. */
  function untype(e, from) { var o = { kind: "text", line: e.id, text: e.was, from: from }; if (e.made) o.own = 0; return o; }
  function rememberTyped(e) { if (e.typed !== null && e.typed !== e.was) remember([untype(e, e.typed)]); }
  /* Keep what was typed. A line left empty goes away. */
  function endEdit() {
    if (!edit) return; var e = edit; edit = null; P.settle(); if (e.held || e.aside) refresh();      // it showed something else than the list has
    if (e.draft) { delete S.rows[e.id]; delete S.rules[e.id]; return; }
    var row = S.rows[e.id]; if (!row) return;
    if (!row.text.trim() && !kids(e.id).length) {
      // It gets its words back first, so that Undo and Settings have them too.
      if (!e.added && e.typed !== null) { var words = { kind: "text", line: e.id, text: e.was, over: e.over, on: e.on }; if (e.made) words.own = 0; P.push(words); P.apply(S, words); }
      var o = P.push({ kind: "remove", line: e.id, seen: seenAt(e.id) }); P.apply(S, o);
      if (!e.added) { remember([{ kind: "restore", undoes: o.id, closed: o.closed || [] }]); toast("Deleted", true); }
    } else if (e.added) remember((e.rule ? [{ kind: "rule", line: e.id, set: P.newRule() }] : []).concat({ kind: "remove", line: e.id }));
    else rememberTyped(e);
  }
  function stopEdit() { if (edit) { endEdit(); draw(); } }
  function focusEdit() {
    var t = editor(), on = document.activeElement; if (!t || !edit.place && on !== document.body) return;      // it has the caret, or it was just left for another box
    if (document.activeElement !== t) t.focus({ preventScroll: true });
    setCaret(t, edit.pos); edit.place = false; t.closest(".ln").scrollIntoView({ block: "nearest" }); inSight();
  }
  /* While the keyboard is up: clear of it, and of the address and the bar that
     Safari draws over the 66 points above it. */
  function inSight() {
    if (!document.body.classList.contains("kb")) return;
    var t = edit ? editor() : noting ? $("notes") : document.activeElement, box = t && t.closest(".wrap, .set"); if (!box) return;
    var at = t.id === "notes" ? penBox(t) : (t.closest(".ln") || t).getBoundingClientRect(), top = box.getBoundingClientRect().top + 34, end = document.body.getBoundingClientRect().top + visualViewport.height - 66;
    if (at.bottom > end) box.scrollTop += at.bottom - end; else if (at.top < top) box.scrollTop -= top - at.top;
  }
  /* Where the caret is in Notes. A text box doesn't tell, so its words up to
     there are measured in a box just like it. */
  function penBox(t) {
    var all = t.getBoundingClientRect(), copy = el("div", "nt pen", t.value.slice(0, t.selectionEnd) + "\u200b"); copy.style.width = all.width + "px";
    document.body.append(copy); var tall = copy.getBoundingClientRect().height; copy.remove();
    return { top: all.top + tall - 21, bottom: all.top + tall };
  }
  function setCaret(t, pos) {
    var s = getSelection(), r = document.createRange(), node = t.firstChild;
    if (node) r.setStart(node, Math.min(pos, node.length)); else r.setStart(t, 0);
    r.collapse(true); s.removeAllRanges(); s.addRange(r);
  }
  function caret(t) { var s = getSelection(); if (!s.rangeCount) return 0; var r = document.createRange(); r.selectNodeContents(t); r.setEnd(s.getRangeAt(0).endContainer, s.getRangeAt(0).endOffset); return r.toString().length; }
  function atEdge(t, dir) { var s = getSelection(); if (!s.rangeCount) return true; var c = s.getRangeAt(0).getClientRects()[0], b = t.getBoundingClientRect(); return !c || (dir < 0 ? c.top - b.top < 9 : b.bottom - c.bottom < 9); }
  function rewrite(text, pos) { var t = editor(); t.textContent = text; setText(text); edit.pos = pos; setCaret(t, pos); }
  function panelOf(id) { var x = root.querySelector('.ln[data-id="' + id + '"]'); return x && x.closest(".panel"); }
  function shown() { return Array.from(root.querySelectorAll(".ln[data-id]:not(.done)")).map(function (x) { return x.dataset.id; }); }
  function hop(dir) { var all = shown(), i = all.indexOf(edit.id) + dir; while (all[i] && S.rows[all[i]].cal) i += dir; if (all[i]) startEdit(all[i], dir < 0 ? 1e6 : 0); }

  /* These work on the line being typed in, or on the lines picked. */
  function indent(ids, out) {
    var any = false;
    act(function () {
      (out ? ids.slice().reverse() : ids).forEach(function (id) {
        var row = S.rows[id], move = { kind: "move", line: id };
        if (out) { if (row.place !== "sub") return; var up = S.rows[row.parent]; move.to = P.placeOf(up); if (move.to.day) move.to.day = P.shownOn(up.day); move.after = up.id; }
        else {
          var all = siblings(row), over = all[all.indexOf(row) - 1]; if (!over) return;
          var under = kids(over.id); move.to = { place: "sub", parent: over.id }; move.after = under.length ? under[under.length - 1].id : null; makeRoom(over.id);
        }
        any = true; op(move);
      });
    });
    return any;
  }
  function shift(ids, dir) {                    // up or down one place, past the end of a part into the next
    var rows = ids.map(function (id) { return S.rows[id]; }), all = siblings(rows[0]), to = P.placeOf(rows[0]);
    if (rows.some(function (r) { return all.indexOf(r) < 0; })) return;
    var first = all.indexOf(rows[0]), last = all.indexOf(rows[rows.length - 1]), other = dir < 0 ? all[first - 1] : all[last + 1];
    if (to.day) to.day = P.shownOn(to.day);
    act(function () {
      if (other) { op({ kind: "move", line: other.id, to: to, after: dir < 0 ? rows[rows.length - 1].id : first ? all[first - 1].id : null }); return; }
      if (to.place !== "day") return;
      var p = P.PARTS.indexOf(to.part) + dir; if (p < 0 || p > 3) return;
      to.part = P.PARTS[p]; var there = P.linesIn(S, to), after = dir < 0 && there.length ? there[there.length - 1].id : null;
      ids.forEach(function (id) { op({ kind: "move", line: id, to: to, after: after }); after = id; });
    });
  }
  /* On the line being typed in: the typing so far is one step for Undo, this
     is the next, and typing goes on. */
  function onEdit(fn) {
    var id = edit.id, pos = edit.pos, draft = edit.draft;
    if (draft) {                                // nothing in it yet, so there's nothing to save: just put it elsewhere
      var before = hist.length, row = S.rows[id], push = P.push; P.push = function (o) { return o; };
      try { fn([id]); } finally { P.push = push; } hist.length = Math.min(hist.length, before);
      var now = P.where(S, row); draft.to = now.to; if (draft.to.day) draft.to.day = P.shownOn(draft.to.day); draft.after = now.after;
    } else {
      if (!S.rows[id].text.trim()) return;      // emptied: it goes away when the caret leaves it
      endEdit(); fn([id]);
    }
    startEdit(id, pos, draft);
  }

  function enter(t, pos) {
    var id = edit.id, row = S.rows[id], text = t.textContent, to = P.placeOf(row); if (to.day) to.day = P.shownOn(to.day);
    if (!text.trim()) { if (row.place === "sub") onEdit(function (ids) { indent(ids, true); }); else stopEdit(); return; }
    if (!pos) { var where = P.where(S, row); newLine(to, where.after); return; }       // at the start: a new line above
    var head = text.slice(0, pos).trim(), rest = text.slice(pos).trim(), after = id;
    if (kids(id).length && !isFolded(id)) { to = { place: "sub", parent: id }; after = null; }
    if (!rest) { if (head !== text) rewrite(head, pos); newLine(to, after); return; }
    if (to.place === "backlog") to.day = row.day;          // both halves have waited as long
    var line = P.newId(), over = edit.over, on = edit.on; endEdit(); S.rows[id].text = text;      // these words, wherever they went, are the ones to split
    act(function () { op({ kind: "text", line: id, text: head, over: over, on: on }); op({ kind: "add", line: line, text: rest, to: to, after: after }); });
    startEdit(line, 0);
  }
  function editKey(e, t) {
    var pos = edit.pos = caret(t), id = edit.id, text = t.textContent, mod = e.ctrlKey || e.metaKey;
    function take() { e.preventDefault(); }
    if (e.isComposing) return;
    if (e.key === "Escape") { take(); stopEdit(); }
    else if (isUndo(e)) { if (edit.clean) { take(); undoHere(); } }
    else if (e.key === "Enter" && mod) { take(); if (edit.draft) stopEdit(); else check([id]); }
    else if (e.key === "Enter") { take(); enter(t, pos); }
    else if (e.key === "Tab") { take(); onEdit(function (ids) { indent(ids, e.shiftKey); }); }
    else if (e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown")) { take(); onEdit(function (ids) { shift(ids, e.key === "ArrowUp" ? -1 : 1); }); }
    else if (e.shiftKey && (e.key === "ArrowUp" && atEdge(t, -1) || e.key === "ArrowDown" && atEdge(t, 1)) && !edit.draft && view !== "set") { take(); endEdit(); pick(id, id); pickMore(e.key === "ArrowUp" ? -1 : 1); }
    else if (e.key === "ArrowUp" && !e.shiftKey && atEdge(t, -1)) { take(); hop(-1); }
    else if (e.key === "ArrowDown" && !e.shiftKey && atEdge(t, 1)) { take(); hop(1); }
    else if (e.key === "Backspace" && !pos && getSelection().isCollapsed && !kids(id).length) {
      var all = shown(), before = all[all.indexOf(id) - 1];
      if (!text) { take(); endEdit(); if (before && !S.rows[before].cal) startEdit(before, 1e6); else draw(); return; }
      if (!before || S.rows[before].cal || panelOf(before) !== panelOf(id)) return;      // not into another day or list
      take(); var had = S.rows[before].text; endEdit();                    // at the start: join the line above
      act(function () { op({ kind: "text", line: before, text: had + " " + text }); op({ kind: "remove", line: id }); });
      startEdit(before, had.length + 1);
    }
    else if (mod && e.key.toLowerCase() === "b") {
      take(); var s = String(getSelection()); if (s) put("**" + s + "**");
    }
  }
  function paste(e) {
    var tree = pasted(e.clipboardData), one = e.clipboardData.getData("text/plain");
    if (!tree) { if (/[\r\n]/.test(one)) { e.preventDefault(); put(one.replace(/\s*[\r\n]\s*/g, " ").trim()); } return; }       // one line with a line break after it, as Excel copies a cell
    e.preventDefault();
    var id = edit.id, row = S.rows[id], to = P.placeOf(row), empty = !row.text.trim() && !kids(id).length, after = empty ? P.where(S, row).after : id, n = 0;
    if (to.day) to.day = P.shownOn(to.day);
    endEdit();                                  // an empty line goes away: what's pasted takes its place
    act(function () { n = lay(tree, to, after); });
    draw(); toast("Pasted " + n + " line" + (n > 1 ? "s" : ""), true);
  }
  /* A bulleted list from Google Docs (or any page), or indented text, to
     [[words, [the ones under it]], ...]. */
  function pasted(data) {
    var html = data.getData("text/html"), rows = [];
    if (/<li/i.test(html)) new DOMParser().parseFromString(html, "text/html").querySelectorAll("li").forEach(function (li) {
      var level = +li.getAttribute("aria-level") || 0;
      if (!level) for (var p = li.parentElement; p; p = p.parentElement) if (/^(UL|OL)$/.test(p.tagName)) level++;
      var t = inline(li, false).replace(/\s+/g, " ").replace(/\*\*\*\*/g, "").trim(); if (t) rows.push([level, t]);
    });
    else {
      var lines = data.getData("text/plain").replace(/\r/g, "").split("\n").filter(function (x) { return x.trim(); }); if (lines.length < 2) return null;
      lines.forEach(function (x) { rows.push([/^[ \t]*/.exec(x)[0].replace(/\t/g, "    ").length, x.trim().replace(/^[-*\u2022\u25CB\u25CF\u25A0] +/, "")]); });
    }
    if (!rows.length) return null;
    var top = [], stack = [];
    rows.forEach(function (r) { while (stack.length && stack[stack.length - 1][0] >= r[0]) stack.pop(); var x = [r[1], []]; (stack.length ? stack[stack.length - 1][1] : top).push(x); stack.push([r[0], x[1]]); });
    return top;
  }
  P.pasted = pasted;
  function inline(node, bold) {
    var out = "";
    node.childNodes.forEach(function (c) {
      if (c.nodeType === 3) { out += c.data; return; }
      if (c.nodeType !== 1 || /^(UL|OL)$/.test(c.tagName)) return;
      if (c.tagName === "BR") { out += " "; return; }
      if (c.tagName === "A" && /^https?:/.test(c.getAttribute("href") || "")) { var u = c.getAttribute("href"), t = c.textContent.trim(); out += t === u || !t ? u : "[" + t + "](" + u + ")"; return; }
      // Read from the text: this page's style-src keeps c.style empty.
      var w = (/font-weight:\s*(\w+)/.exec(c.getAttribute("style")) || [])[1], b = !bold && (w ? +w >= 600 || w === "bold" : /^(B|STRONG)$/.test(c.tagName)), t2 = inline(c, bold || b);
      out += b && t2.trim() ? "**" + t2.trim() + "**" + (/\s$/.test(t2) ? " " : "") : t2;
    });
    return out;
  }

  /* ---------------------------------------------------------------- picking several lines: Shift+click, Shift+Up and Down */
  var sel = { ids: [], from: null, to: null };
  function pick(from, to) {
    var all = shown(), a = all.indexOf(from), b = all.indexOf(to); if (a < 0 || b < 0) return pickNone();
    sel = { ids: all.slice(Math.min(a, b), Math.max(a, b) + 1), from: from, to: to };
    if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur();
    getSelection().removeAllRanges(); draw();
  }
  function pickMore(dir) { var all = shown(), to = all[all.indexOf(sel.to) + dir]; if (to) { pick(sel.from, to); root.querySelector('[data-id="' + to + '"]').scrollIntoView({ block: "nearest" }); } }
  function pickNone() { if (sel.ids.length) sel = { ids: [], from: sel.from, to: null }; }
  /* The picked lines that aren't under another picked one. mine: as if the
     calendar's weren't picked. */
  function tops(mine) {
    function counts(id) { return sel.ids.indexOf(id) >= 0 && !!S.rows[id] && !(mine && S.rows[id].cal); }
    return sel.ids.filter(function (id) { for (var up = S.rows[id]; up && up.parent; up = S.rows[up.parent]) if (counts(up.parent)) return false; return counts(id); });
  }
  function drawPicked() {
    sel.ids = sel.ids.filter(function (id) { return S.rows[id] && S.rows[id].state === "open"; });
    var bar = $("picked"); bar.hidden = !sel.ids.length; bar.firstElementChild.textContent = sel.ids.length + (sel.ids.length === 1 ? " line" : " lines");
  }
  function pickKey(e) {
    var ids = tops(), mod = e.ctrlKey || e.metaKey, up = e.key === "ArrowUp", down = e.key === "ArrowDown";
    function again(fn) { var from = sel.from, to = sel.to; fn(); draw(); pick(from, to); }
    if (e.key === "Escape") { pickNone(); draw(); }
    else if (e.key === "Enter" && mod) check(ids);
    else if (e.key === "Delete" || e.key === "Backspace") removePicked();
    else if (e.key === "Tab") again(function () { indent(ids, e.shiftKey); });
    else if (e.altKey && (up || down)) again(function () { shift(ids, up ? -1 : 1); });
    else if (e.shiftKey && (up || down)) pickMore(up ? -1 : 1);
    else return;
    e.preventDefault();
  }
  function picked() {                           // as text and as a list, so a Google Doc, or Pulse itself, gets the levels too
    var plain = [], html = "";
    function depth(id) { var n = 0; for (var r = S.rows[id]; r.parent && sel.ids.indexOf(r.parent) >= 0; r = S.rows[r.parent]) n++; return n; }
    sel.ids.forEach(function (id) { var d = depth(id), li = el("li"); li.setAttribute("aria-level", d + 1); format(li, S.rows[id].text, S.rows[id].cal); li.querySelectorAll("button").forEach(function (b) { b.remove(); }); plain.push("\t".repeat(d) + S.rows[id].text); html += "<ul>".repeat(d + 1) + li.outerHTML + "</ul>".repeat(d + 1); });
    return { "text/plain": plain.join("\n"), "text/html": html };
  }
  function copyPicked(e) {
    if (!sel.ids.length || edit) return; e.preventDefault();
    var data = picked(); for (var type in data) e.clipboardData.setData(type, data[type]); toast("Copied");
  }

  /* ---------------------------------------------------------------- dragging, by the dots before a line */
  function drag(id) {
    endEdit(); draw(); if (!here(id)) return;
    dragging = true; document.body.classList.add("dragging");
    var row = S.rows[id], ghost = el("div", "ghost", row.text.replace(/\*\*/g, "")), bar = el("div", "drop"), to = null, lit = null, inside = [id].concat(P.under(S, id)); document.body.append(ghost, bar); bar.hidden = true;
    function light(b) { if (lit) lit.classList.remove("lit"); lit = b; if (lit) lit.classList.add("lit"); }
    function line(x, y, w) { bar.hidden = false; bar.style.left = x + "px"; bar.style.top = y + "px"; bar.style.width = w + "px"; }
    function move(e) {
      ghost.style.left = e.clientX + 12 + "px"; ghost.style.top = e.clientY + 8 + "px"; to = null; bar.hidden = true;
      var over = document.elementFromPoint(e.clientX, e.clientY), ln = over && over.closest(".ln[data-id]"), part = over && over.closest("[data-day]"), up = view === "week" && over && over.closest('#strip button, .tab[value=""]');
      var send = up && (up.classList.contains("tab") ? "backlog" : up.dataset.key);             // the first tab: Backlog may not be in view
      if (up && send === (row.place === "day" ? P.shownOn(row.day) : row.place)) up = null;     // it's there already
      light(up); if (up) { to = { send: send }; return; }
      if (ln && inside.indexOf(ln.dataset.id) >= 0) return;     // over itself or a line under it: it stays where it is
      if (ln) { var b = ln.getBoundingClientRect(), after = e.clientY > b.top + b.height / 2; to = { line: ln.dataset.id, after: after }; line(b.left + 14, (after ? b.bottom : b.top) - 1, b.width - 14); }
      else if (part && part.dataset.day !== "later") { var q = part.getBoundingClientRect(); to = { day: part.dataset.day, part: part.dataset.p, end: part.classList.contains("panel") }; line(q.left, q.bottom, q.width); }
    }
    function esc(e) { if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); drop(null); } }
    function drop(e) {                          // on Esc, or when the browser broke it off, the line stays where it was
      if (!e || e.type !== "pointerup") to = null;
      removeEventListener("pointermove", move); removeEventListener("pointerup", drop); removeEventListener("pointercancel", drop); removeEventListener("keydown", esc, true);
      document.body.classList.remove("dragging"); ghost.remove(); bar.remove(); light(null); dragging = false; refresh();
      row = S.rows[id]; if (to && to.send) { if (isOpen(id)) sendTo([id], to.send); else draw(); return; }
      var by = to && to.line && S.rows[to.line];
      // Another device may have put that line under this one during the drag: then nothing moves.
      for (var up = by; up; up = up.parent && S.rows[up.parent]) if (up === row) to = null;
      if (to && row && (by || !to.line)) act(function () {
        var place = by ? P.placeOf(by) : to.day === "backlog" ? { place: "backlog" } : { place: "day", day: to.day, part: to.part };
        if (place.day) place.day = P.shownOn(place.day);
        var there = P.linesIn(S, place).filter(function (r) { return r !== row; }), i = by ? there.indexOf(by) + (to.after ? 1 : 0) : to.end ? there.length : 0;
        op({ kind: "move", line: id, to: place, after: i ? there[i - 1].id : null });
      });
      draw();
    }
    addEventListener("pointermove", move); addEventListener("pointerup", drop); addEventListener("pointercancel", drop); addEventListener("keydown", esc, true);
  }

  /* ---------------------------------------------------------------- repeats: from Settings, and from the menu of a line */
  P.setRule = function (id, set) {
    if (edit && edit.id === id && edit.draft) {           // picked before the line was typed: it goes along with the first word
      edit.rule = Object.assign(edit.rule || {}, set); P.apply(S, { kind: "rule", line: id, set: set }); edit.place = true; draw(); return;
    }
    endEdit(); if (S.rows[id]) act(function () { op({ kind: "rule", line: id, set: set }); }); draw();
  };
  /* When a part of the day ends: name is one of P.ENDS. The lines with a time that
     were in the part it said go along to the one it says now. A repeat's stay:
     Settings has the part they're in. Says how many went. */
  P.setEnd = function (name, to) {
    var was = Object.assign({}, S.ends), n = 0; endEdit();
    act(function () {
      op({ kind: "ends", set: { [name]: to } });
      Object.keys(S.rows).map(function (id) { return S.rows[id]; }).sort(P.inOrder).forEach(function (row) {
        var time = P.timeOf(row.text); if (!time || row.state !== "open" || row.place !== "day" || row.parent || row.series && !row.cal) return;
        var part = P.partAt(row.day, time, S.ends); if (part === row.part || row.part !== P.partAt(row.day, time, was)) return;
        var there = { place: "day", day: row.day, part: part }; op({ kind: "move", line: row.id, to: there, after: spot(there, row.text, row.id) }); n++;
      });
    });
    draw(); return n;
  };
  P.newRepeat = function () { var all = P.linesIn(S, { place: "rule" }); newLine({ place: "rule" }, all.length ? all[all.length - 1].id : null); };
  P.removeRepeat = function (id) {
    if (edit && edit.id === id && edit.draft) { stopEdit(); return; }
    endEdit(); if (S.rows[id]) act(function () { op({ kind: "remove", line: id }); }); draw(); toast("It doesn't repeat anymore. What's on today stays", true);
  };
  /* A new repeat, with the lines under it as {text, id, subs}. */
  function addRepeat(text, subs) {
    var all = P.linesIn(S, { place: "rule" }), made = { text: text, id: P.newId() };
    op({ kind: "add", line: made.id, text: text, to: { place: "rule" }, after: all.length ? all[all.length - 1].id : null });
    (function below(from, into) {
      var after = null;
      into.subs = from.map(function (x) { after = op({ kind: "add", line: P.newId(), text: x[0], to: { place: "sub", parent: into.id }, after: after }).line; var one = { text: x[0], id: after }; below(x[1], one); return one; });
    })(subs, made);
    return made;
  }
  P.addRepeat = addRepeat;
  P.treeOf = function (id) { return [S.rows[id].text, kids(id).map(function (k) { return P.treeOf(k.id); })]; };
  /* Change when a line repeats, or make it: the line itself becomes the first one. */
  function repeat(id, set) {
    endEdit(); var row = S.rows[id], like = row && repeatOf(row); if (!row) return;
    act(function () {
      if (like) { op({ kind: "rule", line: like.id, set: set }); return; }
      if (row.place !== "day") { var to = landing(today, row.text); op({ kind: "move", line: id, to: to, after: spot(to, row.text, id) }); }
      var made = addRepeat(row.text, P.treeOf(id)[1]), subs = {};
      (function pair(from, like) { kids(from).forEach(function (k, i) { subs[k.id] = like.subs[i].id; pair(k.id, like.subs[i]); }); })(id, made);
      op({ kind: "rule", line: made.id, set: set, first: id, subs: subs });
    });
    draw(); toast("It repeats now. The coming days are filled in", true);
  }
  function stopRepeating(id) {                  // from a line: that one stays
    endEdit(); var row = S.rows[id], like = row && repeatOf(row); if (!like) return;
    var with_ = [id].concat(P.under(S, id)).filter(function (k) { return untouched(S.rows[k]) && S.rows[k].state === "open"; });
    act(function () { if (with_.length) op({ kind: "rule", line: like.id, set: {}, apart: with_ }); op({ kind: "remove", line: like.id }); });
    draw(); toast("It stops repeating. This one stays", true);
  }
  function repeatMenu(m, id, day) {
    var row = S.rows[id], on = day === "backlog" ? today : day === "later" ? row.day : day, like = repeatOf(row), w = P.dow(on), d = +on.slice(8, 10), nth = Math.ceil(d / 7), part = /^[mde]$/.test(row.part) ? row.part : "m";
    function days(rule) { var all = {}; rule.slots.forEach(function (s) { s[2].forEach(function (x) { all[x] = 1; }); }); return Object.keys(all).join(); }
    /* The same days, at whatever time. Asked again on the click: another device
       may have changed it while the menu was open. */
    function isNow(rule) {
      var line = S.rows[id], from = line && repeatOf(line), now = from && S.rules[from.id];
      if (!now || now.how !== rule.how) return false;
      if (!P.isMonthly(rule)) return days(now) === days(rule) && (rule.how === "week" || P.slotsOn(now, on).length > 0);
      return rule.how === "last" || (rule.how === "day" ? now.month_day === rule.month_day : now.month_nth === rule.month_nth && now.month_wd === rule.month_wd);
    }
    function to(name, set) {
      var b = el("button", "", name), rule = Object.assign({ how: "week", starts: null, month_part: part, slots: [[part, "", [w]]] }, set); b.type = "button"; m.append(b);
      if (isNow(rule)) { b.className = "on"; b.setAttribute("aria-current", "true"); }
      b.onclick = function () { closeMenu(); if (!isNow(rule)) repeat(id, rule); };      // picking what it is already would only lose its times
    }
    m.append(el("b", "", like ? "It repeats. Change to" : "Repeat"));
    to("Every day", { slots: [[part, "", [0, 1, 2, 3, 4, 5, 6]]] }); to("Weekdays", { slots: [[part, "", [0, 1, 2, 3, 4]]] }); to("Every " + DAYS[w], {});
    to("Every other " + DAYS[w] + ", starting " + md(on), { how: "week2", starts: on }); to("Monthly, on day " + d, { how: "day", month_day: d });
    to("Monthly, " + (nth > 4 ? "last" : ["1st", "2nd", "3rd", "4th"][nth - 1]) + " " + DAYS[w], { how: "nth", month_nth: nth > 4 ? -1 : nth, month_wd: w });
    if (P.plus(on, 1).slice(8) === "01") to("Monthly, last day", { how: "last" });
    if (!like) return;
    var stop = el("button", "", "Stop repeating"), more = el("button", "", "Open in Settings"); stop.type = more.type = "button"; m.append(stop, more);
    stop.onclick = function () { closeMenu(); stopRepeating(id); };
    more.onclick = function () { closeMenu(); show("set", like.id); var x = root.querySelector('[data-rule="' + like.id + '"]'); if (x) x.scrollIntoView({ block: "center" }); };
  }

  /* ---------------------------------------------------------------- the menu, and the message at the bottom */
  function menu(at, ids, day) {
    closeMenu(); stopEdit(); ids = ids.filter(here); if (!ids.length) return;
    var m = el("div", "menu"), row = el("div", "mv"), date = el("input"), other = el("label", "", "Another day ");
    m.append(el("b", "", (ids.length === 1 ? S.rows[ids[0]].text.replace(/\*\*/g, "") : ids.length + " lines") + ": move to"));
    function to(name, day) { var b = el("button", "", name); b.type = "button"; b.onclick = function () { closeMenu(); sendTo(ids, day); }; row.append(b); }
    week().forEach(function (d) { if (d !== day) to(d === today ? "Today" : nice(d), d); }); if (day !== "backlog") to("Backlog", "backlog");
    date.type = "date"; date.min = today; date.max = "2099-12-31"; date.setAttribute("aria-label", "Another day");
    var go = el("button", "", "Move"); go.type = "button"; go.onclick = function () { if (date.value >= date.min && date.value <= date.max) { closeMenu(); sendTo(ids, date.value); } };
    date.onkeydown = function (e) { if (e.key === "Enter") { e.preventDefault(); go.onclick(); } };
    other.append(date, go); m.append(row, other); if (ids.length === 1 && S.rows[ids[0]].place === "backlog") ageBox(m, ids[0]);
    if (ids.length === 1) {
      var under = el("button", "", "Add a line under it"), del = el("button", "", "Delete"); under.type = del.type = "button";
      under.onclick = function () { closeMenu(); var k = kids(ids[0]); newLine({ place: "sub", parent: ids[0] }, k.length ? k[k.length - 1].id : null); };
      var line = S.rows[ids[0]];
      if (line.cal) {
        // Its own series, also for a note's line: that can be under another event by now.
        var many = !!line.series && line.series !== line.id, away = el("button", "", P.isNote(line) ? "Hide this line from Pulse " + (many ? "every time, " : "") + "for good" : many ? "Hide all of these from Pulse for good" : "Hide this one from Pulse for good"); away.type = "button";
        away.onclick = function () { closeMenu(); hide(line.id); }; m.append(under, el("b", "", "Your Google Calendar is not changed"), away);
      } else { del.onclick = function () { closeMenu(); remove(ids); }; m.append(under, del); if (line.place !== "sub") repeatMenu(m, ids[0], day); }      // a line under another repeats along with that one
    }
    showMenu(m, at);
  }
  function showMenu(m, at) {
    m.id = "menu"; document.body.append(m); m.style.left = Math.max(4, Math.min(at.left, innerWidth - m.offsetWidth - 8)) + "px"; m.style.top = Math.max(4, Math.min(at.bottom + 4, innerHeight - m.offsetHeight - 8)) + "px";
  }
  function closeMenu() { var m = $("menu"); if (m) m.remove(); }
  /* How long a line has been in Backlog, to change: it counts from there. What's
     done here at one time is one step for Undo. */
  function ageBox(m, id) {
    var box = el("div", "agebox"), x = el("input"), step = null, day = S.rows[id].day;
    function set(day) {
      if (!isOpen(id) || S.rows[id].place !== "backlog" || S.rows[id].day === day) return;
      act(function () { op({ kind: "move", line: id, to: { place: "backlog", day: day }, after: P.where(S, S.rows[id]).after }); });
      if (step && hist[hist.length - 2] === step) hist.pop(); else step = hist[hist.length - 1]; draw();
    }
    function days(n) { set(P.plus(today, -n)); }
    function to(into, name, title, fn) { var b = el("button", "", name); b.type = "button"; if (title) b.setAttribute("aria-label", title); b.onclick = fn; into.append(b); }
    if (day === null) { to(m, "Count the days", "", function () { closeMenu(); days(0); }); return; }
    function by(n) { return function () { x.value = Math.min(999, Math.max(0, (+x.value || 0) + n)); days(+x.value); }; }
    x.value = waited(S.rows[id]); x.maxLength = 3; x.inputMode = "numeric"; x.setAttribute("aria-label", "Days waiting");
    x.oninput = function () { if (/^\d+$/.test(x.value)) days(+x.value); };
    x.onfocus = function () { x.select(); };
    x.onkeydown = function (e) { if (e.key === "Enter") { e.preventDefault(); closeMenu(); } };
    box.append("Days waiting"); to(box, "\u2212", "One day less", by(-1)); box.append(x); to(box, "+", "One day more", by(1)); m.append(box);
    to(m, "Don't count the days", "", function () { closeMenu(); set(null); toast("Its days aren't counted anymore", true); });
  }
  function ageMenu(at, id) {
    closeMenu(); stopEdit(); if (!here(id)) return;
    var m = el("div", "menu"); m.append(el("b", "", plain(S.rows[id].text))); ageBox(m, id); showMenu(m, at); if (!touch) m.querySelector("input").focus();
  }
  var toastT = 0;
  function toast(text, canUndo, ms) {
    hideToast(); var t = el("div", "toast"); t.id = "toast"; t.setAttribute("role", "status"); t.append(text);
    if (canUndo) { var b = el("button", "", "Undo"); b.type = "button"; b.title = "Undo (Ctrl+Z)"; b.onclick = undo; t.append(b); }
    document.body.append(t); toastT = setTimeout(hideToast, ms || (canUndo ? P.stay : Math.max(2500, text.length * 60)));
  }
  function hideToast() { clearTimeout(toastT); var t = $("toast"); if (t) t.remove(); }
  P.toast = toast;
  /* What the server wouldn't do is taken back on the page, so say why. */
  P.lost = function (all) {
    var kind = all[0].op.kind, some = all.filter(function (x) { return x.op.kind === kind; }), row = S.rows[some[0].op.line], words = row ? plain(row.text) : "A line";
    if (words.length > 50) words = words.slice(0, 47) + "...";
    var says = (some.length > 1 ? some.length + " lines" : words) + " couldn't be " + { move: "moved", check: "checked off", remove: "deleted" }[kind] + ": " + some[0].why;
    if (document.hidden) document.addEventListener("visibilitychange", function () { toast(says); }, { once: true }); else toast(says);
  };
  function copy(text, b) { navigator.clipboard.writeText(text).then(function () { b.textContent = "Copied"; }, function () { toast("The browser didn't allow copying"); }); }

  P.copy = copy;

  /* ---------------------------------------------------------------- search: the open lines, wherever they are, and Notes */
  var hits = [], hitAt = 0, flash = "", flashT = 0, MOST = 30;
  function unnamed(text) { return text.replace(new RegExp(NAMED, "g"), "$1"); }        // [words](address): the words
  function plain(text) { return unnamed(text.replace(/\*\*/g, "")); }
  /* In the order they're on the page, then the ones past the days shown. Of a
     repeat, only the next one: the same line is on many days. */
  function search(query) {
    var words = query.toLowerCase().split(/\s+/).filter(Boolean); if (!words.length) return [];
    var l = sorted(), out = [], seen = {}, listed = {};
    function walk(row, at, over) {
      var text = row.text.toLowerCase().replace(/\*\*/g, ""), again = untouched(row) && seen[row.series];
      listed[row.id] = 1;
      // One just checked off stays on the page a few seconds: not one to find,
      // nor to stand for its repeat.
      if (row.state === "open" && !again && words.every(function (w) { return text.indexOf(w) >= 0; })) {
        if (untouched(row)) seen[row.series] = 1;
        out.push({ id: row.id, panel: at.panel, where: at.where, words: plain(row.text), under: over ? plain(over.text) : "" });
      }
      (l.sub[row.id] || []).forEach(function (x) { walk(x, at, row); });
    }
    week().forEach(function (day) { P.PARTS.forEach(function (part) { l.days[day][part].forEach(function (row) { walk(row, { panel: day, where: day === today ? "Today" : nice(day) }); }); }); });
    l.later.forEach(function (row) { walk(row, { panel: "later", where: nice(row.day) + ", " + md(row.day) }); });
    l.backlog.forEach(function (row) { walk(row, { panel: "backlog", where: "Backlog" }); });
    Object.keys(S.rows).map(function (id) { return S.rows[id]; })
      .filter(function (r) { return r.place === "day" && !r.parent && r.state === "open" && !listed[r.id]; })
      .sort(function (a, b) { return a.day < b.day ? -1 : a.day > b.day ? 1 : P.inOrder(a, b); })
      .forEach(function (row) { walk(row, { panel: "", where: nice(row.day) + ", " + md(row.day) }); });
    P.tabsOf(S).forEach(function (t) {
      var at = 0, over = [];                    // over: the line of Notes that each level is under
      noteText(t.id).split("\n").forEach(function (raw) {
        var tabs = /^\t*/.exec(raw)[0].length, says = raw.slice(tabs).replace(/^[\u2022-] /, "").trim(), text = says.toLowerCase();
        if (says) { over = over.slice(0, tabs); if (words.every(function (w) { return text.indexOf(w) >= 0; })) out.push({ note: at + tabs, tab: t.id, where: t.id ? t.name : "Notes", words: unnamed(says), under: over.filter(Boolean).pop() || "" }); over[tabs] = says; }
        at += raw.length + 1;
      });
    });
    return out;
  }
  function drawHits() {
    var box = $("hits"), query = $("find").value.trim();
    box.textContent = ""; box.hidden = !query; hits = search(query); if (!query) return;
    hitAt = Math.max(0, Math.min(hitAt, Math.min(hits.length, MOST) - 1));
    if (!hits.length) box.append(el("div", "none", "No open line or note says that"));
    hits.slice(0, MOST).forEach(function (h, i) {
      var b = el("button", i === hitAt ? "on" : ""), words = el("span", "words", h.words); b.type = "button";
      if (h.under) words.append(el("span", "up", "under " + h.under));
      b.append(words, el("span", "where", h.where)); b.onclick = function () { found(h); }; box.append(b);
    });
    if (hits.length > MOST) box.append(el("div", "none", hits.length - MOST + " more. Type a little more"));
  }
  function closeHits() { $("find").value = ""; drawHits(); }
  /* To the line: open what it's folded into, scroll there, and light it up. */
  function found(h) {
    closeHits(); $("find").blur();
    if (h.note !== undefined) { foundNote(h.note, h.tab); return; }
    if (!here(h.id)) return;
    if (!h.panel) { toast("That one is on " + h.where + ", past the days shown"); return; }
    if (view !== "week") show("week"); else { endEdit(); endNotes(); pickNone(); }
    var row = S.rows[h.id]; if (!row) return;
    if (shut[h.panel]) delete shut[h.panel];
    if (h.panel === "later" ? tab : h.panel === "backlog" && (tab || small.matches)) goTab("");
    for (var up = row.parent && S.rows[row.parent]; up; up = up.parent && S.rows[up.parent]) setFold(up.id, false);
    keepFolds(); flash = h.id; pinned = /^\d/.test(h.panel) ? h.panel : ""; draw();
    lightUp('.ln[data-id="' + h.id + '"]');
  }
  function foundNote(at, tab) {
    if (view !== "week") show("week"); else { endEdit(); endNotes(); pickNone(); }
    if (!hasTab(tab)) return; goTab(tab); flash = "note" + at; draw(); lightUp('.nv [data-at="' + at + '"]');
  }
  function lightUp(what) {
    var x = root.querySelector(what); if (x) glide(x, "center");
    clearTimeout(flashT); flashT = setTimeout(function () { flash = ""; draw(); }, 1800);
  }
  $("find").addEventListener("input", function () { hitAt = 0; drawHits(); });
  $("find").addEventListener("focus", drawHits);
  $("find").addEventListener("keydown", function (e) {
    if (e.key === "Escape") { e.preventDefault(); closeHits(); e.target.blur(); }
    else if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); hitAt += e.key === "ArrowDown" ? 1 : -1; drawHits(); var on = $("hits").querySelector(".on"); if (on) on.scrollIntoView({ block: "nearest" }); }
    else if (e.key === "Enter") { e.preventDefault(); if (hits[hitAt]) found(hits[hitAt]); }
  });
  $("hits").addEventListener("pointerdown", function (e) { e.preventDefault(); });       // the caret stays in the box
  /* On the phone the box lies over the top row while it's used. There a tap on
     something it found may take the caret away first, so it goes a moment later. */
  $("find").addEventListener("blur", function () {
    function gone() { if (document.activeElement !== $("find")) { $("hits").hidden = true; document.body.classList.remove("finding"); } }
    if (small.matches) setTimeout(gone, 250); else gone();
  });
  $("findb").onclick = function () { document.body.classList.add("finding"); $("find").placeholder = "Search lines and Notes"; $("find").focus(); };
  $("findx").onclick = function () { closeHits(); $("find").blur(); document.body.classList.remove("finding"); };

  /* The add box, on the PC: N opens it, Esc or clicking away closes it. Words
     typed in it and not added are never thrown away: clicking away leaves it
     open, and after Esc they're there the next time. */
  function quickAdd() {
    if (view !== "week") show("week");
    if (small.matches) { $("add2").focus(); return; }
    $("qa").hidden = false; $("add").focus();
  }
  P.quickAdd = quickAdd;
  $("qa").addEventListener("keydown", function (e) { if (e.key === "Escape") { e.preventDefault(); $("qa").hidden = true; lastAdded = ""; document.activeElement.blur(); } });
  $("qa").addEventListener("focusout", function () { setTimeout(function () { if (!$("qa").contains(document.activeElement) && !$("add").value && document.hasFocus()) { $("qa").hidden = true; lastAdded = ""; } }, 30); });

  /* What's typed there is kept, so it's still there after a reload, or when the
     phone let go of the app. Signing out waits until it's added or cleared. */
  var ADD = [["add", "where"], ["add2", "where2"]];
  P.draft = function () { return ($("add").value || $("add2").value).trim(); };
  function keepDraft(f) { var text = $(f[0]).value; if (text.trim()) P.write("draft", { text: text, day: $(f[1]).value }); else P.drop("draft"); }
  function readDraft() {
    var d = P.read("draft"), f = ADD[small.matches ? 1 : 0]; if (!d) return;
    $(f[0]).value = d.text; if (week().indexOf(d.day) > 0 || d.day === "backlog") $(f[1]).value = d.day;
    if (!small.matches) $("qa").hidden = false;
  }
  ADD.forEach(function (f) { f.forEach(function (id) { $(id).addEventListener("input", function () { keepDraft(f); }); }); });
  /* On the phone the box is at the top while it's typed in (pulse.css). Picking
     the day takes the caret out of it: it stays there, and gets the caret back. */
  function adding(on) { document.body.classList.toggle("adding", on); if (!on) lastAdded = ""; }
  $("add2").addEventListener("focus", function () { adding(true); });
  $("addbar").addEventListener("focusout", function () { setTimeout(function () { if (!$("addbar").contains(document.activeElement)) adding(false); }, 30); });
  $("where2").addEventListener("change", function () { if (document.body.classList.contains("adding")) $("add2").focus(); });
  $("addbar").querySelector("button").onpointerdown = function (e) { e.preventDefault(); };      // the keyboard stays up
  addEventListener("storage", function (e) {    // added in another tab: it isn't waiting here either
    if (e.key !== "pulse:draft" || e.newValue || !e.oldValue) return;
    ADD.forEach(function (f) { if ($(f[0]).value === JSON.parse(e.oldValue).text) $(f[0]).value = ""; });
  });

  /* ---------------------------------------------------------------- the list moved on: a save, another device, another tab */
  function changed() {
    var typedIn = edit && editor(), notes = noting && $("notes");
    refresh();
    if (P.erased) { edit = noting = naming = null; }
    if (edit) {
      if (P.aside && P.aside.indexOf(edit.on) >= 0) edit.aside = true;     // what's being typed went into a line of its own; it stays here until that's done
      var row = S.rows[edit.id], waits = P.waiting().some(function (o) { return o.line === edit.id && (o.kind === "text" || o.kind === "add"); });
      if (!row || row.state !== "open" && !isStruck(edit.id)) { edit = null; P.settle(); }
      else if (!edit.draft && !waits && !edit.aside && typedIn) {
        // Nothing typed here is on its way, so the line's words are the server's.
        if (row.text !== typedIn.textContent) { edit.pos = slide(typedIn.textContent, row.text, caret(typedIn)); if (!edit.added) { rememberTyped(edit); edit.was = row.text; edit.typed = null; } edit.clean = true; typedIn.textContent = row.text; setCaret(typedIn, edit.pos); }
        edit.over = row.text_rev; edit.on = null;
      } else if (typedIn) row.text = typedIn.textContent;
    }
    if (noting && notes) {
      if (P.aside && P.aside.indexOf(noting.on) >= 0) noting.aside = true;
      if (!P.waiting().some(function (o) { return o.kind === "notes" && (o.tab || "") === noting.tab; }) && !noting.aside) {
        var now = noteText(noting.tab);
        if (now !== notes.value) { var a = slide(notes.value, now, notes.selectionStart), b = slide(notes.value, now, notes.selectionEnd); notes.value = noting.was = now; notes.setSelectionRange(a, b); grow(notes); }
        noting.over = P.padOf(S, noting.tab).rev; noting.on = null;
      } else setNote(noting.tab, notes.value);
    }
    draw({ hold: true });
  }
  /* Where the caret belongs once `was` has become `now`. */
  function slide(was, now, pos) {
    var a = 0, most = Math.min(was.length, now.length); while (a < most && was[a] === now[a]) a++;
    if (pos <= a) return pos;
    var z = 0; while (z < most - a && was[was.length - 1 - z] === now[now.length - 1 - z]) z++;
    return was.length - pos <= z ? now.length - (was.length - pos) : now.length - z;
  }
  P.busy = function () { return !!(edit || noting || naming || dragging || $("menu") || $("toast") || sel.ids.length || P.draft() && /^add2?$/.test(document.activeElement.id) || document.activeElement === $("find") || Object.keys(struck).length || view === "set"); };

  /* ---------------------------------------------------------------- clicks and keys */
  var acts = {
    check: function (b, id) { check([id]); },
    fold: function (b, id) { setFold(id, !isFolded(id)); draw(); },
    shut: function (b) { var k = b.closest(".panel").dataset.key.replace(/^d:/, ""); if (shut[k]) delete shut[k]; else shut[k] = 1; keepFolds(); fromHead(b, draw); },
    foldall: function (b) {
      var p = b.closest(".panel"), all = Array.from(p.querySelectorAll(".ln:not(.sub)")).filter(function (x) { return x.querySelector("button.fold"); }), open = all.some(function (x) { return !isFolded(x.dataset.id); });
      all.forEach(function (x) { setFold(x.dataset.id, open); }); fromHead(b, draw);
    },
    tab: function (b) { if (b.value === tab) acts.shut(b); else setTab(b.value); },
    addtab: function () { if (P.tabsOf(S).length > P.TABS_MAX) toast(P.TABS_MAX + " tabs is the most"); else nameTab(P.newId(), true); },
    tabmenu: function (b) { tabMenu(b.getBoundingClientRect()); },
    age: function (b, id) { ageMenu(b.getBoundingClientRect(), id); },
    copy: function (b, id) { copy(S.rows[id].text, b); },
    tobacklog: function (b, id) { sendTo([id], "backlog"); },
    send: function (b, id) { sendTo([id], b.dataset.to); },
    menu: function (b, id) { menu(b.getBoundingClientRect(), [id], b.closest(".panel").dataset.day); },
    newline: function (b) {
      var at = b.closest("[data-day]").dataset;                 // on top there
      newLine(at.day === "backlog" ? { place: "backlog" } : { place: "day", day: at.day, part: at.p }, null);
    },
    jump: function (b) { if (view !== "week") show("week"); jump(b.dataset.key); },
    refusedcopy: function (b) { var id = b.parentNode.dataset.id; copy(P.refused().filter(function (x) { return x.id === id; })[0].text, b); },
    refusedclose: function (b) { P.closeRefused(b.parentNode.dataset.id); draw(); }
  };
  P.acts = acts; P.op = op; P.act = act; P.endEdit = endEdit; P.kids = kids;
  P.lines = function () { return L; };
  function clicked(e) {
    var b = e.target.closest("[data-act]"), ln = e.target.closest(".ln[data-id]"), id = ln && ln.dataset.id;
    if (b) { if (acts[b.dataset.act]) acts[b.dataset.act](b, id, e); return; }
    if (e.target.closest("a") || String(getSelection()).length) return;
    if (e.target.closest(".nv")) { startNotes(e); return; }
    if (ln && ln.classList.contains("ed")) return;
    if (sel.ids.length && !e.shiftKey) { pickNone(); draw(); }
    if (!ln || !e.target.closest(".body")) return;
    if (e.shiftKey && view !== "set") { pick(sel.from || id, id); return; }
    if (ln.classList.contains("done")) return;
    if (S.rows[id].cal) {                       // on a phone, the menu: there's no other way to it
      sel.from = id; if (small.matches) menu(ln.getBoundingClientRect(), [id], ln.closest(".panel").dataset.day);
      return;
    }
    var text = S.rows[id].text, tx = ln.querySelector(".tx"), pos = spotIn(tx, text, e.clientX, e.clientY); if (tx.textContent !== text) first = pos;
    sel.from = id; startEdit(id, pos);
  }
  /* A line's stars and addresses come in with the caret and push its words
     aside. So the second click of a double-click lands on another word, and the
     one clicked first is what gets selected. */
  var first = -1;
  root.addEventListener("mousedown", function (e) {
    var pos = first, t = editor(); first = -1; if (e.detail !== 2 || pos < 0 || !t || !t.contains(e.target)) return;
    var text = t.textContent, a = /[\p{L}\p{N}_'\u2019]*$/u.exec(text.slice(0, pos))[0].length, b = /^[\p{L}\p{N}_'\u2019]*/u.exec(text.slice(pos))[0].length;
    e.preventDefault(); if (a + b) getSelection().setBaseAndExtent(t.firstChild, pos - a, t.firstChild, pos + b);
  });
  /* The buttons after a line that has no room left for them (pulse.css). */
  root.addEventListener("pointerover", function (e) {
    var ln = e.target.closest(".ln"), t = ln && ln.querySelector(".tools"); if (!t || t.contains(e.target)) return;
    var words = t.previousElementSibling.getClientRects(), end = words[words.length - 1]; if (end) t.classList.toggle("low", end.right + 8 + t.offsetWidth > ln.querySelector(".body").getBoundingClientRect().right);
  });
  root.addEventListener("click", clicked); $("strip").addEventListener("click", clicked);
  root.addEventListener("pointerdown", function (e) {
    var ln = e.target.closest(".ln[data-id]"); if (!ln) return;
    if (e.target.closest(".grip")) { e.preventDefault(); drag(ln.dataset.id); }
    else if (e.shiftKey && !ln.classList.contains("ed") && e.target.closest(".body")) { e.preventDefault(); if (edit) { sel.from = edit.id; stopEdit(); } }
  });
  root.addEventListener("input", function (e) {
    if (e.target.id === "notes") typedNotes(e.target);
    else if (e.target.matches(".ln.ed .tx")) { setText(e.target.textContent.replace(/\n/g, " ")); edit.pos = caret(e.target); edit.clean = e.inputType === "historyUndo" && e.target.textContent === edit.was; }
    inSight();
  });
  root.addEventListener("keydown", function (e) {
    if (e.target.id === "notes") noteKey(e);
    else if (e.target.id === "tabname") { if (e.key === "Enter" || e.key === "Escape") { e.preventDefault(); endNaming(e.key === "Enter"); } }
    else if (e.target.matches(".ln.ed .tx")) editKey(e, e.target);
    else if (e.target.classList.contains("nv") && e.key === "Enter") { e.preventDefault(); startNotes(); }
  });
  root.addEventListener("paste", function (e) { if (e.target.closest(".ln.ed .tx")) paste(e); });
  root.addEventListener("scroll", mark, { capture: true, passive: true });
  ["wheel", "touchstart", "pointerdown", "keydown"].forEach(function (k) { root.addEventListener(k, function () { pinned = ""; }, { capture: true, passive: true }); });
  addEventListener("resize", function () { mark(); makeWay(); });
  /* Leaving a line: a click that's on its way lands first. */
  addEventListener("pointerdown", function (e) { pressed = true; if (!e.target.closest("#menu, .tools, #keys, #picked")) closeMenu(); }, true);
  ["pointerup", "pointercancel"].forEach(function (k) { addEventListener(k, function () { pressed = false; }, true); });
  root.addEventListener("focusout", function (e) {
    var t = e.target; if (drawing) return;
    function left() {
      if (t.id === "notes") { if (noting && document.activeElement.id !== "notes" && document.hasFocus()) endNotes(); }
      else if (t.id === "tabname") { if (document.activeElement.id !== "tabname" && document.hasFocus()) endNaming(true); }
      else if (edit && t.closest(".ln") && t.closest(".ln").dataset.id === edit.id && document.activeElement !== editor()) stopEdit();
    }
    if (!t.matches("#notes, #tabname, .ln .tx")) return;
    if (pressed) addEventListener("pointerup", function () { setTimeout(left, 30); }, { once: true }); else setTimeout(left, 30);
  });
  document.addEventListener("copy", copyPicked);
  addEventListener("keydown", function (e) {
    var typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName) || edit;
    if (e.key === "Escape") closeMenu();
    if (typing || e.defaultPrevented) return;
    var plainKey = !e.ctrlKey && !e.metaKey && !e.altKey, key = e.key.toLowerCase();      // Caps Lock makes them capitals
    if (isUndo(e)) { e.preventDefault(); undo(); }
    else if (e.key === "/" && plainKey && !small.matches) { e.preventDefault(); $("find").focus(); }
    else if (sel.ids.length) pickKey(e);
    else if (key === "n" && plainKey && !e.shiftKey) { e.preventDefault(); quickAdd(); }
  });
  $("picked").addEventListener("click", function (e) {
    var b = e.target.closest("button"), ids = tops(); if (!b) return;
    if (b.value === "check") check(ids); else if (b.value === "delete") removePicked();
    else if (b.value === "copy") {
      var data = picked(); for (var type in data) data[type] = new Blob([data[type]], { type: type });
      navigator.clipboard.write([new ClipboardItem(data)]).then(function () { toast("Copied"); }, function () { toast("The browser didn't allow copying"); });
    } else if (b.value === "none") { pickNone(); draw(); }
    else menu(b.getBoundingClientRect(), ids, "");
  });
  ADD.forEach(function (f) {
    var box = $(f[0]), where = $(f[1]), clean = true;       // clean: no typing in it for the browser's Ctrl+Z to take back
    box.form.onsubmit = function (e) { e.preventDefault(); if (view !== "week") show("week"); var text = box.value.trim(); if (text) add([[text, []]], where.value); box.value = ""; clean = true; where.value = today; P.drop("draft"); };
    box.addEventListener("input", function (e) { clean = !box.value && e.inputType === "historyUndo"; });
    box.addEventListener("keydown", function (e) { if (isUndo(e) && clean && !box.value) { e.preventDefault(); undo(); } });
    box.addEventListener("paste", function (e) {            // a list: its lines go in at once, and what's in the box stays there
      var tree = pasted(e.clipboardData); if (!tree || tree.length === 1 && !tree[0][1].length) return;
      e.preventDefault(); if (view !== "week") show("week"); add(tree, where.value); if (!box.value) where.value = today;
    });
  });
  $("setb").onclick = function () { show(view === "set" ? "week" : "set"); };
  /* The crystal goes back to the list, wherever James is. */
  $("brand").onclick = function () { if (view !== "week") show("week"); else jump(today); };
  P.setTheme = function (t) { document.documentElement.dataset.theme = t; P.write("theme", t); P.gem.paint(); };
  $("theme").onclick = function () { P.setTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"); };
  [["\u21E4", "Outdent", function () { if (noting) shiftNotes($("notes"), true); else onEdit(function (ids) { indent(ids, true); }); }],
    ["\u21E5", "Indent", function () { if (noting) shiftNotes($("notes"), false, true); else onEdit(function (ids) { indent(ids, false); }); }],
    ["\u2191", "Up", function () { onEdit(function (ids) { shift(ids, -1); }); }], ["\u2193", "Down", function () { onEdit(function (ids) { shift(ids, 1); }); }],
    ["\u2713", "Check off", function () { if (edit.draft) stopEdit(); else check([edit.id]); }],
    ["\u22EF", "Move or repeat", function (e) { var id = edit.id, r = S.rows[id]; if (edit.draft || view === "set") { stopEdit(); return; } while (r.parent) r = S.rows[r.parent]; stopEdit(); menu(e.target.getBoundingClientRect(), [id], r.place === "day" ? P.shownOn(r.day) : r.place); }],
    ["Done", "Done", function () { if (noting) endNotes(); else stopEdit(); }]
  ].forEach(function (k, i) {
    var b = el("button", i > 1 && i < 6 ? "line" : "", k[0]); b.type = "button"; b.title = k[1]; b.setAttribute("aria-label", k[1]);
    b.onpointerdown = function (e) { e.preventDefault(); };      // the keyboard stays up
    b.onclick = function (e) { if (edit) edit.pos = caret(editor()); if (edit || noting) k[2](e); }; $("keys").append(b);
  });
  small.addEventListener("change", function () { readFolds(); draw(); });

  /* The iPhone's keyboard covers the bottom of the page. The page isn't made
     shorter for it: then iOS stops turning two quick spaces into ". ", when
     the list scrolls inside that shorter page (tried on James's iPhone). So
     the list keeps its size while typing, and what's typed in is scrolled to
     where it shows. */
  var vv = window.visualViewport;
  if (vv && touch) {
    var fit = function () {
      if (vv.scale > 1.01) return;
      document.documentElement.style.setProperty("--vt", vv.offsetTop + "px"); document.body.classList.toggle("kb", innerHeight - vv.height > 120); inSight();
    };
    vv.addEventListener("resize", fit); vv.addEventListener("scroll", fit); fit();
  }
  /* The minute hand. At 0300 the day moves on, and the list goes to the new one.
     lastDay and not `today`: any draw() moves that on, and one can come first. */
  var lastDay = today;
  setInterval(function () {
    var day = P.today(), turned = day !== lastDay, days = root.querySelector(".days"); lastDay = day;
    if (turned) { pinned = ""; if (days && !small.matches && !edit) days.scrollTop = 0; refresh(); }
    draw({ hold: !turned });
  }, 30000);

  P.book = function () { return S; };           // for the tests
  /* Called once every script is here. An answer can come before that: it's kept,
     and drawn now. */
  P.begin = function () { P.changed = changed; P.told = sync; readFolds(); refresh(); draw(); readDraft(); P.start(); };
})(window.Pulse);
