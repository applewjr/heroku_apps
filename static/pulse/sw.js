"use strict";
/* Pulse without signal: keeps the page and its files on the device, so the
   Home Screen app opens in a dead spot. The list isn't here: sync.js keeps
   that, as it always has. routes/pulse.py serves this file at /pulse/sw.js
   with VERSION and FILES set above it.

   Each version has a store of its own, filled with everything or nothing, so a
   kept page never gets another version's scripts. */
var STORE = "pulse-" + VERSION, PAGE = "/pulse";
var WAIT = 3000;        // how long opening waits for the server before it takes the kept page

/* The page as this version of it, for James's own device. Anything else
   (the sign-in form, another network's sign-in page) is never kept. */
function ours(answer) { return answer.ok && answer.headers.get("X-Pulse-Page") === "1" && answer.headers.get("X-Pulse-Version") === VERSION; }
function kept() { return caches.match(PAGE, { cacheName: STORE, ignoreVary: true }); }

self.addEventListener("install", function (e) {
  e.waitUntil(caches.open(STORE).then(function (store) {
    return store.addAll(FILES.map(function (url) { return new Request(url, { cache: "reload" }); }))
      .then(function () { return fetch(PAGE, { cache: "reload" }); })
      .then(function (answer) {
        // Without its page this version isn't whole: the one before stays.
        if (!ours(answer)) throw new Error("no page to keep");
        return store.put(PAGE, answer);
      });
  }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener("activate", function (e) {
  e.waitUntil(caches.keys().then(function (names) {
    return Promise.all(names.filter(function (n) { return n.indexOf("pulse-") === 0 && n !== STORE; }).map(function (n) { return caches.delete(n); }));
  }).then(function () { return self.clients.claim(); }));
});

/* Opening: the server first, so with signal it's always the newest page.

   The store is opened before the request goes out, here as in install and
   file(). Signing out deletes it, so an answer that was still on its way then
   goes into a store nothing reads, and doesn't bring the page back. Opening it
   once the answer is in would make a new one. */
function open(e) {
  var store = caches.open(STORE), server = fetch(e.request);
  e.waitUntil(server.then(function (answer) {
    if (!ours(answer)) return null;
    var copy = answer.clone();
    return store.then(function (s) { return s.put(PAGE, copy); });
  }).catch(function () {}));
  return new Promise(function (resolve, reject) {
    var slow = setTimeout(function () { kept().then(function (page) { if (page) resolve(page); }); }, WAIT);
    server.then(function (answer) {
      clearTimeout(slow);
      if (answer.status < 500 && answer.status !== 429) { resolve(answer); return; }
      kept().then(function (page) { resolve(page || answer); });       // the site is down
    }, function (error) {
      clearTimeout(slow);
      kept().then(function (page) { if (page) resolve(page); else reject(error); });
    });
  });
}

/* A file's address carries its version, so a kept one is never out of date.
   One that was let go (signing out) is kept again as it goes by. */
function file(request) {
  return caches.open(STORE).then(function (store) {
    return store.match(request, { ignoreVary: true }).then(function (have) {
      return have || fetch(request).then(function (answer) {
        if (answer.ok) store.put(request, answer.clone());
        return answer;
      });
    });
  });
}

/* Only the page and its files. Every call about the list goes to the server
   as if this weren't here. */
self.addEventListener("fetch", function (e) {
  var url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (e.request.mode === "navigate" && url.pathname === PAGE) e.respondWith(open(e));
  else if (FILES.indexOf(url.pathname + url.search) >= 0) e.respondWith(file(e.request));
});
