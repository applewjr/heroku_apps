"use strict";
/* Pulse: the Settings page, and the two boxes that can cover the list: signing
   in again, and choosing a list when the server's is older. Loaded last, so it
   also starts the page. */
(function (P) {
  var el = P.el, btn = P.btn, file = null, sure = false, over = null;

  function box(title, text) { var b = el("div", "panel"); b.append(el("b", "", title), el("span", "", text)); for (var i = 2; i < arguments.length; i++) if (arguments[i]) b.append(arguments[i]); return b; }
  function row() { var r = el("div", "sizes"); r.append.apply(r, arguments); return r; }
  function choice(act, value, now) { var b = btn("btn" + (value === now ? " on" : ""), value, act); b.value = value; return b; }

  P.drawSettings = function () {
    var set = el("div", "set"), all = el("div", "others"), root = document.documentElement.dataset, input = null, found = null; set.dataset.key = "set";
    if (file) found = row(btn("btn", "Put this list back", "restore"), btn("btn", "Cancel", "restorenot"));
    else { input = el("input"); input.type = "file"; input.accept = ".json,application/json"; input.id = "restorefile"; input.setAttribute("aria-label", "A file from Download everything"); }
    set.append(el("h2", "", "Settings"));
    all.append(
      box("Text size", "On this device.", row(choice("size", "small", root.size), choice("size", "normal", root.size), choice("size", "large", root.size))),
      box("Colors", "On this device.", row(choice("theme", "dark", root.theme), choice("theme", "light", root.theme))),
      box("Download everything", "One file with every line and Notes, which you can put back later.", row(btn("btn", "Download", "download"))),
      box("Put a list back", file ? "From " + when(file.saved_at) + ": " + file.lines.length + " lines. It takes the place of the list you have now, on every device. The list you have now is downloaded first." : "From a file you downloaded here.", input || found),
      box("Sign out", root.mine === "1" ? "This is your device: it stays signed in for 60 days after you last used it." : "This isn't marked as your device: nothing stays on it once this tab is closed.",
        row(btn("btn", "Sign out here", "signout"), btn("btn" + (sure ? " on" : ""), sure ? "Yes, sign out every device" : "Sign out everywhere", "signoutall")), sure ? el("span", "", "Each device forgets its copy of the list the next time it has signal.") : null));
    set.append(all); return set;
  };
  function when(iso) { var d = new Date(iso); return isNaN(d) ? "an unknown date" : d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" }); }

  function save(name, data) {                   // hand the browser a file
    var a = el("a"); a.download = name; a.href = URL.createObjectURL(new Blob([JSON.stringify(data)], { type: "application/json" }));
    document.body.append(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(a.href); }, 60000);
  }
  function download() { var a = el("a"); a.href = "/pulse/download"; a.download = ""; document.body.append(a); a.click(); a.remove(); }
  function stuck(b, ok) { if (!ok) { b.disabled = false; P.toast("The server didn't answer. Try again."); } }

  Object.assign(P.acts, {
    size: function (b) { document.documentElement.dataset.size = b.value; P.write("size", b.value); P.draw(); },
    theme: function (b) { P.setTheme(b.value); P.draw(); },
    download: function () { P.settle(); download(); },
    signout: function (b) {
      if (P.waiting().length) { P.toast("Some changes aren't saved yet. Wait for Saved first."); return; }
      b.disabled = true; P.signOut(false).then(function (ok) { stuck(b, ok); });
    },
    signoutall: function (b) {
      if (P.waiting().length) { P.toast("Some changes aren't saved yet. Wait for Saved first."); return; }
      if (!sure) { sure = true; P.draw(); return; }
      b.disabled = true; P.signOut(true).then(function (ok) { stuck(b, ok); });
    },
    restore: async function (b) {
      b.disabled = true; var now = await P.call("/pulse/download");
      if (now.status !== 200) { stuck(b, false); return; }
      save("pulse-before-restore.json", now.json);
      var why = await P.restore(file); file = null; P.draw(); P.toast(why || "The list is back");
    },
    restorenot: function () { file = null; P.draw(); }
  });
  document.addEventListener("change", async function (e) {
    if (e.target.id !== "restorefile" || !e.target.files.length) return;
    try { file = JSON.parse(await e.target.files[0].text()); } catch (x) { file = null; }
    if (!file || !file.pulse || !Array.isArray(file.lines)) { file = null; P.toast("That isn't a file from Pulse"); }
    P.draw();
  });

  /* ---------------------------------------------------------------- over the list */
  P.drawOver = function () {
    var want = P.signedOut ? "signin" : P.behind ? "behind" : ""; if (over === want || !want && !over) return;
    var old = document.getElementById("over"); if (old) old.remove(); over = want; if (!want) return;
    var o = el("div", "over"), b = el("form", "panel"); o.id = "over"; o.append(b); document.body.append(o);
    if (want === "signin") {
      b.append(el("b", "", "Sign in again"), el("span", "", P.erased ? "Pulse was signed out on every device." : "Your list is still here, and so is what you typed."));
      P.signInForm(b, document.documentElement.dataset.mine === "1");
      return;
    }
    var n = Object.keys(P.base().lines).filter(function (id) { return P.base().lines[id].state === "open"; }).length;
    b.append(el("b", "", "Which list do you want to keep?"), el("span", "", "The server's list is older than the one on this device, as if a backup was put back. This device has " + n + " lines, the server " + P.behind.open + "."));
    function pick(name, fn) { var x = el("button", "btn", name); x.type = "button"; x.onclick = fn; return x; }
    b.append(row(pick("This device's list", async function () { var why = await P.restore(P.ownCopy()); if (why) P.toast(why); }),
      pick("The server's list", async function () { save("pulse-this-device.json", P.ownCopy()); var why = await P.useServers(); if (why) P.toast(why); })),
      el("span", "", "If you pick the server's, this device's list is downloaded as a file first."));
  };
  P.begin();
})(window.Pulse);
