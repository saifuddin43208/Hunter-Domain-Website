(function () {
  "use strict";

  function fallbackParticles(root) {
    var canvas = document.createElement("canvas");
    canvas.className = "particles-fallback-canvas";
    canvas.setAttribute("aria-hidden", "true");
    root.appendChild(canvas);
    var ctx = canvas.getContext("2d");
    if (!ctx) return function () {};

    var width = 1, height = 1, dpr = 1, raf = 0, last = 0;
    var particles = [], count = 115;
    var pointer = { x: -1000, y: -1000 };
    function resize() {
      width = Math.max(1, root.clientWidth || window.innerWidth);
      height = Math.max(1, root.clientHeight || window.innerHeight);
      dpr = Math.min(window.devicePixelRatio || 1, 1.75);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = width + "px";
      canvas.style.height = height + "px";
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      particles = Array.from({ length: count }, function () { return makeParticle(false); });
    }
    function makeParticle(centered) {
      var angle = Math.random() * Math.PI * 2;
      var radius = centered ? Math.random() * Math.min(width, height) * .18 : Math.random() * Math.max(width, height) * .72;
      return {
        x: (centered ? width / 2 : Math.random() * width) + Math.cos(angle) * radius,
        y: (centered ? height / 2 : Math.random() * height) + Math.sin(angle) * radius,
        angle: angle,
        depth: .25 + Math.random() * .75,
        size: .45 + Math.random() * 1.25,
        alpha: .24 + Math.random() * .58,
        speed: 12 + Math.random() * 38
      };
    }
    function draw(now) {
      var dt = last ? Math.min(.05, (now - last) / 1000) : 1 / 60;
      last = now;
      ctx.clearRect(0, 0, width, height);
      var cx = width / 2, cy = height / 2;
      particles.forEach(function (p) {
        var dx = p.x - cx, dy = p.y - cy;
        var dist = Math.max(1, Math.hypot(dx, dy));
        var move = (p.speed * p.depth + dist * .012) * dt;
        p.x += dx / dist * move;
        p.y += dy / dist * move;
        p.size += dt * p.depth * .18;
        if (p.x < -36 || p.x > width + 36 || p.y < -36 || p.y > height + 36 || p.size > 3.4) {
          var next = makeParticle(true);
          Object.assign(p, next);
        }
      });
      for (var i = 0; i < particles.length; i++) {
        var a = particles[i];
        for (var j = i + 1; j < particles.length; j++) {
          var b = particles[j], ddx = a.x - b.x, ddy = a.y - b.y;
          var d2 = ddx * ddx + ddy * ddy;
          if (d2 < 112 * 112) {
            var alpha = (1 - Math.sqrt(d2) / 112) * .13 * Math.min(a.depth, b.depth);
            ctx.strokeStyle = "rgba(225,235,255," + alpha.toFixed(3) + ")";
            ctx.lineWidth = .65;
            ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
          }
        }
      }
      particles.forEach(function (p) {
        var distance = Math.hypot(p.x - pointer.x, p.y - pointer.y);
        var boost = distance < 140 ? 1 + (1 - distance / 140) * .45 : 1;
        var alpha = Math.min(.95, p.alpha * boost);
        ctx.beginPath(); ctx.arc(p.x, p.y, p.size * boost, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(245,248,255," + alpha.toFixed(3) + ")"; ctx.fill();
      });
      raf = requestAnimationFrame(draw);
    }
    function move(event) { pointer.x = event.clientX; pointer.y = event.clientY; }
    window.addEventListener("resize", resize, { passive: true });
    window.addEventListener("pointermove", move, { passive: true });
    resize();
    raf = requestAnimationFrame(draw);
    return function () { cancelAnimationFrame(raf); window.removeEventListener("resize", resize); window.removeEventListener("pointermove", move); canvas.remove(); };
  }

  function mountParticles() {
    var root = document.getElementById("particles-bg");
    if (!root) {
      root = document.createElement("div");
      root.id = "particles-bg";
      root.setAttribute("aria-hidden", "true");
      document.body.insertBefore(root, document.body.firstChild);
    }
    root.style.position = "fixed";
    root.style.inset = "0";
    root.style.zIndex = "0";
    root.style.overflow = "hidden";
    root.style.pointerEvents = "none";
    root.style.background = "transparent";
    if (root.dataset.particlesMounted === "true") return;
    root.dataset.particlesMounted = "true";

    var cleanup = null;
    if (typeof window.initHunterParticles === "function") {
      var canvas = root.querySelector(".particles-canvas");
      if (!canvas) {
        canvas = document.createElement("canvas");
        canvas.className = "particles-canvas";
        canvas.setAttribute("aria-hidden", "true");
        root.appendChild(canvas);
      }
      canvas.style.position = "absolute";
      canvas.style.inset = "0";
      canvas.style.display = "block";
      canvas.style.width = "100%";
      canvas.style.height = "100%";
      canvas.style.pointerEvents = "none";
      try { cleanup = window.initHunterParticles(root, {
        particleColors: ["#ffffff", "#dce8ff"],
        particleCount: 560,
        particleSpread: 12,
        speed: 0.24,
        particleBaseSize: 112,
        glow: 0.78,
        twinkle: 0.38,
        sizeRandomness: 2,
        depthOfField: 0.48,
        connections: true,
        connectionDistance: 128,
        moveParticlesOnHover: true,
        hoverEffect: "repel",
        particleHoverFactor: 1.3,
        hoverRadius: 150,
        drift: "forward",
        driftSpeed: 2.1,
        alphaParticles: true,
        disableRotation: true,
        cameraDistance: 38,
        variation: 8,
        clickBurst: false,
        opacity: 0.94,
        intro: true
      }); } catch (_) { cleanup = null; }
    }
    if (typeof cleanup !== "function") {
      /* Remove the unused WebGL canvas before mounting the 2D fallback. */
      var unusedCanvas = root.querySelector(".particles-canvas");
      if (unusedCanvas) unusedCanvas.remove();
      cleanup = fallbackParticles(root);
    }
    window.addEventListener("pagehide", cleanup, { once: true });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mountParticles, { once: true });
  else mountParticles();
})();
