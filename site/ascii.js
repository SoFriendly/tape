// TAPE: landing page visuals (vector, in the multitrack tape's palette)
// 1. #ascii-deck : Multitrack tape in perspective (vector), one lane per agent, moving past a playhead.
// 2. #ascii-wave : Draggable waveform scrubber drawn as bars.
(() => {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const deckCanvas = document.getElementById('ascii-deck');
  const waveCanvas = document.getElementById('ascii-wave');

  const state = {
    mode: 'play', // play | rew | pause | rec
    pos: 0,
    scrub: 0.52,
  };
  window.tapeTransport = state;

  function fit(canvas, fontSize) {
    const rect = canvas.getBoundingClientRect();
    const ratio = Math.min(devicePixelRatio || 1, 2);
    const w = Math.max(1, Math.round(rect.width * ratio));
    const h = Math.max(1, Math.round(rect.height * ratio));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, rect.width, rect.height);
    ctx.font = `${fontSize}px "IBM Plex Mono", ui-monospace, Menlo, monospace`;
    ctx.textBaseline = 'middle';
    return [ctx, rect.width, rect.height];
  }

  // The shared camera: a ground-plane point (x along the tape, y across it, z up) to screen.
  function projector(cx, cy, S, yaw = -0.3, pitch = 0.62) {
    const F = 3.2;
    const cyw = Math.cos(yaw), syw = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch);
    return (x, y, z = 0) => {
      const xr = x * cyw - y * syw, yr = x * syw + y * cyw;
      const s = F / (F + yr * cp - z * sp);
      return [cx + xr * s * S, cy - (yr * sp + z * cp) * s * S];
    };
  }

  // 1. MULTITRACK TAPE (#ascii-deck): one lane per agent, drawn in perspective, moving past a playhead.
  //    Recorded segments light up and lift as they cross the head. Vector drawing, no glyphs.
  const LANES = ['your mac · codex', 'julia’s mac · claude code', 'antigravity', 'opencode', 'hermes'];
  const rnd = (i, k) => { const s = Math.sin(i * 127.1 + k * 311.7) * 43758.5453; return s - Math.floor(s); };
  function drawDeck() {
    if (!deckCanvas) return;
    const [ctx, w, h] = fit(deckCanvas, 11);
    const S = Math.max(w * 0.4, 300), cx = w * 0.52, cy = h * 0.6;
    const P = projector(cx, cy, S);
    const quad = (x0, x1, y0, y1, z, fill) => {
      ctx.beginPath();
      [[x0, y0], [x1, y0], [x1, y1], [x0, y1]].forEach(([x, y], i) => {
        const [px, py] = P(x, y, z);
        if (i) ctx.lineTo(px, py); else ctx.moveTo(px, py);
      });
      ctx.closePath();
      ctx.fillStyle = fill;
      ctx.fill();
    };
    const isRec = state.mode === 'rec';
    const head = isRec ? '255,59,29' : '255,104,61';
    const X = 2.4, half = 0.062, gap = 0.19, cell = 0.5;
    const off = state.pos * 0.32; // how far the tape has travelled

    // Tape body, with edge ticks that show it moving.
    quad(-X, X, -0.5, 0.5, 0, 'rgba(255,255,255,0.03)');
    for (let k = Math.floor((off - X) / 0.2); k <= (off + X) / 0.2; k++) {
      const x = k * 0.2 - off;
      const a = 0.22 * Math.max(0, 1 - Math.abs(x) / X);
      quad(x, x + 0.03, 0.455, 0.485, 0, `rgba(236,236,232,${a})`);
      quad(x, x + 0.03, -0.485, -0.455, 0, `rgba(236,236,232,${a})`);
    }

    LANES.forEach((name, i) => {
      const y = (i - 2) * gap;
      quad(-X, X, y - half, y + half, 0, 'rgba(255,255,255,0.045)');
      for (let k = Math.floor((off - X) / cell) - 1; k <= (off + X) / cell; k++) {
        if (rnd(i, k) < 0.3) continue;
        const x0 = k * cell + rnd(k, i) * 0.15 - off;
        let x1 = x0 + 0.12 + rnd(i + 9, k) * 0.28;
        if (isRec) {            // nothing exists ahead of the head while recording
          if (x0 > 0) continue;
          x1 = Math.min(x1, 0);
        }
        const fade = Math.max(0, 1 - Math.abs((x0 + x1) / 2) / X);
        if (x0 <= 0 && x1 >= 0) {
          quad(x0, x1, y - half, y + half, 0, 'rgba(0,0,0,0.55)');
          quad(x0, x1, y - half, y + half, 0.07, `rgb(${head})`);
        } else {
          quad(x0, x1, y - half, y + half, 0, `rgba(236,236,232,${(x1 < 0 ? 0.62 : 0.2) * fade})`);
        }
      }
    });

    // Playhead: a translucent plane standing across the tape.
    ctx.beginPath();
    [[-0.56, 0], [0.56, 0], [0.56, 0.3], [-0.56, 0.3]].forEach(([y, z], i) => {
      const [px, py] = P(0, y, z);
      if (i) ctx.lineTo(px, py); else ctx.moveTo(px, py);
    });
    ctx.closePath();
    ctx.fillStyle = `rgba(${head},0.13)`;
    ctx.fill();
    ctx.lineWidth = 1.5;
    [[0, 1], [0.3, 0.45]].forEach(([z, a]) => {
      ctx.beginPath();
      ctx.moveTo(...P(0, -0.56, z));
      ctx.lineTo(...P(0, 0.56, z));
      ctx.strokeStyle = `rgba(${head},${a})`;
      ctx.stroke();
    });

    // Lane names, flat, where each lane enters from the left.
    LANES.forEach((name, i) => {
      const [px, py] = P(-1.22, (i - 2) * gap);
      const x = Math.max(14, px);
      const tw = ctx.measureText(name).width;
      ctx.fillStyle = '#111112';
      ctx.fillRect(x - 6, py - 9, tw + 12, 18);
      ctx.fillStyle = 'rgba(166,168,173,0.95)';
      ctx.fillText(name, x, py);
    });
  }

  // 2. WAVEFORM SCRUBBER (#ascii-wave): bars in the tape's colours, played part bright, events orange.
  function drawWave(t) {
    if (!waveCanvas) return;
    const [ctx, w, h] = fit(waveCanvas, 9);
    const BW = 4, STEP = 7, n = Math.max(2, Math.floor(w / STEP));
    const playI = Math.round(state.scrub * (n - 1));
    const spikes = [0.14, 0.52, 0.72, 0.88];
    for (let i = 0; i < n; i++) {
      const u = i / (n - 1);
      let amp = 0.16 + 0.14 * Math.sin(u * 28 + t * 0.9) + 0.09 * Math.cos(u * 55 - t * 0.6);
      let isSpike = false;
      for (const s of spikes) {
        const d = Math.abs(u - s);
        if (d < 0.036) {
          amp += (1 - d / 0.036) * 0.58;
          if (d < 0.014) isSpike = true;
        }
      }
      const isHead = i === playI;
      const bh = isHead ? h : Math.max(2, Math.min(1, amp) * h * 0.92);
      ctx.fillStyle = isHead ? '#ff3b1d'
        : isSpike ? '#ff683d'
        : (i < playI ? 'rgba(236,236,232,0.62)' : 'rgba(236,236,232,0.2)');
      ctx.fillRect(i * STEP, (h - bh) / 2, BW, bh);
    }
  }

  // 3. CARTRIDGE SLOT (#cart-canvas): background only. On the tape's plane, a cartridge stands upright
  //    in a slot, slides left along it, pops up and drifts off while the next one drops in. Same flat
  //    layers as the tape: grey when moving, orange when seated.
  const cartCanvas = document.getElementById('cart-canvas');
  const clamp01 = (v) => Math.max(0, Math.min(1, v));
  const easeInOut = (v) => (v < 0.5 ? 2 * v * v : 1 - (-2 * v + 2) ** 2 / 2);
  const backOut = (v) => 1 + 3.2 * (v - 1) ** 3 + 2.2 * (v - 1) ** 2;
  function drawCart(t) {
    if (!cartCanvas) return;
    const [ctx, w, h] = fit(cartCanvas, 11);
    // Seen from almost directly above and straight on, so the deck runs level across the page.
    const P = projector(w * 0.5, h * 0.58, Math.max(w * 0.36, 280), 0, 1.12);
    const poly = (pts, fill) => {
      ctx.beginPath();
      pts.forEach(([x, y, z], i) => { const [px, py] = P(x, y, z); if (i) ctx.lineTo(px, py); else ctx.moveTo(px, py); });
      ctx.closePath();
      ctx.fillStyle = fill;
      ctx.fill();
    };
    const rect = (x0, x1, y0, y1, z, fill) => poly([[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]], fill);
    const wall = (x0, x1, y, z0, z1, fill) => poly([[x0, y, z0], [x1, y, z0], [x1, y, z1], [x0, y, z1]], fill);
    const X = 2.4, CW = 0.3, H = 0.5, T = 0.04;       // lane half-length, cartridge half-width, height, half-thickness
    const DY = 0.2, DZ = 0.17, SLOT = 0.06, DEPTH = 0.15; // deck half-depth, height, slot half-width, how far a cartridge sinks in

    const u = t % 3.6;
    const drop = clamp01((u - 0.7) / 0.55);
    const seated = u < 0.05 || drop >= 1;

    // Lane with edge ticks.
    rect(-X, X, -0.42, 0.42, 0, 'rgba(255,255,255,0.04)');
    for (let k = -12; k <= 12; k++) {
      const a = 0.22 * Math.max(0, 1 - Math.abs(k * 0.2) / X);
      rect(k * 0.2, k * 0.2 + 0.03, 0.455, 0.485, 0, `rgba(236,236,232,${a})`);
      rect(k * 0.2, k * 0.2 + 0.03, -0.485, -0.455, 0, `rgba(236,236,232,${a})`);
    }

    // The deck: a long raised unit with a slot along its top. Its far half is drawn before the
    // cartridges, its near half after them, so a cartridge visibly goes down into it.
    rect(-X, X, SLOT, DY, DZ, '#2a2a2c');                               // top, far side of the slot
    rect(-X, X, -SLOT, SLOT, DZ, '#060607');                            // the slot opening
    for (let k = -11; k <= 11; k++) rect(k * 0.2 - 0.05, k * 0.2 + 0.05, DY - 0.05, DY - 0.03, DZ, 'rgba(236,236,232,0.12)'); // vents
    rect(-CW - 0.06, CW + 0.06, SLOT, SLOT + 0.03, DZ, 'rgba(236,236,232,0.35)'); // guide rail at the loading position

    // A cartridge stands upright. zb is the height of its bottom edge above the lane; whatever is
    // below the deck's top is inside the slot and not drawn.
    const cart = (x, zb, alpha, lit) => {
      if (alpha <= 0) return;
      const lo = Math.max(DZ, zb), top = zb + H;
      const body = lit ? 'rgb(255,104,61)' : 'rgb(118,118,117)';
      const face = (x0, x1, z0, z1, fill) => {                          // a detail on the front face, in cartridge units
        const a0 = Math.max(lo, zb + z0 * H), a1 = zb + z1 * H;
        if (a1 > a0) wall(x + x0 * CW, x + x1 * CW, -T, a0, a1, fill);
      };
      ctx.globalAlpha = alpha;
      wall(x - CW, x + CW, T, lo, top, lit ? 'rgb(170,62,34)' : 'rgb(70,70,70)');                       // back face
      poly([[x + CW, -T, lo], [x + CW, T, lo], [x + CW, T, top], [x + CW, -T, top]], lit ? 'rgb(205,78,44)' : 'rgb(92,92,91)'); // end face
      rect(x - CW, x + CW, -T, T, top, lit ? 'rgb(255,150,116)' : 'rgb(158,158,156)');                  // top edge
      rect(x - CW * 0.3, x + CW * 0.3, -T, T, top, lit ? 'rgb(205,78,44)' : 'rgb(92,92,91)');           // notch in the top edge
      wall(x - CW, x + CW, -T, lo, top, body);                                                           // front face
      for (let r = 0; r < 7; r++) {                                                                      // grip ribs
        face(-0.93, -0.8, 0.38 + r * 0.075, 0.41 + r * 0.075, 'rgba(0,0,0,0.3)');
        face(0.8, 0.93, 0.38 + r * 0.075, 0.41 + r * 0.075, 'rgba(0,0,0,0.3)');
      }
      face(-0.7, 0.7, 0.36, 0.9, lit ? 'rgba(255,255,255,0.9)' : 'rgba(236,236,232,0.85)');             // label
      face(-0.6, 0.1, 0.72, 0.82, 'rgba(17,17,18,0.8)');                                                 // label: name
      face(-0.6, 0.6, 0.6, 0.63, 'rgba(17,17,18,0.35)');                                                 // label: two lines
      face(-0.6, 0.25, 0.52, 0.55, 'rgba(17,17,18,0.35)');
      face(-0.6, 0.6, 0.42, 0.46, lit ? 'rgb(255,104,61)' : 'rgb(150,150,148)');                        // label: stripe
      face(-0.5, 0.5, 0, 0.1, 'rgba(0,0,0,0.35)');                                                       // connector edge
      ctx.globalAlpha = 1;
    };

    // The outgoing cartridge: slide left along the slot, pop up out of it, drift off.
    const slide = easeInOut(clamp01(u / 0.6));
    const pop = backOut(clamp01((u - 0.6) / 0.45));
    const away = clamp01((u - 0.95) / 0.7);
    const rest = DZ - DEPTH;
    cart(-1.1 * slide - 1.5 * away * away, u < 0.6 ? rest : rest + (DEPTH + 0.28) * pop, 1 - away, u < 0.05);
    // The incoming one: drops straight down into the slot, then stays seated.
    if (u >= 0.7) cart(0, rest + 1.5 * (1 - drop * drop * drop), clamp01(drop * 3), drop >= 1);

    // Near half of the deck, over the cartridges: top strip and front face, with a status light.
    rect(-X, X, -DY, -SLOT, DZ, '#303032');
    rect(-CW - 0.06, CW + 0.06, -SLOT - 0.03, -SLOT, DZ, 'rgba(236,236,232,0.35)');
    wall(-X, X, -DY, 0, DZ, '#1c1c1e');
    for (let k = -11; k <= 11; k++) wall(k * 0.2 - 0.004, k * 0.2 + 0.004, -DY, 0.02, DZ - 0.02, 'rgba(236,236,232,0.07)'); // panel seams
    wall(-0.09, 0.09, -DY, 0.06, 0.1, seated ? 'rgb(255,59,29)' : 'rgba(236,236,232,0.18)');
    wall(-CW - 0.06, -CW + 0.02, -DY, 0.06, 0.1, 'rgba(236,236,232,0.14)');
    wall(CW - 0.02, CW + 0.06, -DY, 0.06, 0.1, 'rgba(236,236,232,0.14)');
  }

  let last = performance.now(), elapsed = 0;
  function loop(now) {
    const dt = Math.min(now - last, 120) / 1000;
    last = now;
    if (!reduced.matches && !document.hidden) {
      elapsed += dt;
      if (state.mode !== 'pause') {
        state.pos += dt * (state.mode === 'rew' ? -3.2 : 1.0);
      }
    }
    drawDeck();
    drawWave(elapsed);
    drawCart(elapsed);
    if (!reduced.matches) requestAnimationFrame(loop);
  }
  requestAnimationFrame(loop);
})();
