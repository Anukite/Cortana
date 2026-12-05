/* Visual effects for the HUD: live background, boot-up sequence, panel
   corners and text decoding. Purely visual: nothing here talks to the
   server. Everything stays still if the system asks for reduced motion. */
(() => {
  const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const body = document.body;
  const stage = document.querySelector(".core-stage");

  /* CORTANA'S STATE ON <body>
     The page sets thinking / speaking / listening / error on the core
     stage; mirroring it here lets the whole page react to her. */
  function currentState() {
    if (!stage) return "idle";
    const c = stage.classList;
    if (c.contains("error")) return "error";
    if (c.contains("listening")) return "listening";
    if (c.contains("speaking")) return "speaking";
    if (c.contains("thinking")) return "thinking";
    return "idle";
  }

  function syncState() {
    body.dataset.coreState = currentState();
  }

  if (stage) {
    new MutationObserver(syncState).observe(stage, {
      attributes: true,
      attributeFilter: ["class"],
    });
  }
  syncState();

  /* HUD CORNER BRACKETS on every panel, with a staggered light sweep */
  document.querySelectorAll(".panel").forEach((panel, index) => {
    const corners = document.createElement("span");
    corners.className = "hud-corners";
    corners.setAttribute("aria-hidden", "true");
    panel.appendChild(corners);
    panel.style.setProperty("--sweep-delay", `${index * 1.7}s`);
  });

  /* TEXT DECODING: letters scramble, then settle (title and brand) */
  const GLYPHS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789#%&*+<>/";

  const decoding = new WeakMap(); // element -> its newest decode run

  function decode(el, duration = 900) {
    if (!el || REDUCED) return;
    const target = el.textContent;
    const start = performance.now();
    const run = {};
    decoding.set(el, run);

    function frame(now) {
      if (decoding.get(el) !== run) return; // a newer decode took over
      const progress = Math.min(1, (now - start) / duration);
      const settled = Math.floor(progress * target.length);
      let text = target.slice(0, settled);
      for (let i = settled; i < target.length; i++) {
        text += target[i] === " " ? " " : GLYPHS[(Math.random() * GLYPHS.length) | 0];
      }
      el.textContent = text;
      if (progress < 1) requestAnimationFrame(frame);
      else el.textContent = target;
    }
    requestAnimationFrame(frame);
  }

  // The page uses this when you switch tabs.
  window.hudDecode = decode;

  /* BOOT SEQUENCE: once per browser session */
  const boot = document.getElementById("boot-screen");
  const BOOT_KEY = "cortana.booted";
  let bootDelay = 0;

  if (boot) {
    if (REDUCED || sessionStorage.getItem(BOOT_KEY)) {
      boot.remove();
    } else {
      sessionStorage.setItem(BOOT_KEY, "1");
      bootDelay = 1900;
      decode(boot.querySelector(".boot-name"), 1100);
      setTimeout(() => boot.classList.add("done"), bootDelay);
      setTimeout(() => boot.remove(), bootDelay + 700);
    }
  }

  setTimeout(() => {
    decode(document.getElementById("page-title"));
    decode(document.querySelector(".brand b"), 700);
  }, bootDelay);

  /* LIVE BACKGROUND: drifting particles linked by light, ripples from
     the core while she speaks. Speeds up while she thinks. */
  const canvas = document.getElementById("hud-particles");
  if (!canvas || REDUCED) return;

  const ctx = canvas.getContext("2d");
  const LINK = 130;
  const BANDS = 4;
  const linePaths = Array.from({ length: BANDS }, () => []);
  const MOODS = {
    idle: { speed: 1, color: "100,220,255", glow: 0.5 },
    thinking: { speed: 3.2, color: "120,230,255", glow: 0.9 },
    speaking: { speed: 1.7, color: "100,220,255", glow: 1 },
    listening: { speed: 1.3, color: "92,224,172", glow: 0.8 },
    error: { speed: 0.4, color: "255,110,110", glow: 0.7 },
  };

  let width = 0;
  let height = 0;
  let particles = [];
  let ripples = [];
  let speed = 1;
  let glow = 0.5;
  let lastRipple = 0;
  let last = performance.now();

  function resize() {
    // Soft dots don't need a sharp high-DPI canvas: 1x is much cheaper.
    const dpr = 1;
    width = window.innerWidth;
    height = window.innerHeight;
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

    const count = Math.max(25, Math.min(55, Math.round((width * height) / 24000)));
    while (particles.length < count) {
      particles.push({
        x: Math.random() * width,
        y: Math.random() * height,
        vx: (Math.random() - 0.5) * 0.25,
        vy: (Math.random() - 0.5) * 0.25,
        r: Math.random() * 1.4 + 0.4,
      });
    }
    particles.length = count;
  }

  function coreCenter() {
    if (!stage) return null;
    const box = stage.getBoundingClientRect();
    if (!box.width || box.bottom < 0 || box.top > height) return null;
    return { x: box.left + box.width / 2, y: box.top + box.height / 2 - 14 };
  }

  let running = false;

  function draw(now) {
    // Nothing to see while the tab is hidden or the big chat covers it.
    if (document.hidden || body.classList.contains("chat-expanded")) {
      running = false;
      return;
    }
    const dt = Math.min(50, now - last) / 16.7;
    last = now;

    const state = body.dataset.coreState || "idle";
    const mood = MOODS[state] || MOODS.idle;
    // Ease into the new mood instead of jumping.
    speed += (mood.speed - speed) * 0.04;
    glow += (mood.glow - glow) * 0.04;

    ctx.clearRect(0, 0, width, height);

    for (const p of particles) {
      p.x += p.vx * speed * dt;
      p.y += p.vy * speed * dt;
      if (p.x < -10) p.x = width + 10;
      if (p.x > width + 10) p.x = -10;
      if (p.y < -10) p.y = height + 10;
      if (p.y > height + 10) p.y = -10;
    }

    // Lines between nearby particles, drawn in a few batches by
    // brightness (one stroke per batch instead of one per line).
    ctx.lineWidth = 0.6;
    for (const path of linePaths) path.length = 0;
    for (let i = 0; i < particles.length; i++) {
      const a = particles[i];
      for (let j = i + 1; j < particles.length; j++) {
        const b = particles[j];
        const dx = a.x - b.x;
        const dy = a.y - b.y;
        const dist = dx * dx + dy * dy;
        if (dist < LINK * LINK) {
          const near = 1 - Math.sqrt(dist) / LINK; // 0..1
          linePaths[Math.min(BANDS - 1, (near * BANDS) | 0)].push(a, b);
        }
      }
    }
    linePaths.forEach((path, band) => {
      if (!path.length) return;
      ctx.strokeStyle = `rgba(${mood.color},${((band + 1) / BANDS) * 0.22 * glow})`;
      ctx.beginPath();
      for (let k = 0; k < path.length; k += 2) {
        ctx.moveTo(path[k].x, path[k].y);
        ctx.lineTo(path[k + 1].x, path[k + 1].y);
      }
      ctx.stroke();
    });

    ctx.fillStyle = `rgba(${mood.color},${0.35 + 0.4 * glow})`;
    ctx.beginPath();
    for (const p of particles) {
      ctx.moveTo(p.x + p.r, p.y);
      ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
    }
    ctx.fill();

    // Ripples from the core: while she speaks, and quick ones while thinking.
    const every = state === "speaking" ? 1100 : state === "thinking" ? 700 : state === "listening" ? 1500 : 0;
    if (every && now - lastRipple > every) {
      const center = coreCenter();
      if (center) ripples.push({ ...center, r: 60, alpha: 0.35 });
      lastRipple = now;
    }

    ripples = ripples.filter((ring) => ring.alpha > 0.01);
    for (const ring of ripples) {
      ring.r += 3.2 * dt;
      ring.alpha *= Math.pow(0.975, dt);
      ctx.strokeStyle = `rgba(${mood.color},${ring.alpha})`;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.arc(ring.x, ring.y, ring.r, 0, Math.PI * 2);
      ctx.stroke();
    }

    requestAnimationFrame(draw);
  }

  function start() {
    if (running) return;
    running = true;
    last = performance.now();
    requestAnimationFrame(draw);
  }

  document.addEventListener("visibilitychange", start);
  // Restart when the big chat is closed again.
  new MutationObserver(start).observe(body, {
    attributes: true,
    attributeFilter: ["class"],
  });

  window.addEventListener("resize", resize);
  resize();
  start();
})();
