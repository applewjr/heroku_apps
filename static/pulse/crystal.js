"use strict";
/* Pulse's crystal: it turns slowly, and spins when something is checked off. */
(function (P) {
  var cv = document.getElementById("gem"), ctx = cv.getContext("2d");
  // The corners: a point on top, two rings of six, a point below.
  var V = [[-.06, -1.43, .02]], F = [], A = [-Math.PI / 2, -.56, .54, 1.55, 2.64, 3.78];
  function ring(y, rx, rz, rad, h, xs, zs) { return A.map(function (a, i) { V.push([Math.cos(a) * rx * rad[i] + xs[i], y + h[i], Math.sin(a) * rz * rad[i] + zs[i]]); return V.length - 1; }); }
  var crown = ring(-.53, .57, .36, [.84, 1.1, .88, 1.12, .93, .9], [-.09, -.03, .08, -.05, .11, -.01], [-.04, .03, .08, -.07, -.02, .02], [.01, -.02, .04, .02, -.03, .01]);
  var waist = ring(.16, .72, .48, [.9, 1.08, .82, 1.14, .94, .87], [.04, .11, -.07, .08, -.03, .06], [.02, .1, .06, -.08, -.11, -.03], [-.03, .03, .01, -.04, .02, .03]);
  var bot = V.length; V.push([.1, 1.55, -.03]);
  // Crown, waist and lower faces, six each.
  var COLORS = {
    dark: ["#4d1b0b #7c3514 #501d0c #a24c1a #411508 #803715", "#903c11 #c46420 #ffd896 #9a3f10 #f5b15d #c36420", "#c1601c #8d370e #fcb45b #ae5016 #ffe9bd #933f13"],
    light: ["#612610 #8f4017 #793314 #ac531c #5a230f #883c16", "#b95819 #dc7927 #ffe6b3 #a34916 #ffeecc #eda14e", "#bd5a18 #934318 #ffd691 #d26f22 #ffeecc #b25317"]
  };
  for (var i = 0; i < 6; i++) { var j = (i + 1) % 6; F.push([[0, crown[i], crown[j]], 0, i], [[crown[i], waist[i], crown[j]], 1, i], [[crown[j], waist[i], waist[j]], 1, (i + 3) % 6], [[bot, waist[j], waist[i]], 2, i]); }
  var angle = 0, spin = 0, last = 0, still = matchMedia("(prefers-reduced-motion: reduce)");
  function paint() {
    var light = document.documentElement.dataset.theme === "light", C = COLORS[light ? "light" : "dark"].map(function (x) { return x.split(" "); });
    var cy = Math.cos(angle), sy = Math.sin(angle), cx = Math.cos(-.12), sx = Math.sin(-.12);
    var at = V.map(function (v) { var x = v[0] * cy + v[2] * sy, z = -v[0] * sy + v[2] * cy, y = v[1] * cx - z * sx, d = v[1] * sx + z * cx, s = 4.8 / (4.8 - d) * 31; return [42 + x * s, 54 + y * s, d]; });
    ctx.clearRect(0, 0, 84, 108);
    F.map(function (f) { return [f, f[0].reduce(function (s, q) { return s + at[q][2]; }, 0)]; }).sort(function (a, b) { return a[1] - b[1]; }).forEach(function (o) {      // the far faces first
      ctx.beginPath(); o[0][0].forEach(function (q, k) { ctx[k ? "lineTo" : "moveTo"](at[q][0], at[q][1]); }); ctx.closePath(); ctx.fillStyle = C[o[0][1]][o[0][2]]; ctx.fill();
      ctx.strokeStyle = light ? "rgba(97,38,16,.6)" : "rgba(255,236,204,.72)"; ctx.lineWidth = 1.2; ctx.lineJoin = "round"; ctx.stroke();
    });
  }
  function step(t) {
    if (last) { var e = t - last, k = Math.exp(-e / 350); angle += e * Math.PI * 2 / 14000 + spin * 350 * (1 - k); spin *= k; }
    last = t; paint(); if (!document.hidden && !still.matches) requestAnimationFrame(step); else last = 0;
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden && !last && !still.matches) requestAnimationFrame(step); });
  P.gem = {
    paint: paint,
    flick: function (k) { spin = Math.max(spin, Math.PI * 8 / 1000 * k); cv.classList.add("hot"); setTimeout(function () { cv.classList.remove("hot"); }, 260); },
    win: function () { P.gem.flick(1.6); P.toast("That's everything for today"); }
  };
  paint(); if (!still.matches) requestAnimationFrame(step);
})(window.Pulse);
