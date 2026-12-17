(function () {
  "use strict";

  function fallbackParticles(root) {
    var canvas = document.createElement("canvas");
    canvas.className = "particles-fallback-canvas";
    canvas.setAttribute("aria-hidden", "true");
    root.appendChild(canvas);
    var ctx = canvas.getContext("2d");
    if (!ctx) return function () { canvas.remove(); };

    var width = 1, height = 1, dpr = 1, raf = 0, last = 0;
    var count = 150, particles = [];
    var pointer = { x: -1000, y: -1000 };
    var linkDistance = 154;

    function makeParticle() {
      var x = Math.random() * width, y = Math.random() * height;
      return {
        x: x, y: y, originX: x, originY: y,
        phase: Math.random() * Math.PI * 2,
        depth: .3 + Math.random() * .7,
        size: .65 + Math.random() * 1.15,
        alpha: .38 + Math.random() * .48,
        driftX: (Math.random() - .5) * 4.2,
        driftY: (Math.random() - .5) * 3.4
      };
    }

    function resize() {
      width = Math.max(1, root.clientWidth || window.innerWidth);
      height = Math.max(1, root.clientHeight || window.innerHeight);
      dpr = Math.min(window.devicePixelRatio || 1, 1.75);
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = width + "px";
      canvas.style.height = height + "px";
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      particles = Array.from({ length: count }, makeParticle);
    }

    function draw(now) {
      var dt = last ? Math.min(.05, (now - last) / 1000) : 1 / 60;
      last = now;
      ctx.clearRect(0, 0, width, height);

      particles.forEach(function (p) {
        p.originX += p.driftX * dt;
        p.originY += p.driftY * dt;
        if (p.originX < -12) p.originX = width + 12;
        if (p.originX > width + 12) p.originX = -12;
        if (p.originY < -12) p.originY = height + 12;
        if (p.originY > height + 12) p.originY = -12;
        var phase = now * .00022 * (.55 + p.depth * .45) + p.phase;
        p.x = p.originX + Math.sin(phase) * (4 + p.depth * 8);
        p.y = p.originY + Math.cos(phase * .83) * (4 + p.depth * 8);
      });

      for (var i = 0; i < particles.length; i++) {
        var a = particles[i];
        for (var j = i + 1; j < particles.length; j++) {
          var b = particles[j];
          var dx = a.x - b.x, dy = a.y - b.y;
          var distance = Math.sqrt(dx * dx + dy * dy);
          if (distance < linkDistance) {
            var alpha = (1 - distance / linkDistance) * .27 * Math.min(a.depth, b.depth);
            ctx.strokeStyle = "rgba(220,232,255," + alpha.toFixed(3) + ")";
            ctx.lineWidth = .7;
            ctx.beginPath();
            ctx.moveTo(a.x, a.y);
            ctx.lineTo(b.x, b.y);
            ctx.stroke();
          }
        }
      }

      particles.forEach(function (p) {
        var distance = Math.hypot(p.x - pointer.x, p.y - pointer.y);
        var boost = distance < 150 ? 1 + (1 - distance / 150) * .55 : 1;
        var alpha = Math.min(.98, p.alpha * boost);
        ctx.beginPath();
        ctx.arc(p.x, p.y, (p.size + 2.4) * boost, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(205,222,255," + (alpha * .09).toFixed(3) + ")";
        ctx.fill();
        ctx.beginPath();
        ctx.arc(p.x, p.y, p.size * boost, 0, Math.PI * 2);
        ctx.fillStyle = "rgba(248,250,255," + alpha.toFixed(3) + ")";
        ctx.fill();
      });
      raf = requestAnimationFrame(draw);
    }

    function move(event) { pointer.x = event.clientX; pointer.y = event.clientY; }
    window.addEventListener("resize", resize, { passive: true });
    window.addEventListener("pointermove", move, { passive: true });
    resize();
    raf = requestAnimationFrame(draw);
    return function () {
      cancelAnimationFrame(raf);
      window.removeEventListener("resize", resize);
      window.removeEventListener("pointermove", move);
      canvas.remove();
    };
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
        particleCount: 720,
        particleSpread: 10.5,
        speed: 0.18,
        particleBaseSize: 112,
        glow: 0.78,
        twinkle: 0.38,
        sizeRandomness: 2,
        depthOfField: 0.48,
        connections: true,
        connectionDistance: 158,
        moveParticlesOnHover: true,
        hoverEffect: "repel",
        particleHoverFactor: 1.3,
        hoverRadius: 150,
        drift: "forward",
        driftSpeed: 0.72,
        alphaParticles: true,
        disableRotation: true,
        cameraDistance: 38,
        variation: 8,
        clickBurst: false,
        opacity: 0.98,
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
