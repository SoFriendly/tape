// TAPE — Minimal Teenage Engineering / Nothing ASCII Engine
// 1. #ascii-deck : Live dual-reel magnetic cassette machine inside a matte-black hardware window + pointer magnetic field.
// 2. #ascii-wave : Crisp ink-on-paper (#111 / #ff3b1d on #f7f7f5) draggable magnetic waveform scrubber.
(() => {
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const glyphs = ' .,:;=+*#%@';
  const deckCanvas = document.getElementById('ascii-deck');
  const waveCanvas = document.getElementById('ascii-wave');

  const state = {
    mode: 'play', // play | rew | pause | rec
    phase: 0,
    scrub: 0.52,
    deckPtr: { x: -1, y: -1 },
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

  if (deckCanvas) {
    deckCanvas.addEventListener('pointermove', (e) => {
      const r = deckCanvas.getBoundingClientRect();
      state.deckPtr.x = e.clientX - r.left;
      state.deckPtr.y = e.clientY - r.top;
    });
    deckCanvas.addEventListener('pointerleave', () => { state.deckPtr.x = -1; state.deckPtr.y = -1; });
  }

  // 1. DUAL-REEL ASCII CASSETTE WINDOW (#ascii-deck)
  let deckHeat = new Float32Array(0), deckCols = 0;
  function drawDeck(t) {
    if (!deckCanvas) return;
    const CW = 7, CH = 10;
    const [ctx, w, h] = fit(deckCanvas, 9);
    const cols = Math.ceil(w / CW), rows = Math.ceil(h / CH);
    if (deckHeat.length !== cols * rows || deckCols !== cols) {
      deckHeat = new Float32Array(cols * rows);
      deckCols = cols;
    }

    const lx = w * 0.32, rx = w * 0.68, cy = h * 0.44;
    const maxR = Math.min(w * 0.16, h * 0.34);
    const hubR = maxR * 0.34;
    const ribbonY = h * 0.82;
    const headX = w * 0.50;
    const isRew = state.mode === 'rew';
    const isRec = state.mode === 'rec';
    const spin = state.phase * (isRew ? -3.4 : 1.0);

    for (let j = 0; j < rows; j++) {
      for (let i = 0; i < cols; i++) {
        const x = i * CW + 3, y = j * CH + 5, k = j * cols + i;
        if (!reduced.matches && state.deckPtr.x >= 0) {
          const d = Math.hypot(x - state.deckPtr.x, y - state.deckPtr.y);
          if (d < 85 && Math.random() < (1 - d / 85) * 0.65) deckHeat[k] = 1;
        }
        const hot = (deckHeat[k] *= 0.91);

        let ch = '', col = '';
        const dl = Math.hypot(x - lx, y - cy), al = Math.atan2(y - cy, x - lx);
        const dr = Math.hypot(x - rx, y - cy), ar = Math.atan2(y - cy, x - rx);
        const leftOuter = maxR * (0.88 + 0.06 * Math.sin(t * 0.25));
        const rightOuter = maxR * (0.88 - 0.06 * Math.sin(t * 0.25));

        const evalReel = (d, a, outer) => {
          if (d < hubR * 0.40) return { g: '·', c: '#33353a' };
          if (d < hubR) {
            const tooth = Math.cos((a - spin) * 3);
            if (tooth > 0.55) return { g: '#', c: isRec ? '#ff3b1d' : '#ff683d' };
            return { g: ':', c: '#66686e' };
          }
          if (d <= outer) {
            const groove = (1 + Math.sin(d * 0.72 - spin * 2.2)) * 0.5;
            const spoke = (1 + Math.sin((a - spin) * 6)) * 0.5;
            const v = groove * 0.72 + spoke * 0.28;
            const gi = Math.min(glyphs.length - 1, Math.max(2, Math.floor(v * glyphs.length)));
            const rim = d > outer - 4.5;
            return {
              g: glyphs[gi],
              c: rim ? '#ff683d' : `rgba(236,236,232,${0.24 + v * 0.58})`
            };
          }
          return null;
        };

        const rlHit = evalReel(dl, al, leftOuter);
        const rrHit = evalReel(dr, ar, rightOuter);

        if (rlHit) { ch = rlHit.g; col = rlHit.c; }
        else if (rrHit) { ch = rrHit.g; col = rrHit.c; }
        else if (Math.abs(y - ribbonY) < CH * 0.95 && x > w * 0.16 && x < w * 0.84) {
          const wave = Math.sin(x * 0.08 - spin * 6.0) * 0.5 + 0.5;
          const nearHead = Math.abs(x - headX) < 26;
          ch = nearHead
            ? glyphs[6 + ((i + Math.floor(t * 14)) % 5)]
            : (Math.abs(y - ribbonY) < 4 ? (wave > 0.5 ? '=' : '-') : (wave > 0.75 ? ':' : '.'));
          col = nearHead ? '#ff3b1d' : (isRew ? '#ff683d' : 'rgba(236,236,232,0.45)');
        } else if (Math.abs(x - headX) < CW * 1.6 && y > ribbonY - 24 && y < ribbonY - 6) {
          ch = y < ribbonY - 15 ? '█' : '▼';
          col = '#ff3b1d';
        } else if (i % 6 === 0 && j % 3 === 0) {
          ch = '·';
          col = '#1e2024';
        }

        if (hot > 0.18) {
          ch = glyphs[Math.min(glyphs.length - 1, 2 + Math.floor(hot * 8))];
          col = `rgba(255,59,29,${0.35 + hot * 0.65})`;
        }

        if (ch) {
          ctx.fillStyle = col;
          ctx.fillText(ch, x, y);
        }
      }
    }
  }

  // 2. INK-ON-PAPER MAGNETIC WAVEFORM SCRUBBER (#ascii-wave)
  function drawWave(t) {
    if (!waveCanvas) return;
    const CW = 7, CH = 9;
    const [ctx, w, h] = fit(waveCanvas, 8.5);
    const cols = Math.ceil(w / CW), rows = Math.ceil(h / CH);
    const mid = rows / 2;
    const playCol = Math.round(state.scrub * (cols - 1));
    const spikes = [0.14, 0.52, 0.72, 0.88];

    for (let i = 0; i < cols; i++) {
      const u = i / Math.max(1, cols - 1);
      let amp = 0.16 + 0.14 * Math.sin(u * 28 + t * 0.9) + 0.09 * Math.cos(u * 55 - t * 0.6);
      let isSpike = false;
      for (const s of spikes) {
        const d = Math.abs(u - s);
        if (d < 0.036) {
          amp += (1 - d / 0.036) * 0.58;
          if (d < 0.014) isSpike = true;
        }
      }
      const span = Math.max(1, Math.round(amp * (rows * 0.44)));
      const isHead = i === playCol;

      for (let j = 0; j < rows; j++) {
        const dist = Math.abs(j - mid);
        if (isHead) {
          ctx.fillStyle = '#ff3b1d';
          ctx.fillText('█', i * CW + 2, j * CH + 4);
        } else if (dist <= span) {
          const norm = 1 - dist / (span + 0.1);
          const ch = glyphs[Math.min(glyphs.length - 1, Math.max(2, Math.floor(norm * glyphs.length)))];
          ctx.fillStyle = isSpike
            ? '#ff3b1d'
            : (i < playCol ? 'rgba(17,17,17,0.78)' : 'rgba(17,17,17,0.22)');
          ctx.fillText(ch, i * CW + 2, j * CH + 4);
        } else if (j === Math.round(mid)) {
          ctx.fillStyle = 'rgba(17,17,17,0.14)';
          ctx.fillText('·', i * CW + 2, j * CH + 4);
        }
      }
    }
  }

  // 3. KINETIC ASCII T · A · P · E STEP-SEQUENCER LETTERS (.tape-glyph)
  const letterCanvases = [...document.querySelectorAll('.tape-glyph')];
  const letterMaps = letterCanvases.map((c) => {
    const ch = c.dataset.letter || 'T';
    const off = document.createElement('canvas');
    off.width = 96; off.height = 96;
    const octx = off.getContext('2d');
    octx.font = '700 84px "Inter", -apple-system, sans-serif';
    octx.textAlign = 'center';
    octx.textBaseline = 'middle';
    octx.fillText(ch, 48, 52);
    const data = octx.getImageData(0, 0, 96, 96).data;
    const pts = [];
    for (let y = 4; y < 96; y += 6) {
      for (let x = 4; x < 96; x += 5) {
        if (data[(y * 96 + x) * 4 + 3] > 100) pts.push([x, y]);
      }
    }
    const st = { canvas: c, pts, hover: 0, ptr: { x: -1, y: -1 } };
    const card = c.closest('.spec-col') || c;
    card.addEventListener('pointerenter', () => { st.hover = 1; });
    card.addEventListener('pointerleave', () => { st.hover = 0; st.ptr.x = -1; });
    c.addEventListener('pointermove', (e) => {
      const r = c.getBoundingClientRect();
      st.ptr.x = ((e.clientX - r.left) / r.width) * 96;
      st.ptr.y = ((e.clientY - r.top) / r.height) * 96;
    });
    return st;
  });

  function drawLetters(t) {
    const step = Math.floor(t * 1.1) % 4;
    const beat = Math.floor(t * 4);
    letterMaps.forEach((m, idx) => {
      const [ctx, w, h] = fit(m.canvas, 7.5);
      const sx = w / 96, sy = h / 96;
      const active = m.hover > 0 || idx === step;
      for (const [x, y] of m.pts) {
        let dx = 0, dy = 0, near = 0;
        if (m.ptr.x >= 0) {
          const ox = x - m.ptr.x, oy = y - m.ptr.y, d = Math.hypot(ox, oy) || 1;
          if (d < 26) {
            near = (1 - d / 26) ** 2;
            dx = (ox / d) * near * 10;
            dy = (oy / d) * near * 10;
          }
        }
        const wave = (x * 7 + y * 13 + beat) % 4;
        const g = near > 0.05 ? glyphs[3 + Math.floor(Math.random() * 6)] : glyphs[6 + wave];
        ctx.fillStyle = (near > 0.05 || active)
          ? (m.hover > 0 || near > 0.05 ? '#ff3b1d' : (wave > 1 ? '#ff3b1d' : '#111111'))
          : 'rgba(17,17,17,0.78)';
        ctx.fillText(g, (x + dx) * sx, (y + dy) * sy);
      }
    });
  }

  let last = performance.now(), elapsed = 0;
  function loop(now) {
    const dt = Math.min(now - last, 120) / 1000;
    last = now;
    if (!reduced.matches && !document.hidden) {
      elapsed += dt;
      if (state.mode !== 'pause') {
        state.phase += dt * (state.mode === 'rew' ? 1.8 : 1.0);
      }
    }
    drawDeck(elapsed);
    drawWave(elapsed);
    drawLetters(elapsed);
    if (!reduced.matches) requestAnimationFrame(loop);
  }
  requestAnimationFrame(loop);
})();
