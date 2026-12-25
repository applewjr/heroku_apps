"use strict";
/* Pulse without signal: keeps the page and its files on the device, so the
   Home Screen app opens in a dead spot. The list isn't here: sync.js keeps
   that, as it always has. routes/pulse.py serves this file at /pulse/sw.js
   with VERSION and FILES set above it.

   Opening shows the kept page at once and gets the newest one behind it, for
   the next time. The page asks the server about the list, the sign-in and the
   version itself, so an old one doesn't stay long.

   Each version has a store of its own, filled with everything or nothing, so a
   kept page never gets another version's scripts. */
var STORE = "pulse-" + VERSION, PAGE = "/pulse";
var NEWEST = "/pulse/newest";   // in a store: the page asked for the newest page (newest() in sync.js)
var WAIT = 3000;                // how long the server has for that, before it's the kept page after all

function isOurs(answer) { return answer.ok && answer.headers.get("X-Pulse-Version") === VERSION; }
/* The page as this version of it, for James's own device. Anything else
   (the sign-in form, another network's sign-in page) is never kept. */
function isPage(answer) { return isOurs(answer) && answer.headers.get("X-Pulse-Page") === "1"; }
/* A script or style of this version. During a deploy the old one can still
   answer for some of them. The icons have no version in their address: any will do. */
function isFile(url, answer) { return url.indexOf("?v=") < 0 ? answer.ok : isOurs(answer); }
function kept() { return caches.match(PAGE, { cacheName: STORE, ignoreVary: true }); }

self.addEventListener("install", function (e) {
  // Without its page and every file this version isn't whole: the one before stays.
  function get(store, url, good) {
    return fetch(url, { cache: "reload" }).then(function (answer) {
      if (!good(answer)) throw new Error("not this version's");
      return store.put(url, answer);
    });
  }
  e.waitUntil(caches.open(STORE).then(function (store) {
    return Promise.all(FILES.map(function (url) { return get(store, url, function (answer) { return isFile(url, answer); }); }))
      .then(function () { return get(store, PAGE, isPage); });
  }).then(function () { return self.skipWaiting(); }));
});

self.addEventListener("activate", function (e) {
  e.waitUntil(caches.keys().then(function (names) {
    return Promise.all(names.filter(function (n) { return n.indexOf("pulse-") === 0 && n !== STORE; }).map(function (n) { return caches.delete(n); }));
  }).then(function () { return self.clients.claim(); }));
});

/* Opening: the kept page, and the server's for the next time.

   The store is opened before the request goes out, here as in install and
   file(). Signing out deletes it, so an answer that was still on its way then
   goes into a store nothing reads, and doesn't bring the page back. Opening it
   once the answer is in would make a new one. */
function open(e) {
  var store = caches.open(STORE), server = fetch(e.request);
  e.waitUntil(server.then(function (answer) {
    if (!isPage(answer)) return null;
    var copy = answer.clone();
    return store.then(function (s) { return s.put(PAGE, copy); });
  }).catch(function () {}));
  return store.then(function (s) { return s.delete(NEWEST); }).then(function (newest) {
    return newest ? newestOf(server) : kept().then(function (page) { return page || server; });
  });
}

/* There's a new version, so the kept page is the old one: the server's, unless
   it's down or slow. */
function newestOf(server) {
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
        if (isFile(request.url, answer)) store.put(request, answer.clone());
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
