(function () {
  "use strict";

  /* This effect is intentionally subtle but continuous; the site background remains animated on desktop and mobile. */
  var cleanups = new WeakMap();

  function startConstellation(root, options) {
    if (!root) return function () {};
    if (cleanups.has(root)) return cleanups.get(root);
    options = options || {};

    root.style.position = "fixed";
    root.style.inset = "0";
    root.style.width = "100vw";
    root.style.height = "100vh";
    var bodyZoom = 1;
    try { bodyZoom = parseFloat(getComputedStyle(document.body).zoom) || 1; } catch (_) {}
    var scaleFix = bodyZoom > 0 && bodyZoom < 0.999 ? 1 / bodyZoom : 1;
    root.style.transform = scaleFix === 1 ? "none" : "scale(" + scaleFix + ")";
    root.style.transformOrigin = "top left";
    root.style.zIndex = "0";
    root.style.display = "block";
    root.style.visibility = "visible";
    root.style.opacity = "1";
    root.style.overflow = "hidden";
    root.style.pointerEvents = "none";
    root.style.background = "transparent";

    /* Replace any pre-created WebGL canvas so desktop and mobile use the same renderer. */
    root.querySelectorAll("canvas").forEach(function (node) { node.remove(); });
    var canvas = document.createElement("canvas");
    canvas.className = root.id === "hd-loader-constellation" ? "particles-canvas" : "particles-fallback-canvas";
    canvas.setAttribute("aria-hidden", "true");
    canvas.style.cssText = "position:absolute;inset:0;display:block;width:100%;height:100%;z-index:2;opacity:1;pointer-events:none;will-change:transform;transform:translateZ(0)";
    root.appendChild(canvas);

    var ctx = canvas.getContext("2d", { alpha: true });
    if (!ctx) return function () { canvas.remove(); };
    var width = 1, height = 1, dpr = 1, raf = 0, last = 0, running = true;
    var count = Math.max(36, Math.min(180, Number(options.count) || (window.innerWidth < 700 ? 82 : 122)));
    var linkDistance = Math.max(90, Number(options.linkDistance) || 158);
    var forwardSpeed = Math.max(1, Number(options.forwardSpeed) || 9);
    var points = [];

    function makePoint(initial) {
      var depth = .35 + Math.random() * .65;
      return {
        x: Math.random() * width,
        y: initial ? Math.random() * height : height + 10 + Math.random() * 28,
        depth: depth,
        radius: .55 + depth * 1.05,
        alpha: .32 + depth * .55,
        drift: (Math.random() - .5) * 10,
        phase: Math.random() * Math.PI * 2
      };
    }
    function resize() {
      width = Math.max(1, window.innerWidth || root.clientWidth || 1);
      height = Math.max(1, window.innerHeight || root.clientHeight || 1);
      dpr = Math.min(window.devicePixelRatio || 1, 1.6);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = width + "px";
      canvas.style.height = height + "px";
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      points = Array.from({ length: count }, function () { return makePoint(true); });
      wake();
    }
    function draw(now, staticFrame) {
      var dt = last ? Math.min(.05, Math.max(0, (now - last) / 1000)) : 1 / 60;
      last = now;
      ctx.clearRect(0, 0, width, height);

      points.forEach(function (p) {
        if (!staticFrame) {
          p.y -= (forwardSpeed * (.55 + p.depth * .85)) * dt;
          p.x += (p.drift + Math.sin(now * .00032 + p.phase) * 2.1) * dt;
          if (p.y < -16) { p.y = height + 16; p.x = Math.random() * width; }
          if (p.x < -16) p.x = width + 16;
          if (p.x > width + 16) p.x = -16;
        }
      });

      var maxSq = linkDistance * linkDistance;
      for (var i = 0; i < points.length; i++) {
        var a = points[i];
        for (var j = i + 1; j < points.length; j++) {
          var b = points[j], dx = a.x - b.x, dy = a.y - b.y, d2 = dx * dx + dy * dy;
          if (d2 < maxSq) {
            var d = Math.sqrt(d2), alpha = (1 - d / linkDistance) * .34 * Math.min(a.depth, b.depth);
            ctx.strokeStyle = "rgba(220,232,255," + alpha.toFixed(3) + ")";
            ctx.lineWidth = .65 + Math.min(a.depth, b.depth) * .25;
            ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
          }
        }
      }
      points.forEach(function (p) {
        ctx.beginPath(); ctx.arc(p.x, p.y, p.radius + 2.7, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(205,222,255," + (p.alpha * .12).toFixed(3) + ")"; ctx.fill();
        ctx.beginPath(); ctx.arc(p.x, p.y, p.radius, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(248,250,255," + p.alpha.toFixed(3) + ")"; ctx.fill();
      });
    }
    function frame(now) {
      raf = 0;
      if (!running || document.hidden) return;
      draw(now, false);
      raf = requestAnimationFrame(frame);
    }
    function wake() {
      if (!running || document.hidden || raf) return;
      last = 0;
      raf = requestAnimationFrame(frame);
    }
    function onVisibility() {
      if (document.hidden) { if (raf) cancelAnimationFrame(raf); raf = 0; last = 0; }
      else wake();
    }
    function onResize() { resize(); }
    window.addEventListener("resize", onResize, { passive: true });
    document.addEventListener("visibilitychange", onVisibility);
    resize();
    wake();

    var cleanup = function () {
      if (!running) return;
      running = false;
      if (raf) cancelAnimationFrame(raf);
      window.removeEventListener("resize", onResize);
      document.removeEventListener("visibilitychange", onVisibility);
      canvas.remove();
      cleanups.delete(root);
    };
    cleanups.set(root, cleanup);
    return cleanup;
  }

  window.HDStartConstellation = startConstellation;

  function mountPageBackground() {
    var root = document.getElementById("particles-bg");
    if (!root) {
      root = document.createElement("div");
      root.id = "particles-bg";
      root.setAttribute("aria-hidden", "true");
      document.body.insertBefore(root, document.body.firstChild);
    }
    if (!root.dataset.hdConstellationMounted) {
      root.dataset.hdConstellationMounted = "true";
      var cleanup = startConstellation(root, { count: window.innerWidth < 700 ? 82 : 122, linkDistance: 158, forwardSpeed: 9 });
      window.addEventListener("pagehide", cleanup, { once: true });
    }
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mountPageBackground, { once: true });
  else mountPageBackground();
})();
