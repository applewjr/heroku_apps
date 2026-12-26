"use strict";
/* Pulse: the sign-in form, on its own page and over the list when a sign-in
   has run out. */
window.Pulse = window.Pulse || {};
(function (P) {
  function el(tag, cls, text) { var x = document.createElement(tag); x.className = cls; if (text) x.textContent = text; return x; }
  function field(name, type, fill) { var l = el("label", "", name), i = el("input", ""); i.type = type; i.name = fill; i.autocomplete = fill; i.required = true; i.autocapitalize = "none"; l.append(i); return l; }

  /* whole: the sign-in page. Over the list, the question about the device has
     been answered already. The code from the authenticator app is only asked
     for where the server wants one (data-code). */
  P.signInForm = function (form, mine, whole) {
    var code = document.documentElement.dataset.code === "1" ? field("Code from your authenticator app", "text", "one-time-code") : null;
    var name = field("Username", "text", "username"), word = field("Password", "password", "current-password"), own = el("label", "own"), tick = el("input", ""), go = el("button", "btn on", "Sign in"), says = el("div", "says");
    tick.type = "checkbox"; own.append(tick, " This is my device"); go.type = "submit"; says.setAttribute("role", "alert");
    form.append(name, word); if (code) { code.lastChild.inputMode = "numeric"; form.append(code); }
    if (whole) form.append(own, el("span", "", "Your device stays signed in for 60 days and keeps a copy of the list, so what you type without signal is saved later. Leave this off anywhere else.")); form.append(go, says);
    form.onsubmit = async function (e) {
      e.preventDefault(); go.disabled = true; says.textContent = "";
      var said = await (whole ? post : P.signIn)(name.lastChild.value, word.lastChild.value, whole ? tick.checked : mine, code ? code.lastChild.value : undefined);
      go.disabled = false;
      if (said === "wrong") {
        says.textContent = "That didn't work. " + (code ? "A code works only once, so wait for the next one. " : "") + "After 10 wrong tries in a minute, or 30 in a day, it stays locked for a while.";
        if (code) code.lastChild.value = "";
      }
      else if (said) says.textContent = "The server didn't answer. Try again.";
    };
  };
  async function post(username, password, mine, code) {
    try {
      var answer = await fetch("/pulse/signin", { method: "POST", headers: { "Content-Type": "application/json", "X-Pulse": "1" }, body: JSON.stringify({ username: username, password: password, mine: mine, code: code }) });
      if (answer.ok) { location.reload(); return ""; }
      return answer.status === 401 ? "wrong" : "offline";
    } catch (e) { return "offline"; }
  }

  var form = document.getElementById("signin"); if (!form) return;
  // "Sign out everywhere" was used since this device last had the list: it
  // forgets its copy. What it hadn't sent yet stays, and goes out after the
  // next sign-in here.
  var theme = "";
  try {                         // a browser that lets nothing be kept throws here, and the form still has to show
    var was = +(localStorage.getItem("pulse:out") || 0);
    if (+document.documentElement.dataset.out > was) {
      localStorage.removeItem("pulse:base");
      // And the page sw.js kept, which would still open without signal.
      if (window.caches) caches.keys().then(function (names) { names.forEach(function (n) { if (n.indexOf("pulse-") === 0) caches.delete(n); }); }).catch(function () {});
    }
    theme = (localStorage.getItem("pulse:theme") || "").replace(/"/g, "");
  } catch (e) {}
  document.documentElement.dataset.theme = theme || "dark";
  P.signInForm(form, false, true);
})(window.Pulse);
