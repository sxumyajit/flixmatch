/* FlixMatch — High-Performance Deep-Space Particle Title Engine (Canvas2D)
 * Uses pre-rendered glowing star sprites, adaptive device counts, title sampling
 * cache, automatic tab-hidden pause, and reduced DPR for silky 60 FPS on
 * phones, tablets, laptops, PCs, and Smart TVs.
 * Exposes window.FlixParticles.{ formTitle(text, accentHex), release() }.
 */

(function () {
  "use strict";

  const canvas = document.getElementById("velvet-bg");
  if (!canvas) return;
  const ctx = canvas.getContext("2d", { alpha: true });
  if (!ctx) return;

  const prefersReduced =
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const hasFinePointer =
    window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches;

  // Offscreen sampling canvas used to turn any movie title into particle coordinates
  const sampleCanvas = document.createElement("canvas");
  const sCtx = sampleCanvas.getContext("2d", { willReadFrequently: true });
  const titleCache = new Map(); // memoizes sampled coordinates so repeat hovers are 0 ms

  // Pre-render soft glowing circular star sprites (eliminates 2,800 arc() + rgba() allocs/frame!)
  function makeStarSprite(r, g, b) {
    const c = document.createElement("canvas");
    c.width = 16;
    c.height = 16;
    const gctx = c.getContext("2d");
    const grad = gctx.createRadialGradient(8, 8, 0.5, 8, 8, 7.5);
    grad.addColorStop(0, `rgba(${r},${g},${b},1)`);
    grad.addColorStop(0.45, `rgba(${r},${g},${b},0.65)`);
    grad.addColorStop(1, `rgba(${r},${g},${b},0)`);
    gctx.fillStyle = grad;
    gctx.fillRect(0, 0, 16, 16);
    return c;
  }
  const spriteWhite = makeStarSprite(255, 250, 245);
  const spriteGold = makeStarSprite(255, 214, 118);
  let spriteAccent = makeStarSprite(229, 45, 65);
  let lastAccentKey = "229,45,65";

  let W = window.innerWidth;
  let H = window.innerHeight;
  // Cap DPR at 1.5 (cuts 4K/Retina pixel fill-rate by ~45-60% with crisp output!)
  let dpr = Math.min(window.devicePixelRatio || 1, 1.5);
  let isLowPower = W < 720 || !hasFinePointer;

  function resize() {
    W = Math.max(320, window.innerWidth);
    H = Math.max(200, window.innerHeight);
    dpr = Math.min(window.devicePixelRatio || 1, W < 720 ? 1.25 : 1.5);
    isLowPower = W < 720 || !hasFinePointer;
    canvas.width = Math.floor(W * dpr);
    canvas.height = Math.floor(H * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    titleCache.clear();
  }
  let resizeTimer = null;
  window.addEventListener(
    "resize",
    () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(resize, 120);
    },
    { passive: true }
  );
  resize();

  // Adaptive particle counts: silky smooth on phones/tablets, dense & crisp on desktop/TV
  const COUNT = W < 640 ? 850 : W < 1024 ? 1350 : 2100;
  const px = new Float32Array(COUNT);
  const py = new Float32Array(COUNT);
  const vx = new Float32Array(COUNT);
  const vy = new Float32Array(COUNT);
  const hx = new Float32Array(COUNT);
  const hy = new Float32Array(COUNT);
  const tx = new Float32Array(COUNT);
  const ty = new Float32Array(COUNT);
  const assigned = new Uint8Array(COUNT);
  const size = new Float32Array(COUNT);
  const depth = new Float32Array(COUNT);
  const phase = new Float32Array(COUNT);
  const hueType = new Uint8Array(COUNT);
  const releaseDelay = new Float32Array(COUNT);
  const scatterBlend = new Float32Array(COUNT);
  let haloAlpha = 0;

  for (let i = 0; i < COUNT; i++) {
    const x = Math.random() * W;
    const y = Math.random() * H;
    px[i] = hx[i] = tx[i] = x;
    py[i] = hy[i] = ty[i] = y;
    const d = 0.28 + Math.random() * 0.92;
    depth[i] = d;
    size[i] = (0.85 + Math.random() * 1.55) * (0.68 + 0.32 * d);
    phase[i] = Math.random() * Math.PI * 2;
    const r = Math.random();
    hueType[i] = r < 0.70 ? 0 : r < 0.88 ? 1 : 2;
    vx[i] = (Math.random() - 0.5) * 0.35;
    vy[i] = (Math.random() - 0.5) * 0.35;
  }

  let forming = false;
  let activeTitle = "";
  let titleFormedAt = 0;
  let accentRGB = [229, 9, 20];
  let releaseTimer = null;
  let mouseX = -9999;
  let mouseY = -9999;
  let mouseNormX = 0.5;
  let mouseNormY = 0.5;
  let rafId = null;

  // Particle-to-Info-Board morph lifecycle:
  // 0 = idle deep space
  // 1 = gather & spell title
  // 2 = morph into exact rounded-rect border & surface
  // 3 = hand off surface to real modal while keeping border particles ALIVE
  // 4 = living starlight particle border orbiting the open Info Board
  // 5 = closing / returning particles smoothly back into deep space
  // 6 = leaving outer card -> gathering tightly around clicked suggestion card
  // 7 = expanding suggestion card frame back into the full new Info Board
  let warpPhase = 0;
  let warpStart = 0;
  let warpGatherMs = 620;
  let warpCallback = null;
  let warpCallbackFired = false;
  let warpAlphaFade = 1;
  let cardRect = { x: 0, y: 0, w: 600, h: 480, r: 16 };
  let targetRect = { x: 0, y: 0, w: 600, h: 480, r: 16 };
  let swapFromRect = { x: 0, y: 0, w: 120, h: 180, r: 10 };
  let swapToRect = { x: 0, y: 0, w: 900, h: 620, r: 18 };
  let swapMidRect = { x: 0, y: 0, w: 120, h: 180, r: 10 };
  let swapHoldMs = 150;
  let swapInHold = false;
  const morphTx = new Float32Array(COUNT);
  const morphTy = new Float32Array(COUNT);
  const morphU = new Float32Array(COUNT); // normalized perimeter coordinate [0..1) for live orbit
  const morphRole = new Uint8Array(COUNT); // 0 = border frame, 1 = interior surface, 2 = ambient
  // True quadratic Bezier exit path buffers (P0 = border -> P1 = curved ribbon arc -> P2 = home star)
  const exitP0x = new Float32Array(COUNT);
  const exitP0y = new Float32Array(COUNT);
  const exitP1x = new Float32Array(COUNT);
  const exitP1y = new Float32Array(COUNT);
  const exitP2x = new Float32Array(COUNT);
  const exitP2y = new Float32Array(COUNT);
  const exitDurMs = new Float32Array(COUNT);
  const curAlpha = new Float32Array(COUNT);
  const curSize = new Float32Array(COUNT);
  let borderPointFn = null;
  let orbitOffset = 0; // ALWAYS starts at 0 on entry to Phase 4 -> zero teleport!
  let orbitRamp = 0;
  let bgOverlayAlpha = 0;
  let surfaceWashAlpha = 0;
  let lastNow = performance.now();

  function traceRoundRect(x, y, w, h, r) {
    const rad = Math.min(r, w * 0.5, h * 0.5);
    ctx.beginPath();
    ctx.moveTo(x + rad, y);
    ctx.lineTo(x + w - rad, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + rad);
    ctx.lineTo(x + w, y + h - rad);
    ctx.quadraticCurveTo(x + w, y + h, x + w - rad, y + h);
    ctx.lineTo(x + rad, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - rad);
    ctx.lineTo(x, y + rad);
    ctx.quadraticCurveTo(x, y, x + rad, y);
    ctx.closePath();
  }

  function makeBorderSampler(rect) {
    const { x, y, w, h, r } = rect;
    const rad = Math.min(r, w * 0.5, h * 0.5);
    const perimTop = Math.max(0, w - 2 * rad);
    const perimSide = Math.max(0, h - 2 * rad);
    const perimCorner = Math.PI * 0.5 * rad;
    const totalPerim = Math.max(1, 2 * (perimTop + perimSide) + 4 * perimCorner);

    return function pointOnBorder(u) {
      let d = (((u % 1) + 1) % 1) * totalPerim;
      if (d < perimTop) return [x + rad + d, y];
      d -= perimTop;
      if (d < perimCorner) {
        const a = -Math.PI / 2 + (d / Math.max(perimCorner, 1)) * (Math.PI / 2);
        return [x + w - rad + Math.cos(a) * rad, y + rad + Math.sin(a) * rad];
      }
      d -= perimCorner;
      if (d < perimSide) return [x + w, y + rad + d];
      d -= perimSide;
      if (d < perimCorner) {
        const a = (d / Math.max(perimCorner, 1)) * (Math.PI / 2);
        return [x + w - rad + Math.cos(a) * rad, y + h - rad + Math.sin(a) * rad];
      }
      d -= perimCorner;
      if (d < perimTop) return [x + w - rad - d, y + h];
      d -= perimTop;
      if (d < perimCorner) {
        const a = Math.PI / 2 + (d / Math.max(perimCorner, 1)) * (Math.PI / 2);
        return [x + rad + Math.cos(a) * rad, y + h - rad + Math.sin(a) * rad];
      }
      d -= perimCorner;
      if (d < perimSide) return [x, y + h - rad - d];
      d -= perimSide;
      const a = Math.PI + (d / Math.max(perimCorner, 1)) * (Math.PI / 2);
      return [x + rad + Math.cos(a) * rad, y + rad + Math.sin(a) * rad];
    };
  }

  function assignCardMorphTargets(rect) {
    borderPointFn = makeBorderSampler(rect);
    const { x, y, w, h } = rect;
    const borderCount = Math.floor(COUNT * 0.62);
    const fillCount = Math.floor(COUNT * 0.30);
    for (let i = 0; i < COUNT; i++) {
      if (i < borderCount) {
        const u = i / borderCount;
        const pt = borderPointFn(u);
        morphU[i] = u;
        morphTx[i] = pt[0];
        morphTy[i] = pt[1];
        morphRole[i] = 0;
      } else if (i < borderCount + fillCount) {
        morphU[i] = 0;
        morphTx[i] = x + 12 + Math.random() * Math.max(10, w - 24);
        morphTy[i] = y + 12 + Math.random() * Math.max(10, h - 24);
        morphRole[i] = 1;
      } else {
        morphU[i] = 0;
        morphTx[i] = hx[i];
        morphTy[i] = hy[i];
        morphRole[i] = 2;
      }
    }
  }

  function updateCardRect(rect) {
    if (!rect || rect.w < 100 || rect.h < 100) return;
    targetRect = { x: rect.x, y: rect.y, w: rect.w, h: rect.h, r: rect.r };
  }

  function hexToRGB(hex) {
    if (!hex || typeof hex !== "string") return [229, 9, 20];
    const clean = hex.replace("#", "").trim();
    if (clean.length === 3) {
      return [
        parseInt(clean[0] + clean[0], 16) || 229,
        parseInt(clean[1] + clean[1], 16) || 9,
        parseInt(clean[2] + clean[2], 16) || 20,
      ];
    }
    if (clean.length === 6) {
      return [
        parseInt(clean.slice(0, 2), 16) || 229,
        parseInt(clean.slice(2, 4), 16) || 9,
        parseInt(clean.slice(4, 6), 16) || 20,
      ];
    }
    return [229, 9, 20];
  }

  function wrapTitleLines(text, maxChars) {
    const clean = String(text || "").trim();
    if (clean.length <= maxChars) return [clean];
    const words = clean.split(/\s+/);
    const lines = [];
    let cur = "";
    for (const w of words) {
      const next = cur ? `${cur} ${w}` : w;
      if (next.length > maxChars && cur) {
        lines.push(cur);
        cur = w;
        if (lines.length === 2) break;
      } else {
        cur = next;
      }
    }
    if (cur && lines.length < 2) lines.push(cur);
    return lines;
  }

  function sampleTitleTargets(title) {
    const key = title.toUpperCase();
    if (titleCache.has(key)) return titleCache.get(key);

    const sw = Math.max(320, Math.floor(W));
    const sh = Math.max(170, Math.floor(Math.min(H * 0.44, 340)));
    sampleCanvas.width = sw;
    sampleCanvas.height = sh;
    sCtx.clearRect(0, 0, sw, sh);

    const lines = wrapTitleLines(title, W < 720 ? 14 : 22);
    const longest = Math.max(...lines.map((l) => l.length), 1);
    let fontSize = Math.floor(
      Math.min(sw * 0.11, (sw * 0.82) / (longest * 0.66), sh * (lines.length > 1 ? 0.38 : 0.50))
    );
    fontSize = Math.max(32, Math.min(fontSize, 108));

    sCtx.fillStyle = "#fff";
    sCtx.textAlign = "center";
    sCtx.textBaseline = "middle";
    // Keep bold Arial Black for crisp, even starlight particle letters!
    sCtx.font = `900 ${fontSize}px "Arial Black", "Helvetica Neue", Arial, sans-serif`;

    const maxMeasured = Math.max(...lines.map((l) => sCtx.measureText(l.toUpperCase()).width), 1);
    if (maxMeasured > sw * 0.84) {
      fontSize = Math.max(28, Math.floor(fontSize * ((sw * 0.84) / maxMeasured)));
      sCtx.font = `900 ${fontSize}px "Arial Black", "Helvetica Neue", Arial, sans-serif`;
    }

    const lineGap = fontSize * 1.18;
    const centerY = sh * 0.50;
    const startY = centerY - ((lines.length - 1) * lineGap) / 2;
    lines.forEach((line, idx) => {
      sCtx.fillText(line.toUpperCase(), sw / 2, startY + idx * lineGap);
    });

    const data = sCtx.getImageData(0, 0, sw, sh).data;
    let step = W < 720 ? 5 : 4;
    let pts = [];
    // Account for taller wrapped navbar on phones so formed title stays clearly visible!
    const offsetY = W < 720 ? Math.max(118, H * 0.17) : Math.max(76, H * 0.16);
    for (let attempt = 0; attempt < 3; attempt++) {
      pts = [];
      for (let y = 0; y < sh; y += step) {
        for (let x = 0; x < sw; x += step) {
          if (data[(y * sw + x) * 4 + 3] > 165) {
            pts.push([x, y + offsetY]);
          }
        }
      }
      if (pts.length > COUNT * 0.90 && step < 10) {
        step += 1;
      } else {
        break;
      }
    }

    for (let i = pts.length - 1; i > 0; i--) {
      const j = (Math.random() * (i + 1)) | 0;
      const tmp = pts[i];
      pts[i] = pts[j];
      pts[j] = tmp;
    }
    if (titleCache.size >= 18) {
      const firstKey = titleCache.keys().next().value;
      titleCache.delete(firstKey);
    }
    titleCache.set(key, pts);
    return pts;
  }

  function formTitle(title, accentHex) {
    if (!title || prefersReduced) return;
    clearTimeout(releaseTimer);
    const trimmed = title.trim();
    if (forming && trimmed === activeTitle) return;

    activeTitle = trimmed;
    titleFormedAt = performance.now();
    accentRGB = hexToRGB(accentHex);
    const ar = Math.min(255, accentRGB[0] + 55);
    const ag = Math.min(255, accentRGB[1] + 55);
    const ab = Math.min(255, accentRGB[2] + 55);
    const aKey = `${ar},${ag},${ab}`;
    if (aKey !== lastAccentKey) {
      lastAccentKey = aKey;
      spriteAccent = makeStarSprite(ar, ag, ab);
    }
    forming = true;

    const pts = sampleTitleTargets(trimmed);
    if (!pts.length) return;

    const titleCap = Math.min(Math.floor(COUNT * 0.90), Math.max(pts.length, Math.floor(COUNT * 0.72)));
    for (let i = 0; i < COUNT; i++) {
      if (i < titleCap) {
        const p = pts[i % pts.length];
        tx[i] = p[0];
        ty[i] = p[1];
        assigned[i] = 1;
        releaseDelay[i] = 0;
        vx[i] *= 0.2;
        vy[i] *= 0.2;
      } else {
        assigned[i] = 0;
        tx[i] = hx[i];
        ty[i] = hy[i];
      }
    }
  }

  function release(delayMs = 140) {
    clearTimeout(releaseTimer);
    releaseTimer = setTimeout(() => {
      // Never cancel an active card morph / live border / spiral-ribbon exit!
      if (!forming || warpPhase !== 0) return;
      forming = false;
      activeTitle = "";
      const nowMs = performance.now();
      for (let i = 0; i < COUNT; i++) {
        if (assigned[i]) {
          const distNorm = Math.min(1, Math.hypot(px[i] - W * 0.5, py[i] - H * 0.28) / (W * 0.42));
          releaseDelay[i] = nowMs + (1 - distNorm) * 260 + Math.random() * 240;
          const ang = Math.atan2(py[i] - H * 0.30, px[i] - W * 0.5) + (Math.random() - 0.5) * 1.1;
          const spd = 0.45 + Math.random() * 1.15;
          vx[i] = Math.cos(ang) * spd;
          vy[i] = Math.sin(ang) * spd - 0.22;
        }
      }
    }, delayMs);
  }

  function computeDefaultCardRect() {
    const isMob = W <= 720;
    const mw = isMob ? Math.max(280, W - 20) : Math.min(900, W - 40);
    const mh = isMob ? Math.min(H * 0.86, 680) : Math.min(H * 0.80, 620);
    return {
      x: (W - mw) * 0.5,
      y: (H - mh) * 0.5,
      w: mw,
      h: mh,
      r: isMob ? 14 : 18,
    };
  }

  function playCardMorph(title, accentHex, { onReveal, getRect, fastGather = false } = {}) {
    if (!title || prefersReduced) {
      if (onReveal) onReveal();
      return;
    }
    if (warpPhase === 1 || warpPhase === 2) return;
    clearTimeout(releaseTimer);

    const alreadySpelled = forming && activeTitle === title.trim();
    if (!alreadySpelled) {
      activeTitle = "";
      formTitle(title, accentHex);
    }

    const rect = (getRect && getRect()) || computeDefaultCardRect();
    cardRect = { x: rect.x, y: rect.y, w: rect.w, h: rect.h, r: rect.r };
    targetRect = { x: rect.x, y: rect.y, w: rect.w, h: rect.h, r: rect.r };
    assignCardMorphTargets(cardRect);

    // Ensure the formed title stays readable even if the user clicked instantly after hovering!
    const nowMs = performance.now();
    const visibleMs = alreadySpelled ? Math.max(0, nowMs - titleFormedAt) : 0;
    const minReadMs = 820;
    warpGatherMs = visibleMs >= 550 ? 220 : Math.max(260, minReadMs - visibleMs);
    warpPhase = 1;
    warpStart = nowMs;
    warpCallback = onReveal || null;
    warpCallbackFired = false;
    warpAlphaFade = 1;
    orbitOffset = 0;
    orbitRamp = 0;
    document.body.classList.add("title-forming", "card-warping");
    document.body.classList.remove("card-border-live");
  }

  // True quadratic-Bezier unspooling path:
  // Border particles peel sequentially near the top-right close corner, sweep gracefully along
  // a curved clockwise arc outward, and land EXACTLY at their calm home stars (zero bounce, zero snap!).
  function returnFromCard(onDone) {
    if (warpPhase === 0) {
      document.body.classList.remove("title-forming", "card-warping", "card-border-live");
      if (onDone) onDone();
      return;
    }
    const cx = cardRect.x + cardRect.w * 0.5;
    const cy = cardRect.y + cardRect.h * 0.5;
    const nowMs = performance.now();
    // Start wave near top-right corner (right next to the X close button)
    const startU = ((0.22 + orbitOffset) % 1 + 1) % 1;
    const maxSpread = Math.min(W, H) * 0.24;

    for (let i = 0; i < COUNT; i++) {
      assigned[i] = 0;
      const sx = px[i];
      const sy = py[i];
      const dx = sx - cx;
      const dy = sy - cy;
      const len = Math.max(1, Math.hypot(dx, dy));
      const nx = dx / len;
      const ny = dy / len;
      // Clockwise tangent vector sweeps particles along a graceful curved ribbon
      const tanX = -ny;
      const tanY = nx;

      // Guarantee each particle's destination star is cleanly inside viewport
      const destX = Math.max(12, Math.min(W - 12, hx[i]));
      const destY = Math.max(12, Math.min(H - 12, hy[i]));
      hx[i] = destX;
      hy[i] = destY;

      exitP0x[i] = sx;
      exitP0y[i] = sy;
      exitP2x[i] = destX;
      exitP2y[i] = destY;

      if (morphRole[i] === 0) {
        const uCur = ((morphU[i] + orbitOffset) % 1 + 1) % 1;
        const order = ((uCur - startU) % 1 + 1) % 1;
        releaseDelay[i] = nowMs + order * 340;
        exitDurMs[i] = 860 + (i % 5) * 45;
        const arcOut = maxSpread * (0.55 + ((i * 17) % 10) * 0.05);
        const arcTan = maxSpread * (0.65 + ((i * 31) % 10) * 0.04);
        exitP1x[i] = sx + nx * arcOut + tanX * arcTan;
        exitP1y[i] = sy + ny * arcOut + tanY * arcTan;
      } else {
        releaseDelay[i] = nowMs + Math.random() * 140;
        exitDurMs[i] = 700 + Math.random() * 160;
        exitP1x[i] = sx + (nx * 45 + tanX * 35);
        exitP1y[i] = sy + (ny * 45 + tanY * 35);
      }
      vx[i] = 0;
      vy[i] = 0;
      scatterBlend[i] = 0;
      tx[i] = destX;
      ty[i] = destY;
    }
    warpPhase = 5;
    warpStart = nowMs;
    warpCallback = onDone || null;
    warpCallbackFired = false;
    forming = false;
    activeTitle = "";
    // Brighten background cards immediately while keeping canvas above fading modal
    document.body.classList.remove("title-forming");
  }

  function playCardSwap(fromRect, accentHex, onReveal) {
    if (!fromRect || fromRect.w < 20 || fromRect.h < 20 || prefersReduced) {
      if (onReveal) onReveal();
      return;
    }
    if (warpPhase === 6 || warpPhase === 7) return;
    clearTimeout(releaseTimer);

    // Smoothly shift accent sprite to the clicked suggestion's signature color
    accentRGB = hexToRGB(accentHex);
    const ar = Math.min(255, accentRGB[0] + 55);
    const ag = Math.min(255, accentRGB[1] + 55);
    const ab = Math.min(255, accentRGB[2] + 55);
    const aKey = `${ar},${ag},${ab}`;
    if (aKey !== lastAccentKey) {
      lastAccentKey = aKey;
      spriteAccent = makeStarSprite(ar, ag, ab);
    }

    swapFromRect = { x: cardRect.x, y: cardRect.y, w: cardRect.w, h: cardRect.h, r: cardRect.r };
    swapMidRect = { x: fromRect.x, y: fromRect.y, w: fromRect.w, h: fromRect.h, r: fromRect.r || 10 };
    swapToRect = computeDefaultCardRect();
    // Use actual current modal rect as destination when available for pixel-exact expansion!
    if (targetRect.w >= 180 && targetRect.h >= 180) {
      swapToRect = { x: targetRect.x, y: targetRect.y, w: targetRect.w, h: targetRect.h, r: targetRect.r };
    }

    targetRect = { x: swapMidRect.x, y: swapMidRect.y, w: swapMidRect.w, h: swapMidRect.h, r: swapMidRect.r };
    borderPointFn = makeBorderSampler(cardRect);
    const borderCount = Math.floor(COUNT * 0.62);
    for (let i = 0; i < COUNT; i++) {
      if (i < borderCount) {
        morphRole[i] = 0;
        morphU[i] = ((morphU[i] + orbitOffset) % 1 + 1) % 1;
      }
    }
    orbitOffset = 0;
    orbitRamp = 0;
    swapInHold = false;
    warpPhase = 6;
    warpStart = performance.now();
    warpCallback = onReveal || null;
    warpCallbackFired = false;
    forming = false;
    activeTitle = "";
    document.body.classList.add("card-warping", "card-border-live");
  }

  // Diagonal starlight comet sweep (triggered when switching Hero Billboard via Next Pick / dots)
  let sweepActive = false;
  let sweepStart = 0;
  let sweepDur = 680;
  let sweepDir = 1;
  let sweepAccent = [229, 9, 20];

  function playHeroSweep(accentHex, dir = 1) {
    if (prefersReduced || warpPhase !== 0) return;
    sweepAccent = hexToRGB(accentHex);
    const ar = Math.min(255, sweepAccent[0] + 65);
    const ag = Math.min(255, sweepAccent[1] + 65);
    const ab = Math.min(255, sweepAccent[2] + 65);
    const aKey = `${ar},${ag},${ab}`;
    if (aKey !== lastAccentKey) {
      lastAccentKey = aKey;
      spriteAccent = makeStarSprite(ar, ag, ab);
    }
    sweepDir = dir >= 0 ? 1 : -1;
    sweepStart = performance.now();
    sweepActive = true;
  }

  function isCardActive() {
    return warpPhase !== 0;
  }

  window.FlixParticles = {
    formTitle,
    release,
    playCardWarp: playCardMorph,
    playCardMorph,
    playCardSwap,
    playHeroSweep,
    updateCardRect,
    returnFromCard,
    isCardActive,
  };

  // Allow gentle star parting on both mouse hover AND touch drag (passive — never blocks scrolling!)
  window.addEventListener(
    "pointermove",
    (e) => {
      mouseX = e.clientX;
      mouseY = e.clientY;
      mouseNormX = e.clientX / Math.max(W, 1);
      mouseNormY = e.clientY / Math.max(H, 1);
    },
    { passive: true }
  );
  window.addEventListener(
    "pointerup",
    () => {
      if (!hasFinePointer) {
        mouseX = -9999;
        mouseY = -9999;
      }
    },
    { passive: true }
  );
  window.addEventListener("pointerleave", () => {
    mouseX = -9999;
    mouseY = -9999;
  });

  function drawSpaceBackdrop(dt) {
    ctx.clearRect(0, 0, W, H);
    const kHalo = 1 - Math.exp(-(forming ? 6 : 3.5) * dt);
    haloAlpha += ((forming ? 1 : 0) - haloAlpha) * kHalo;

    const targetBgOverlay =
      warpPhase === 1 ? 0.86
      : warpPhase === 2 ? 0.86
      : warpPhase === 3 ? 0.84 * warpAlphaFade
      : 0;
    bgOverlayAlpha += (targetBgOverlay - bgOverlayAlpha) * (1 - Math.exp(-8 * dt));

    if (bgOverlayAlpha > 0.01) {
      ctx.fillStyle = `rgba(3, 2, 7, ${bgOverlayAlpha.toFixed(3)})`;
      ctx.fillRect(0, 0, W, H);
    } else if (warpPhase === 0 && haloAlpha > 0.015) {
      // Full-viewport soft radial feather (never clipped to a rectangle!) so zero black box or seam appears
      const radius = Math.min(Math.max(W * 0.42, 320), Math.max(W, H) * 0.56);
      const band = ctx.createRadialGradient(
        W * 0.5, Math.max(150, H * 0.28), 10,
        W * 0.5, Math.max(150, H * 0.28), radius
      );
      band.addColorStop(0, `rgba(2, 1, 5, ${(0.38 * haloAlpha).toFixed(3)})`);
      band.addColorStop(0.5, `rgba(2, 1, 5, ${(0.16 * haloAlpha).toFixed(3)})`);
      band.addColorStop(1, "rgba(2, 1, 5, 0)");
      ctx.fillStyle = band;
      ctx.fillRect(0, 0, W, H);
    }

    // Keep subtle deep-space cosmos glow visible on ALL devices (just 1 radial fill!)
    const nebulaAlpha = 1 - Math.max(haloAlpha * 0.65, bgOverlayAlpha * 0.75);
    if (nebulaAlpha > 0.08) {
      const g1 = ctx.createRadialGradient(
        W * (0.3 + (mouseNormX - 0.5) * 0.14),
        H * (0.28 + (mouseNormY - 0.5) * 0.14),
        0,
        W * 0.5,
        H * 0.45,
        Math.max(W, H) * 0.72
      );
      g1.addColorStop(0, `rgba(92, 16, 40, ${(0.14 * nebulaAlpha).toFixed(2)})`);
      g1.addColorStop(0.5, `rgba(18, 12, 42, ${(0.11 * nebulaAlpha).toFixed(2)})`);
      g1.addColorStop(1, "rgba(0, 0, 2, 0)");
      ctx.fillStyle = g1;
      ctx.fillRect(0, 0, W, H);
    }
  }

  // Initialize continuous alpha & size buffers cleanly so first frame never pops
  for (let i = 0; i < COUNT; i++) {
    curAlpha[i] = 0.5 * depth[i];
    curSize[i] = size[i] * 2.25;
  }

  const start = performance.now();
  function frame(now) {
    if (document.hidden) {
      rafId = null;
      lastNow = now;
      return;
    }
    const dt = Math.min(0.05, Math.max(0.001, (now - lastNow) * 0.001));
    lastNow = now;
    const t = (now - start) * 0.001;

    // Smoothly glide cardRect toward real measured targetRect (eliminates resize/load jumps!)
    if (warpPhase === 2 || warpPhase === 3 || warpPhase === 4) {
      const kRect = 1 - Math.exp(-9 * dt);
      const dxR = Math.abs(targetRect.x - cardRect.x) + Math.abs(targetRect.y - cardRect.y) + Math.abs(targetRect.w - cardRect.w) + Math.abs(targetRect.h - cardRect.h);
      if (dxR > 0.4) {
        cardRect.x += (targetRect.x - cardRect.x) * kRect;
        cardRect.y += (targetRect.y - cardRect.y) * kRect;
        cardRect.w += (targetRect.w - cardRect.w) * kRect;
        cardRect.h += (targetRect.h - cardRect.h) * kRect;
        cardRect.r += (targetRect.r - cardRect.r) * kRect;
        borderPointFn = makeBorderSampler(cardRect);
        for (let i = 0; i < COUNT; i++) {
          if (morphRole[i] === 0) {
            const pt = borderPointFn(morphU[i] + orbitOffset);
            morphTx[i] = pt[0];
            morphTy[i] = pt[1];
          }
        }
      }
    }

    // Advance smooth morph state machine:
    // 1 (gather title) -> 2 (morph into card border) -> 3 (reveal real modal inside) -> 4 (live orbiting border)
    // 5 (spiral-ribbon return to space) | 6 (gather onto suggestion card) -> 7 (expand into new Info Board)
    let morphEase = 0;
    if (warpPhase === 1) {
      if (now - warpStart >= warpGatherMs) {
        warpPhase = 2;
        warpStart = now;
        orbitOffset = 0;
        orbitRamp = 0;
      }
    } else if (warpPhase === 2) {
      const p = Math.min(1, (now - warpStart) / 620);
      morphEase = p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2;
      if (p >= 1) {
        warpPhase = 3;
        warpStart = now;
        warpAlphaFade = 1;
        document.body.classList.add("card-border-live");
        if (!warpCallbackFired) {
          warpCallbackFired = true;
          if (warpCallback) {
            const cb = warpCallback;
            warpCallback = null;
            cb();
          }
        }
      }
    } else if (warpPhase === 3) {
      const p = Math.min(1, (now - warpStart) / 360);
      warpAlphaFade = Math.max(0, 1 - p * p * (3 - 2 * p));
      if (p >= 1) {
        warpPhase = 4; // stays alive as living starlight border — orbitOffset starts at 0!
        warpAlphaFade = 0;
      }
    } else if (warpPhase === 4) {
      // Smoothly ramp orbit speed from 0 -> steady so Phase 3 -> Phase 4 is 100% seamless!
      orbitRamp = Math.min(1, orbitRamp + dt * 1.4);
      orbitOffset = (orbitOffset + dt * 0.015 * orbitRamp) % 1;
    } else if (warpPhase === 6) {
      // Gather particles from the outer Info Board straight onto the clicked suggestion card!
      const elapsed = now - warpStart;
      if (!swapInHold) {
        const p = Math.min(1, elapsed / 400);
        const e = 1 - Math.pow(1 - p, 3);
        cardRect.x = swapFromRect.x + (swapMidRect.x - swapFromRect.x) * e;
        cardRect.y = swapFromRect.y + (swapMidRect.y - swapFromRect.y) * e;
        cardRect.w = swapFromRect.w + (swapMidRect.w - swapFromRect.w) * e;
        cardRect.h = swapFromRect.h + (swapMidRect.h - swapFromRect.h) * e;
        cardRect.r = swapFromRect.r + (swapMidRect.r - swapFromRect.r) * e;
        borderPointFn = makeBorderSampler(cardRect);
        if (p >= 1) {
          swapInHold = true;
          warpStart = now;
        }
      } else if (elapsed >= swapHoldMs) {
        // Begin smooth expansion from the suggestion card into the full new Info Board!
        warpPhase = 7;
        warpStart = now;
        swapInHold = false;
      }
    } else if (warpPhase === 7) {
      const p = Math.min(1, (now - warpStart) / 480);
      const e = p < 0.5 ? 4 * p * p * p : 1 - Math.pow(-2 * p + 2, 3) / 2;
      morphEase = e;
      cardRect.x = swapMidRect.x + (swapToRect.x - swapMidRect.x) * e;
      cardRect.y = swapMidRect.y + (swapToRect.y - swapMidRect.y) * e;
      cardRect.w = swapMidRect.w + (swapToRect.w - swapMidRect.w) * e;
      cardRect.h = swapMidRect.h + (swapToRect.h - swapMidRect.h) * e;
      cardRect.r = swapMidRect.r + (swapToRect.r - swapMidRect.r) * e;
      targetRect = { x: swapToRect.x, y: swapToRect.y, w: swapToRect.w, h: swapToRect.h, r: swapToRect.r };
      borderPointFn = makeBorderSampler(cardRect);
      if (p >= 0.72 && !warpCallbackFired) {
        warpCallbackFired = true;
        if (warpCallback) {
          const cb = warpCallback;
          warpCallback = null;
          cb();
        }
      }
      if (p >= 1) {
        warpPhase = 4;
        orbitOffset = 0;
        orbitRamp = 0;
        warpAlphaFade = 0;
      }
    } else if (warpPhase === 5) {
      // Total exit time covers max stagger (340ms) + max Bezier duration (1040ms) -> zero cut-off!
      const p = Math.min(1, (now - warpStart) / 1420);
      if (!warpCallbackFired && p >= 0.04) {
        warpCallbackFired = true;
        if (warpCallback) {
          const cb = warpCallback;
          warpCallback = null;
          cb();
        }
      }
      if (p >= 1) {
        warpPhase = 0;
        warpAlphaFade = 1;
        for (let i = 0; i < COUNT; i++) {
          px[i] = hx[i];
          py[i] = hy[i];
          vx[i] = 0;
          vy[i] = 0;
        }
        document.body.classList.remove("title-forming", "card-warping", "card-border-live");
      }
    }

    drawSpaceBackdrop(dt);

    // Smoothly fade temporary glass wash during Beat 2 / Beat 7 -> vanishes cleanly into real modal!
    const targetWash =
      warpPhase === 2 ? 0.50 * morphEase
      : warpPhase === 3 ? 0.50 * warpAlphaFade
      : warpPhase === 7 ? 0.56 * (1 - Math.max(0, (morphEase - 0.7) / 0.3))
      : 0;
    surfaceWashAlpha += (targetWash - surfaceWashAlpha) * (1 - Math.exp(-10 * dt));
    if (surfaceWashAlpha > 0.012) {
      const { x, y, w, h, r } = cardRect;
      ctx.save();
      traceRoundRect(x, y, w, h, r);
      ctx.fillStyle = `rgba(12, 8, 16, ${surfaceWashAlpha.toFixed(3)})`;
      ctx.fill();
      ctx.restore();
    }

    // Consistent blend mode during any morph/open state avoids single-frame brightness pop!
    ctx.globalCompositeOperation = isLowPower && warpPhase === 0 ? "source-over" : "lighter";

    const kPosMorph = 1 - Math.exp(-(warpPhase === 2 ? 5.5 + morphEase * 6 : 11) * dt);
    const kPosOrbit = 1 - Math.exp(-12 * dt);
    const kPosSwap = 1 - Math.exp(-(warpPhase === 6 ? 15 : 16) * dt);
    const kPosTitle = 1 - Math.exp(-(warpPhase === 1 ? 13 : 9) * dt);
    const kStyle = 1 - Math.exp(-8 * dt);
    const kStyleSlow = 1 - Math.exp(-4.5 * dt);
    const frameScale = dt * 60;

    for (let i = 0; i < COUNT; i++) {
      let targetA = 0.5;
      let targetS = 3.2;

      if (warpPhase === 6 || warpPhase === 7) {
        const role = morphRole[i];
        if (role === 0 && borderPointFn) {
          const pt = borderPointFn(morphU[i]);
          px[i] += (pt[0] - px[i]) * kPosSwap;
          py[i] += (pt[1] - py[i]) * kPosSwap;
          const tw = 0.80 + 0.20 * Math.sin(t * 3.2 + phase[i]);
          targetA = 0.96 * tw;
          targetS = warpPhase === 6 && swapInHold ? 6.2 : 5.6;
        } else if (role === 1) {
          const rx = cardRect.x + cardRect.w * (0.1 + ((i * 37) % 80) / 100);
          const ry = cardRect.y + cardRect.h * (0.1 + ((i * 53) % 80) / 100);
          px[i] += (rx - px[i]) * kPosSwap;
          py[i] += (ry - py[i]) * kPosSwap;
          targetA = warpPhase === 6 ? 0.28 : 0.22 * (1 - morphEase);
          targetS = 3.8;
        } else {
          targetA = 0.14;
          targetS = 2.6;
        }
        curAlpha[i] += (targetA - curAlpha[i]) * kStyle;
        curSize[i] += (targetS - curSize[i]) * kStyle;
        if (curAlpha[i] > 0.01) {
          ctx.globalAlpha = curAlpha[i];
          const s = curSize[i];
          const spr = role === 0 ? (hueType[i] === 1 ? spriteGold : hueType[i] === 2 ? spriteAccent : spriteWhite) : spriteAccent;
          ctx.drawImage(spr, px[i] - s * 0.5, py[i] - s * 0.5, s, s);
        }
        continue;
      }

      if (warpPhase === 2 || warpPhase === 3 || warpPhase === 4) {
        const role = morphRole[i];
        if (role === 0) {
          if (warpPhase === 4 && borderPointFn) {
            const pt = borderPointFn(morphU[i] + orbitOffset);
            const jAmp = orbitRamp;
            const jX = Math.sin(t * 2.1 + phase[i]) * 0.95 * jAmp;
            const jY = Math.cos(t * 1.9 + phase[i]) * 0.95 * jAmp;
            px[i] += (pt[0] + jX - px[i]) * kPosOrbit;
            py[i] += (pt[1] + jY - py[i]) * kPosOrbit;
          } else {
            px[i] += (morphTx[i] - px[i]) * kPosMorph;
            py[i] += (morphTy[i] - py[i]) * kPosMorph;
          }
          const tw = 0.76 + 0.24 * Math.sin(t * 2.6 + phase[i]);
          targetA = 0.92 * tw;
          targetS = 5.4 + (tw - 0.76) * 2.0;
        } else if (role === 1) {
          px[i] += (morphTx[i] - px[i]) * kPosMorph;
          py[i] += (morphTy[i] - py[i]) * kPosMorph;
          targetA = warpPhase === 2 ? 0.34 : warpPhase === 3 ? 0.34 * warpAlphaFade : 0;
          targetS = 4.2;
        } else {
          targetA = warpPhase === 4 ? 0.12 : 0.20;
          targetS = 2.6;
        }

        curAlpha[i] += (targetA - curAlpha[i]) * kStyle;
        curSize[i] += (targetS - curSize[i]) * kStyle;
        if (curAlpha[i] > 0.01) {
          ctx.globalAlpha = curAlpha[i];
          const s = curSize[i];
          const spr =
            role === 0
              ? (hueType[i] === 1 ? spriteGold : hueType[i] === 2 ? spriteAccent : spriteWhite)
              : role === 1
                ? (hueType[i] === 0 ? spriteWhite : spriteAccent)
                : spriteWhite;
          ctx.drawImage(spr, px[i] - s * 0.5, py[i] - s * 0.5, s, s);
        }
        continue;
      }

      if (warpPhase === 5) {
        const role = morphRole[i];
        const ageMs = now - releaseDelay[i];
        if (ageMs < 0) {
          // Hold rock-steady on exact release point until the unzipping wave reaches it!
          px[i] = exitP0x[i];
          py[i] = exitP0y[i];
          const tw = 0.82 + 0.18 * Math.sin(t * 3.0 + phase[i]);
          targetA = role === 0 ? 0.94 * tw : 0.18;
          targetS = role === 0 ? 5.4 : 2.8;
        } else {
          // Exact quadratic Bezier curve: P0 (border) -> P1 (curved clockwise arc) -> P2 (home star)
          const raw = Math.min(1, ageMs / exitDurMs[i]);
          const u = raw < 0.5 ? 2 * raw * raw : 1 - Math.pow(-2 * raw + 2, 2) / 2;
          const inv = 1 - u;
          px[i] = inv * inv * exitP0x[i] + 2 * inv * u * exitP1x[i] + u * u * exitP2x[i];
          py[i] = inv * inv * exitP0y[i] + 2 * inv * u * exitP1y[i] + u * u * exitP2y[i];

          const starA = 0.60 * depth[i] * (0.64 + 0.36 * Math.sin(t * 1.7 + phase[i]));
          const trailA = role === 0 ? 0.94 : 0.24;
          targetA = trailA * (1 - u) + starA * u;
          targetS = (role === 0 ? 5.6 : 3.4) * (1 - u) + (size[i] * 2.25) * u;
        }

        curAlpha[i] += (targetA - curAlpha[i]) * (1 - Math.exp(-12 * dt));
        curSize[i] += (targetS - curSize[i]) * (1 - Math.exp(-12 * dt));
        ctx.globalAlpha = Math.max(0, curAlpha[i]);
        const s = curSize[i];
        const spr = role === 0 ? (hueType[i] === 1 ? spriteGold : hueType[i] === 2 ? spriteAccent : spriteWhite) : spriteWhite;
        ctx.drawImage(spr, px[i] - s * 0.5, py[i] - s * 0.5, s, s);
        continue;
      }

      if (!forming && assigned[i] === 1 && now >= releaseDelay[i]) {
        assigned[i] = 0;
        tx[i] = hx[i];
        ty[i] = hy[i];
      }
      const isFormed = assigned[i] === 1;
      const kBlend = 1 - Math.exp(-(isFormed ? 8 : 2.8) * dt);
      scatterBlend[i] += ((isFormed ? 1 : 0) - scatterBlend[i]) * kBlend;
      const blend = scatterBlend[i];

      if (!isFormed) {
        const d = depth[i];
        hx[i] += (0.11 * d + Math.sin(t * 0.25 + phase[i]) * 0.06) * frameScale;
        hy[i] += (-0.06 * d + Math.cos(t * 0.21 + phase[i]) * 0.05) * frameScale;
        if (hx[i] > W + 12) { hx[i] = -12; px[i] = -12; }
        if (hx[i] < -12) { hx[i] = W + 12; px[i] = W + 12; }
        if (hy[i] > H + 12) { hy[i] = -12; py[i] = -12; }
        if (hy[i] < -12) { hy[i] = H + 12; py[i] = H + 12; }

        const homePull = (blend > 0.08 ? 0.0045 : 0.014) * frameScale;
        vx[i] += (hx[i] - px[i]) * homePull;
        vy[i] += (hy[i] - py[i]) * homePull;

        const dxm = px[i] - mouseX;
        const dym = py[i] - mouseY;
        const d2 = dxm * dxm + dym * dym;
        if (d2 < 16000 && d2 > 4) {
          const dist = Math.sqrt(d2);
          const f = (1.0 - dist / 126) * (hasFinePointer ? 0.45 : 0.65) * frameScale;
          vx[i] += (dxm / dist) * f;
          vy[i] += (dym / dist) * f;
        }
        const damp = Math.pow(blend > 0.08 ? 0.96 : 0.915, frameScale);
        vx[i] *= damp;
        vy[i] *= damp;
        px[i] += vx[i] * frameScale;
        py[i] += vy[i] * frameScale;
      } else {
        const breathX = Math.sin(t * 1.4 + phase[i]) * 0.20;
        const breathY = Math.cos(t * 1.2 + phase[i]) * 0.20;
        px[i] += (tx[i] + breathX - px[i]) * kPosTitle;
        py[i] += (ty[i] + breathY - py[i]) * kPosTitle;
        vx[i] = 0;
        vy[i] = 0;
      }

      const twinkleSpace = 0.64 + 0.36 * Math.sin(t * 1.7 + phase[i]);
      const twinkleTitle = 0.88 + 0.12 * Math.sin(t * 2.1 + phase[i]);
      const alphaSpace = (forming ? 0.22 : 0.62) * twinkleSpace * depth[i];
      const alphaTitle = 0.95 * twinkleTitle;
      targetA = alphaSpace * (1 - blend) + alphaTitle * blend;
      targetS = (size[i] * (1 - blend) + 2.35 * blend) * 2.25;

      const sk = warpPhase === 5 ? kStyleSlow : kStyle;
      curAlpha[i] += (targetA - curAlpha[i]) * sk;
      curSize[i] += (targetS - curSize[i]) * sk;
      ctx.globalAlpha = curAlpha[i];

      const s = curSize[i];
      const half = s * 0.5;
      const spr = hueType[i] === 0 ? spriteWhite : hueType[i] === 1 ? spriteGold : spriteAccent;
      ctx.drawImage(spr, px[i] - half, py[i] - half, s, s);
    }

    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = "source-over";

    // Draw signature diagonal comet-wave sweep across the Hero sky when switching Next Pick!
    if (sweepActive) {
      const sp = Math.min(1, (now - sweepStart) / sweepDur);
      if (sp >= 1) {
        sweepActive = false;
      } else {
        const ease = sp < 0.5 ? 2 * sp * sp : 1 - Math.pow(-2 * sp + 2, 2) / 2;
        const headX = sweepDir > 0 ? -W * 0.25 + ease * W * 1.50 : W * 1.25 - ease * W * 1.50;
        const env = Math.sin(sp * Math.PI);
        const [sr, sg, sb] = sweepAccent;

        // Luminous diagonal light ribbon
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        const grad = ctx.createLinearGradient(headX - 180 * sweepDir, 0, headX + 90 * sweepDir, 0);
        grad.addColorStop(0, "rgba(0,0,0,0)");
        grad.addColorStop(0.55, `rgba(${Math.min(255, sr + 55)}, ${Math.min(255, sg + 55)}, ${Math.min(255, sb + 55)}, ${(0.20 * env).toFixed(3)})`);
        grad.addColorStop(0.85, `rgba(255, 240, 210, ${(0.26 * env).toFixed(3)})`);
        grad.addColorStop(1, "rgba(0,0,0,0)");
        ctx.fillStyle = grad;
        ctx.transform(1, 0, -0.22 * sweepDir, 1, 0, 0);
        ctx.fillRect(headX - 240, 0, 480, Math.min(H * 0.78, 720));
        ctx.restore();

        // Sparking starlight trail riding the wave crest
        ctx.save();
        ctx.globalCompositeOperation = "lighter";
        const sparkCount = isLowPower ? 36 : 72;
        for (let k = 0; k < sparkCount; k++) {
          const seed = (k * 97 + 13) % 100 / 100;
          const sy = seed * Math.min(H * 0.68, 620);
          const lag = ((k * 43) % 100) / 100 * 170;
          const slant = (sy / H) * 140 * sweepDir;
          const sx = headX - lag * sweepDir - slant;
          const sa = env * (0.45 + 0.55 * (1 - lag / 170));
          const sz = 6 + (1 - lag / 170) * 10;
          ctx.globalAlpha = sa;
          ctx.drawImage(k % 3 === 0 ? spriteGold : k % 3 === 1 ? spriteAccent : spriteWhite, sx - sz * 0.5, sy - sz * 0.5, sz, sz);
        }
        ctx.restore();
      }
    }

    if (!prefersReduced) {
      rafId = requestAnimationFrame(frame);
    }
  }

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !rafId && !prefersReduced) {
      lastNow = performance.now();
      rafId = requestAnimationFrame(frame);
    }
  });

  rafId = requestAnimationFrame(frame);
})();
