/* FlixMatch — Netflix-Style Cinematic Frontend with Lazy Real Poster Loading */

const state = {
  meta: null,
  profile: null,
  tmdbStatus: null,
  omdbStatus: null,
  activeTab: "for-you",
  recMode: "hybrid",
  vibeQuery: "",
  featured: [],
  featuredIdx: 0,
  lastRecMap: new Map(),
  discoverTimer: null,
  discoverOffset: 0,
  discoverLimit: 48,
  discoverPage: 1,
  imdbPollTimer: null,
  posterRequested: new Set(),
  posterQueue: new Set(),
  posterTimer: null,
  posterFlushing: false,
  posterQuotaWarned: false,
  evalReport: null,
  evalK: 10,
  obPrevIds: [],
};

// ------------------------------------------------------------------
// Utilities
// ------------------------------------------------------------------
function esc(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function hashId(str) {
  let h = 0;
  for (let i = 0; i < str.length; i++) {
    h = (h * 31 + str.charCodeAt(i)) >>> 0;
  }
  return h;
}

function posterMotifSVG(movie) {
  const h = hashId(movie.id);
  const accent = (movie.palette && movie.palette[2]) || "#e50914";
  const variant = h % 4;
  if (variant === 0) {
    return `<svg class="poster-motif" viewBox="0 0 200 300" preserveAspectRatio="xMidYMid slice">
      <circle cx="${115 + (h % 45)}" cy="${80 + (h % 55)}" r="105" fill="none" stroke="${accent}" stroke-width="1.5"/>
      <circle cx="${115 + (h % 45)}" cy="${80 + (h % 55)}" r="66" fill="none" stroke="${accent}" stroke-width="1"/>
      <circle cx="${115 + (h % 45)}" cy="${80 + (h % 55)}" r="30" fill="${accent}" opacity="0.28"/>
    </svg>`;
  }
  if (variant === 1) {
    return `<svg class="poster-motif" viewBox="0 0 200 300" preserveAspectRatio="xMidYMid slice">
      <polygon points="0,0 135,0 200,300 55,300" fill="${accent}" opacity="0.22"/>
      <line x1="25" y1="0" x2="180" y2="300" stroke="${accent}" stroke-width="1.3"/>
    </svg>`;
  }
  if (variant === 2) {
    return `<svg class="poster-motif" viewBox="0 0 200 300" preserveAspectRatio="xMidYMid slice">
      <ellipse cx="100" cy="240" rx="140" ry="80" fill="none" stroke="${accent}" stroke-width="1.5"/>
      <circle cx="100" cy="86" r="30" fill="${accent}" opacity="0.28"/>
    </svg>`;
  }
  return `<svg class="poster-motif" viewBox="0 0 200 300" preserveAspectRatio="xMidYMid slice">
    <rect x="24" y="34" width="152" height="232" fill="none" stroke="${accent}" stroke-width="1.2"/>
    <circle cx="100" cy="150" r="44" fill="none" stroke="${accent}" stroke-width="1.2"/>
  </svg>`;
}

function buildPosterHTML(movie, { showMatch = false, compact = false } = {}) {
  const [c1, c2, accent] = movie.palette || ["#262634", "#0e0e14", "#e50914"];
  const bg = `radial-gradient(circle at 75% 18%, ${accent}42 0%, transparent 48%), linear-gradient(155deg, ${c1} 0%, ${c2} 100%)`;
  const hasReal = Boolean(movie.poster_url);
  const imgTag = hasReal
    ? `<img class="poster-img" src="${esc(movie.poster_url)}" alt="${esc(movie.title)} poster" loading="lazy" decoding="async" onerror="this.parentElement.classList.remove('has-real-img');this.remove();" />`
    : "";
  const matchPill =
    showMatch && movie.match_percent
      ? `<span class="match-pill">${movie.match_percent}%</span>`
      : "";
  const liveBadge =
    movie.media_type === "series"
      ? `<span class="match-pill" style="border-color:rgba(94,168,232,0.7);color:#bae6fd;">SERIES</span>`
      : movie.source === "tmdb_live" || movie.source === "omdb_live"
        ? `<span class="match-pill live">LIVE</span>`
        : "";
  const ratingPill = !compact
    ? `<span class="score-pill">★ ${Number(movie.rating || 0).toFixed(1)}</span>`
    : "";
  const yearLabel = movie.year_display || movie.year || "—";
  const metaLine = movie.runtime
    ? `${yearLabel} · ${movie.runtime}m${movie.media_type === "series" ? "/ep" : ""}`
    : `${yearLabel} · ${esc(movie.language || "")}`;

  return `
    <div class="poster ${hasReal ? "has-real-img" : ""}" data-poster-id="${esc(movie.id)}" style="background: ${bg};">
      ${imgTag}
      ${posterMotifSVG(movie)}
      <div class="poster-top">
        ${matchPill || liveBadge}
        ${ratingPill}
      </div>
      <div class="poster-bottom">
        <div class="poster-title">${esc(movie.title)}</div>
        <div class="poster-meta">${metaLine}</div>
      </div>
    </div>
  `;
}

function toast(msg) {
  const container = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  container.appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    el.style.transition = "opacity 0.25s";
    setTimeout(() => el.remove(), 260);
  }, 2600);
}

async function api(url, options = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({ detail: res.statusText }));
    throw new Error(err.detail || "Request failed");
  }
  return res.json();
}

// ------------------------------------------------------------------
// Automatic Lazy Real Poster Loader (OMDb / TMDB, Permanently Cached!)
// ------------------------------------------------------------------
function queuePostersForMovies(movies) {
  if (!state.omdbStatus?.configured && !state.tmdbStatus?.configured) return;
  let added = false;
  for (const m of movies) {
    if (!m || !m.id || m.poster_url) continue;
    if (m.source === "tmdb_live") continue;
    if (state.posterRequested.has(m.id)) continue;
    state.posterQueue.add(m.id);
    state.posterRequested.add(m.id);
    added = true;
  }
  if (added) {
    clearTimeout(state.posterTimer);
    state.posterTimer = setTimeout(flushPosterQueue, 120);
  }
}

async function flushPosterQueue() {
  if (state.posterFlushing || !state.posterQueue.size) return;
  state.posterFlushing = true;
  try {
    while (state.posterQueue.size) {
      const batch = [...state.posterQueue].slice(0, 12);
      batch.forEach((id) => state.posterQueue.delete(id));
      try {
        const res = await api("/api/posters/batch", {
          method: "POST",
          body: JSON.stringify({ movie_ids: batch }),
        });
        const posters = res.posters || {};
        Object.entries(posters).forEach(([mid, url]) => {
          if (!url) return;
          document.querySelectorAll(`[data-poster-id="${CSS.escape(mid)}"]`).forEach((el) => {
            if (el.querySelector(".poster-img")) return;
            el.classList.add("has-real-img");
            const img = document.createElement("img");
            img.className = "poster-img";
            img.src = url;
            img.loading = "lazy";
            img.alt = "Movie poster";
            img.onerror = () => {
              el.classList.remove("has-real-img");
              img.remove();
            };
            el.prepend(img);
          });
          // Update ALL matching entries in state.featured (not just the currently visible index!)
          state.featured.forEach((f, idx) => {
            if (f && f.id === mid) {
              f.poster_url = url;
              if (idx === state.featuredIdx) {
                renderHeroPoster(f);
              }
            }
          });
        });
        if (res.quota_exceeded && !state.posterQuotaWarned) {
          state.posterQuotaWarned = true;
          toast("OMDb daily free limit (1,000/day) reached — remaining posters will auto-load tomorrow.");
          break;
        }
      } catch {
        // Release failed IDs so scrolling past them again can retry instead of staying blank forever
        batch.forEach((id) => state.posterRequested.delete(id));
      }
    }
  } finally {
    state.posterFlushing = false;
  }
}

let posterObserver = null;
function observeMissingPosters(container) {
  if (!state.omdbStatus?.configured && !state.tmdbStatus?.configured) return;
  if (!posterObserver && "IntersectionObserver" in window) {
    posterObserver = new IntersectionObserver(
      (entries) => {
        const visible = [];
        for (const entry of entries) {
          if (!entry.isIntersecting) continue;
          const el = entry.target;
          posterObserver.unobserve(el);
          const mid = el.dataset.posterId;
          if (!mid || el.querySelector(".poster-img")) continue;
          if (mid.startsWith("tmdb-live-") || mid.startsWith("tmdb-tv-live-")) continue;
          if (state.posterRequested.has(mid)) continue;
          visible.push({ id: mid });
        }
        if (visible.length) queuePostersForMovies(visible);
      },
      { rootMargin: "320px 420px" }
    );
  }
  if (!posterObserver) return;
  container.querySelectorAll(".poster[data-poster-id]:not(.has-real-img)").forEach((el) => {
    const mid = el.dataset.posterId;
    if (mid && !state.posterRequested.has(mid)) {
      posterObserver.observe(el);
    }
  });
}

let touchTitleTimer = null;
function pulseParticleTitle(title, accent, holdMs = 3200) {
  if (!window.FlixParticles || !title) return;
  clearTimeout(touchTitleTimer);
  window.FlixParticles.formTitle(title, accent);
  document.body.classList.add("title-forming");
  touchTitleTimer = setTimeout(() => {
    document.body.classList.remove("title-forming");
    window.FlixParticles.release(100);
  }, holdMs);
}

function upgradePosterHD(url) {
  if (!url) return "";
  // Upgrade IMDb/Amazon 300px poster thumbnails (SX300) to crisp HD (SX900) with zero extra API calls!
  return url.replace(/\._V1_SX\d+\./i, "._V1_SX900.").replace(/\._V1_UX\d+\./i, "._V1_UX900.");
}

function renderHeroPoster(movie) {
  const billboard = document.getElementById("hero-billboard");
  const bg = document.getElementById("hero-bg");
  const wrap = document.getElementById("hero-poster-wrap");
  const img = document.getElementById("hero-poster-img");
  const nextImg = document.getElementById("hero-poster-next-img");
  const wash = document.getElementById("hero-poster-repaint");
  const [c1, c2, accent] = movie.palette || ["#262634", "#08080b", "#e50914"];

  const hasLandscape = Boolean(movie.backdrop_url);
  const rawPoster = movie.poster_url || "";
  const hdPoster = upgradePosterHD(rawPoster);

  // Reset inline transition styles cleanly so a hidden/faded image can never get stuck invisible
  if (img) {
    img.style.opacity = "1";
    img.style.filter = "";
  }
  if (nextImg) {
    nextImg.style.opacity = "0";
    nextImg.style.filter = "";
  }
  if (wash) {
    wash.style.opacity = "0";
  }

  if (hasLandscape) {
    billboard.classList.remove("has-portrait");
    bg.style.backgroundImage = `url('${movie.backdrop_url}')`;
    wrap.classList.add("hidden");
  } else if (rawPoster) {
    // Portrait poster: soft ambient blurred glow behind + razor-sharp uncropped poster on the right!
    billboard.classList.add("has-portrait");
    bg.style.backgroundImage = `url('${rawPoster}')`;
    img.onerror = () => {
      if (img.src !== rawPoster) {
        img.src = rawPoster;
      } else {
        // Fallback to ambient glow if image host fails
        wrap.classList.add("hidden");
      }
    };
    img.src = hdPoster || rawPoster;
    img.alt = `${movie.title} poster`;
    wrap.classList.remove("hidden");
    wrap.onclick = () => {
      if (window.FlixParticles?.playCardMorph) {
        clearTimeout(touchTitleTimer);
        const detailPromise = api(`/api/movies/${encodeURIComponent(movie.id)}`).catch((err) => ({ __err: err }));
        window.FlixParticles.playCardMorph(movie.title, accent, {
          fastGather: _hasFinePointer,
          onReveal: () => openMovieModal(movie.id, { detailPromise, warpReveal: true }),
        });
      } else {
        openMovieModal(movie.id);
      }
    };
  } else {
    billboard.classList.remove("has-portrait");
    bg.style.backgroundImage = `radial-gradient(circle at 72% 30%, ${accent}55 0%, transparent 52%), linear-gradient(125deg, ${c1} 0%, ${c2} 100%)`;
    wrap.classList.add("hidden");
    // Ensure a missing featured poster gets requested immediately
    if (movie.id) queuePostersForMovies([movie]);
  }
}

function splitHeroTitleChars(titleEl, text) {
  const clean = String(text || "");
  titleEl.innerHTML = "";
  const words = clean.split(/(\s+)/);
  for (const part of words) {
    if (!part) continue;
    if (/^\s+$/.test(part)) {
      const sp = document.createElement("span");
      sp.className = "hero-char-space";
      sp.textContent = " ";
      titleEl.appendChild(sp);
    } else {
      const wordWrap = document.createElement("span");
      wordWrap.style.display = "inline-block";
      wordWrap.style.whiteSpace = "nowrap";
      for (const ch of part) {
        const s = document.createElement("span");
        s.className = "hero-char";
        s.textContent = ch;
        s.dataset.char = ch.toUpperCase();
        wordWrap.appendChild(s);
      }
      titleEl.appendChild(wordWrap);
    }
  }
}

function animateHeroTitleShuffle(oldTitle, newTitle, accent) {
  const titleEl = document.getElementById("hero-title");
  if (!titleEl) return;
  const oldChars = [...titleEl.querySelectorAll(".hero-char")];
  // If not yet split into spans, measure cleanly after splitting old title
  if (!oldChars.length && oldTitle) {
    splitHeroTitleChars(titleEl, oldTitle);
  }
  const sourceNodes = [...titleEl.querySelectorAll(".hero-char")].map((el) => ({
    char: (el.dataset.char || el.textContent || "").toUpperCase(),
    rect: el.getBoundingClientRect(),
  }));

  const cs = window.getComputedStyle(titleEl);
  const fontSize = cs.fontSize;
  const letterSpacing = cs.letterSpacing;

  // Build new title spans invisibly so we can measure exact destination coords!
  splitHeroTitleChars(titleEl, newTitle);
  const targetNodes = [...titleEl.querySelectorAll(".hero-char")];
  const destRects = targetNodes.map((el) => el.getBoundingClientRect());
  targetNodes.forEach((el) => (el.style.opacity = "0"));

  const ghostLayer = document.createElement("div");
  ghostLayer.className = "hero-ghost-layer";
  document.body.appendChild(ghostLayer);

  // Match shared letters first so identical letters physically fly across into their new spot!
  const usedOld = new Set();
  const matchedOldForTarget = new Map();
  targetNodes.forEach((el, tIdx) => {
    const ch = (el.dataset.char || el.textContent || "").toUpperCase();
    const matchIdx = sourceNodes.findIndex((s, sIdx) => !usedOld.has(sIdx) && s.char === ch);
    if (matchIdx !== -1) {
      usedOld.add(matchIdx);
      matchedOldForTarget.set(tIdx, matchIdx);
    }
  });

  // Unmatched old letters drift/shuffle away gracefully
  sourceNodes.forEach((src, sIdx) => {
    if (usedOld.has(sIdx)) return;
    const g = document.createElement("span");
    g.className = "hero-ghost-char";
    g.textContent = src.char;
    g.style.left = `${src.rect.left}px`;
    g.style.top = `${src.rect.top}px`;
    g.style.fontSize = fontSize;
    g.style.letterSpacing = letterSpacing;
    g.style.transition = `transform 460ms cubic-bezier(0.4, 0, 0.2, 1) ${(sIdx % 6) * 20}ms, opacity 420ms ease ${(sIdx % 6) * 20}ms`;
    ghostLayer.appendChild(g);
    const driftX = (Math.random() - 0.5) * 90;
    const driftY = -28 - Math.random() * 52;
    const rot = (Math.random() - 0.5) * 34;
    requestAnimationFrame(() => {
      g.style.transform = `translate(${driftX.toFixed(1)}px, ${driftY.toFixed(1)}px) rotate(${rot.toFixed(1)}deg) scale(0.75)`;
      g.style.opacity = "0";
    });
  });

  const REEL_GLYPHS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789";

  // Target letters fly smoothly from matched old spot (or swoop in & briefly reel-shuffle!)
  targetNodes.forEach((el, tIdx) => {
    const dest = destRects[tIdx];
    const finalChar = el.textContent;
    const matchIdx = matchedOldForTarget.get(tIdx);
    const delay = Math.min(260, tIdx * 24);

    if (matchIdx !== undefined) {
      const src = sourceNodes[matchIdx].rect;
      const g = document.createElement("span");
      g.className = "hero-ghost-char";
      g.textContent = finalChar;
      g.style.left = `${src.left}px`;
      g.style.top = `${src.top}px`;
      g.style.fontSize = fontSize;
      g.style.letterSpacing = letterSpacing;
      g.style.color = "#fff";
      g.style.textShadow = `0 0 18px ${accent}88, 0 6px 24px rgba(0,0,0,0.8)`;
      const dx = dest.left - src.left;
      const dy = dest.top - src.top;
      const spin = dx > 0 ? 10 : -10;
      g.style.transform = `translate(0px, 0px) rotate(0deg)`;
      g.style.transition = `transform 580ms cubic-bezier(0.22, 1, 0.36, 1) ${delay}ms, color 480ms ease ${delay}ms`;
      ghostLayer.appendChild(g);
      requestAnimationFrame(() => {
        g.style.transform = `translate(${dx.toFixed(1)}px, ${dy.toFixed(1)}px) rotate(${spin}deg)`;
        setTimeout(() => {
          g.style.transform = `translate(${dx.toFixed(1)}px, ${dy.toFixed(1)}px) rotate(0deg)`;
        }, delay + 260);
      });
      setTimeout(() => {
        el.style.opacity = "1";
        g.remove();
      }, delay + 590);
    } else {
      // Brand new letter swoops into place while briefly shuffling through film-reel characters!
      const g = document.createElement("span");
      g.className = "hero-ghost-char";
      g.textContent = REEL_GLYPHS[(tIdx * 7) % REEL_GLYPHS.length];
      g.style.left = `${dest.left}px`;
      g.style.top = `${dest.top}px`;
      g.style.fontSize = fontSize;
      g.style.letterSpacing = letterSpacing;
      g.style.color = accent || "#f5c518";
      g.style.opacity = "0";
      const startX = (Math.random() - 0.5) * 60;
      const startY = 34 + Math.random() * 28;
      g.style.transform = `translate(${startX.toFixed(1)}px, ${startY.toFixed(1)}px) scale(0.72)`;
      g.style.transition = `transform 500ms cubic-bezier(0.16, 1, 0.3, 1) ${delay}ms, opacity 260ms ease ${delay}ms, color 460ms ease ${delay + 120}ms`;
      ghostLayer.appendChild(g);

      let ticks = 0;
      const shuffleTimer = setInterval(() => {
        ticks += 1;
        if (ticks >= 4) {
          clearInterval(shuffleTimer);
          g.textContent = finalChar;
          g.style.color = "#fff";
        } else {
          g.textContent = REEL_GLYPHS[(Math.random() * REEL_GLYPHS.length) | 0];
        }
      }, 65);

      requestAnimationFrame(() => {
        g.style.opacity = "1";
        g.style.transform = "translate(0px, 0px) scale(1)";
      });
      setTimeout(() => {
        clearInterval(shuffleTimer);
        el.style.opacity = "1";
        g.remove();
      }, delay + 520);
    }
  });

  setTimeout(() => {
    targetNodes.forEach((el) => (el.style.opacity = "1"));
    ghostLayer.remove();
  }, Math.min(1150, targetNodes.length * 24 + 660));
}

function repaintHeroPoster(newMovie, onDone) {
  const wrap = document.getElementById("hero-poster-wrap");
  const img = document.getElementById("hero-poster-img");
  const nextImg = document.getElementById("hero-poster-next-img");
  const wash = document.getElementById("hero-poster-repaint");
  const turb = document.getElementById("poster-morph-turb");
  const disp = document.getElementById("poster-morph-disp");
  const [c1, c2, accent] = newMovie.palette || ["#262634", "#08080b", "#e50914"];
  const rawPoster = newMovie.poster_url || "";
  const hdPoster = upgradePosterHD(rawPoster);

  if (!rawPoster || newMovie.backdrop_url || !nextImg || !disp || wrap.classList.contains("hidden")) {
    renderHeroPoster(newMovie);
    if (onDone) onDone();
    return;
  }

  const useUrl = hdPoster || rawPoster;
  const runMorph = (finalUrl) => {
    // Keep the poster locked right where it is — morph its own colors, forms & shapes in place!
    nextImg.src = finalUrl;
    nextImg.style.opacity = "0";
    img.style.opacity = "1";
    // Paint organic color pigment wash from the new film's 3-color palette
    wash.style.background = `
      radial-gradient(circle at 28% 30%, ${accent}cc 0%, transparent 56%),
      radial-gradient(circle at 76% 68%, ${c1}dd 0%, transparent 58%),
      radial-gradient(circle at 52% 48%, ${c2}99 0%, transparent 72%)
    `;
    if (turb) {
      turb.setAttribute("seed", String(1 + ((Math.random() * 90) | 0)));
    }
    wrap.classList.add("is-morphing");

    const dur = 860;
    const t0 = performance.now();

    function step(now) {
      const p = Math.min(1, (now - t0) / dur);
      // Smooth bell curve for liquid shape/form distortion (0 -> peak 58px -> 0)
      const bell = Math.sin(p * Math.PI);
      const melt = Math.pow(bell, 1.35);
      disp.setAttribute("scale", (melt * 36).toFixed(1));
      if (turb) {
        const fx = (0.014 + melt * 0.022).toFixed(4);
        const fy = (0.020 + melt * 0.030).toFixed(4);
        turb.setAttribute("baseFrequency", `${fx} ${fy}`);
      }

      // Cross-morph old poster forms smoothly into new poster right at peak distortion!
      const cross = Math.max(0, Math.min(1, (p - 0.24) / 0.50));
      const smoothCross = cross * cross * (3 - 2 * cross);
      img.style.opacity = String(1 - smoothCross);
      nextImg.style.opacity = String(smoothCross);

      // Rich pigment wash swells as colors transform, then clears to crisp HD
      wash.style.opacity = String(bell * 0.62);

      // Animate subtle color/saturation shift on the morphing frame
      const sat = (1 + melt * 0.95).toFixed(2);
      const con = (1 + melt * 0.22).toFixed(2);
      const hue = Math.round(melt * 26 * (Math.sin(p * Math.PI * 2) > 0 ? 1 : -1));
      const filt = `url(#poster-morph-filter) saturate(${sat}) contrast(${con}) hue-rotate(${hue}deg)`;
      img.style.filter = filt;
      nextImg.style.filter = filt;

      if (p < 1) {
        requestAnimationFrame(step);
      } else {
        // Lock the new razor-sharp HD poster in place with zero shift!
        disp.setAttribute("scale", "0");
        img.src = finalUrl;
        img.style.opacity = "1";
        img.style.filter = "";
        nextImg.style.opacity = "0";
        nextImg.style.filter = "";
        wash.style.opacity = "0";
        wrap.classList.remove("is-morphing");
        renderHeroPoster(newMovie);
        finishOnce();
      }
    }

    requestAnimationFrame(step);
  };

  // Safety fallback: if image preloading takes too long, never leave heroTransitioning stuck
  let finished = false;
  const finishOnce = () => {
    if (finished) return;
    finished = true;
    if (onDone) onDone();
  };
  const loaderTimeout = setTimeout(() => {
    renderHeroPoster(newMovie);
    finishOnce();
  }, 1800);

  const loader = new Image();
  loader.onload = () => {
    clearTimeout(loaderTimeout);
    if (!finished) runMorph(useUrl);
  };
  loader.onerror = () => {
    if (useUrl !== rawPoster) {
      const fb = new Image();
      fb.onload = () => {
        clearTimeout(loaderTimeout);
        if (!finished) runMorph(rawPoster);
      };
      fb.onerror = () => {
        clearTimeout(loaderTimeout);
        renderHeroPoster(newMovie);
        finishOnce();
      };
      fb.src = rawPoster;
    } else {
      clearTimeout(loaderTimeout);
      renderHeroPoster(newMovie);
      finishOnce();
    }
  };
  loader.src = useUrl;
}

let heroTransitioning = false;
function transitionHeroBillboard(targetIdx) {
  if (!state.featured.length || heroTransitioning) return;
  const nextIdx = (targetIdx + state.featured.length) % state.featured.length;
  if (nextIdx === state.featuredIdx) return;

  const content = document.getElementById("hero-content");
  const prevMovie = state.featured[state.featuredIdx];
  const nextMovie = state.featured[nextIdx];
  const [, , nextAccent] = nextMovie.palette || ["#262634", "#08080b", "#e50914"];
  const dir = nextIdx > state.featuredIdx || (state.featuredIdx === state.featured.length - 1 && nextIdx === 0) ? 1 : -1;

  if (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    renderHeroBillboard(nextIdx);
    return;
  }

  heroTransitioning = true;
  state.featuredIdx = nextIdx;

  // 1) Diagonal comet particle sweep in next movie's accent color
  if (window.FlixParticles?.playHeroSweep) {
    window.FlixParticles.playHeroSweep(nextAccent, dir);
  }

  // 2) Kinetic letter shuffle morph (old title letters fly/reshuffle directly into the new title!)
  animateHeroTitleShuffle(prevMovie?.title || "", nextMovie.title, nextAccent);

  // 3) Smooth staggered swap of meta / overview / actions / ambient background glow
  content.classList.remove("meta-entering");
  content.classList.add("meta-swapping");
  document.getElementById("hero-bg").style.backgroundImage = nextMovie.backdrop_url || nextMovie.poster_url
    ? `url('${nextMovie.backdrop_url || nextMovie.poster_url}')`
    : document.getElementById("hero-bg").style.backgroundImage;

  setTimeout(() => {
    document.getElementById("hero-meta").innerHTML = `
      ${nextMovie.match_percent ? `<span class="bb-match">${nextMovie.match_percent}% Match</span>` : ""}
      <span>${nextMovie.year}</span>
      <span>${nextMovie.runtime} min</span>
      <span class="bb-rating">★ ${Number(nextMovie.rating).toFixed(1)}</span>
      ${(nextMovie.genres || []).slice(0, 3).map((g) => `<span class="bb-chip">${esc(g)}</span>`).join("")}
    `;
    document.getElementById("hero-overview").textContent = nextMovie.overview || nextMovie.tagline || "";
    const actions = document.getElementById("hero-actions");
    actions.innerHTML = `
      <button type="button" class="btn-hero-play" id="hero-play-btn">▶ Details &amp; Trailer</button>
      <button type="button" class="btn-hero-list ${nextMovie.in_watchlist ? "active" : ""}" id="hero-wl-btn">
        ${nextMovie.in_watchlist ? "✓ In My List" : "+ My List"}
      </button>
      ${state.featured.length > 1 ? `<button type="button" class="btn-hero-next" id="hero-next-btn">Next Pick ›</button>` : ""}
    `;
    bindHeroActions(nextMovie, nextAccent);
    const dots = document.getElementById("hero-dots");
    dots.innerHTML = state.featured
      .map((_, i) => `<button type="button" class="bb-dot ${i === state.featuredIdx ? "active" : ""}" data-hero-dot="${i}" aria-label="Featured pick ${i + 1}"></button>`)
      .join("");
    dots.querySelectorAll("[data-hero-dot]").forEach((b) => {
      b.addEventListener("click", () => transitionHeroBillboard(Number(b.dataset.heroDot)));
    });
    content.classList.remove("meta-swapping");
    void content.offsetWidth;
    content.classList.add("meta-entering");
  }, 190);

  // 4) Paint the new HD poster slice-by-slice across the old poster!
  repaintHeroPoster(nextMovie, () => {
    heroTransitioning = false;
    content.classList.remove("meta-entering");
  });

  if (!_hasFinePointer && state.activeTab === "for-you") {
    pulseParticleTitle(nextMovie.title, nextAccent, 3000);
  }
}

function bindHeroActions(m, accent) {
  document.getElementById("hero-play-btn").addEventListener("click", () => {
    if (window.FlixParticles?.playCardMorph) {
      clearTimeout(touchTitleTimer);
      const detailPromise = api(`/api/movies/${encodeURIComponent(m.id)}`).catch((err) => ({ __err: err }));
      window.FlixParticles.playCardMorph(m.title, accent, {
        fastGather: _hasFinePointer,
        onReveal: () => openMovieModal(m.id, { detailPromise, warpReveal: true }),
      });
      return;
    }
    openMovieModal(m.id);
  });
  document.getElementById("hero-wl-btn").addEventListener("click", async () => {
    const profile = await api(`/api/watchlist/${encodeURIComponent(m.id)}`, {
      method: m.in_watchlist ? "DELETE" : "POST",
    });
    m.in_watchlist = !m.in_watchlist;
    updateProfileUI(profile);
    toast(m.in_watchlist ? "Added to My List" : "Removed from My List");
    renderHeroBillboard(state.featuredIdx);
  });
  const nextBtn = document.getElementById("hero-next-btn");
  if (nextBtn) nextBtn.addEventListener("click", () => transitionHeroBillboard(state.featuredIdx + 1));
}

// ------------------------------------------------------------------
// Featured Hero Billboard
// ------------------------------------------------------------------
function renderHeroBillboard(idx = 0) {
  if (!state.featured.length) return;
  state.featuredIdx = (idx + state.featured.length) % state.featured.length;
  const m = state.featured[state.featuredIdx];
  const [, , accent] = m.palette || ["#262634", "#08080b", "#e50914"];

  renderHeroPoster(m);
  splitHeroTitleChars(document.getElementById("hero-title"), m.title);
  document.getElementById("hero-meta").innerHTML = `
    ${m.match_percent ? `<span class="bb-match">${m.match_percent}% Match</span>` : ""}
    <span>${m.year}</span>
    <span>${m.runtime} min</span>
    <span class="bb-rating">★ ${Number(m.rating).toFixed(1)}</span>
    ${(m.genres || []).slice(0, 3).map((g) => `<span class="bb-chip">${esc(g)}</span>`).join("")}
  `;
  document.getElementById("hero-overview").textContent = m.overview || m.tagline || "";

  const actions = document.getElementById("hero-actions");
  actions.innerHTML = `
    <button type="button" class="btn-hero-play" id="hero-play-btn">▶ Details &amp; Trailer</button>
    <button type="button" class="btn-hero-list ${m.in_watchlist ? "active" : ""}" id="hero-wl-btn">
      ${m.in_watchlist ? "✓ In My List" : "+ My List"}
    </button>
    ${state.featured.length > 1 ? `<button type="button" class="btn-hero-next" id="hero-next-btn">Next Pick ›</button>` : ""}
  `;
  bindHeroActions(m, accent);

  const dots = document.getElementById("hero-dots");
  dots.innerHTML = state.featured
    .map((_, i) => `<button type="button" class="bb-dot ${i === state.featuredIdx ? "active" : ""}" data-hero-dot="${i}" aria-label="Featured pick ${i + 1}"></button>`)
    .join("");
  dots.querySelectorAll("[data-hero-dot]").forEach((b) => {
    b.addEventListener("click", () => transitionHeroBillboard(Number(b.dataset.heroDot)));
  });

  // On phones/tablets (no hover), showcase the particle title animation on the featured pick!
  if (!_hasFinePointer && state.activeTab === "for-you") {
    pulseParticleTitle(m.title, accent, 3000);
  }
}

// ------------------------------------------------------------------
// Card & Carousel Rendering
// ------------------------------------------------------------------
function renderStarButtons(movieId, currentRating) {
  let html = `<div class="mini-stars" data-movie-id="${esc(movieId)}">`;
  for (let s = 1; s <= 5; s++) {
    const filled = currentRating && s <= currentRating ? "filled" : "";
    html += `<button type="button" class="star-btn ${filled}" data-rate="${s}" title="Rate ${s}/5" aria-label="Rate ${s} stars">★</button>`;
  }
  return html + `</div>`;
}

function renderMovieCard(movie, { showMatch = false, showDismiss = false } = {}) {
  const tags = [...(movie.genres || []).slice(0, 2)]
    .map((t) => `<span class="tag">${esc(t)}</span>`)
    .join("");

  // Show structured explanation chips (shared genre / theme / anchor / sample profile CF) when available
  const exp = movie.explanation;
  let explainBlock = "";
  if (exp && exp.chips && exp.chips.length) {
    const chipsHTML = exp.chips
      .slice(0, 2)
      .map((c) => {
        const cls = c.startsWith("Theme:") || c.startsWith("Mood:")
          ? "theme"
          : c.startsWith("Like ")
            ? "anchor"
            : c.includes("sample")
              ? "cf"
              : "";
        return `<span class="exp-chip ${cls}">${esc(c)}</span>`;
      })
      .join("");
    explainBlock = `<div class="explain-chips">${chipsHTML}</div>`;
  } else {
    const reason =
      movie.reasons && movie.reasons.length
        ? movie.reasons[0]
        : movie.director || "";
    explainBlock = `<p class="card-reason">${esc(reason)}</p>`;
  }

  const savedCls = movie.in_watchlist ? "active" : "";
  const ratingLabel = movie.user_rating ? `${movie.user_rating}/5` : "Rate";

  const accent = (movie.palette && movie.palette[2]) || "#e50914";
  return `
    <article class="movie-card ${movie.in_watchlist ? "saved" : ""}" tabindex="0" role="button" aria-label="${esc(movie.title)}" data-open="${esc(movie.id)}" data-title="${esc(movie.title)}" data-accent="${esc(accent)}">
      ${buildPosterHTML(movie, { showMatch })}
      <div class="poster-actions">
        <button type="button" class="icon-action ${savedCls}" data-wl="${esc(movie.id)}" data-saved="${movie.in_watchlist ? "1" : "0"}" title="${movie.in_watchlist ? "Remove from My List" : "Add to My List"}">
          <svg viewBox="0 0 24 24" width="14" height="14" fill="${movie.in_watchlist ? "currentColor" : "none"}" stroke="currentColor" stroke-width="2">
            <path d="M6 4h12v16l-6-4-6 4V4z"/>
          </svg>
        </button>
        ${
          showDismiss
            ? `<button type="button" class="icon-action dismiss" data-dismiss="${esc(movie.id)}" title="Not interested">
                <svg viewBox="0 0 24 24" width="13" height="13" fill="none" stroke="currentColor" stroke-width="2">
                  <path d="M18 6L6 18M6 6l12 12"/>
                </svg>
              </button>`
            : ""
        }
      </div>
      <div class="card-body">
        <div class="card-tags">${tags}</div>
        ${explainBlock}
        <div class="card-footer">
          ${renderStarButtons(movie.id, movie.user_rating)}
          <span class="card-rating-label">${ratingLabel}</span>
        </div>
      </div>
    </article>
  `;
}

const _hasFinePointer = window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches;

function attachCardEvents(container) {
  container.querySelectorAll("[data-open]").forEach((card) => {
    card.addEventListener("click", (e) => {
      if (e.target.closest("button")) return;
      const movieId = card.dataset.open;
      if (window.FlixParticles?.playCardMorph && card.dataset.title) {
        // Start fetching full details immediately while particles form the title & morph into the info board!
        clearTimeout(touchTitleTimer);
        const detailPromise = api(`/api/movies/${encodeURIComponent(movieId)}`).catch((err) => ({ __err: err }));
        window.FlixParticles.playCardMorph(card.dataset.title, card.dataset.accent, {
          fastGather: _hasFinePointer,
          onReveal: () => {
            openMovieModal(movieId, { detailPromise, warpReveal: true });
          },
        });
        return;
      }
      openMovieModal(movieId);
    });
    // Keyboard / Smart TV remote navigation (Enter / Space opens details)
    card.addEventListener("keydown", (e) => {
      if (e.target !== card) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        const movieId = card.dataset.open;
        if (window.FlixParticles?.playCardMorph && card.dataset.title) {
          const detailPromise = api(`/api/movies/${encodeURIComponent(movieId)}`).catch((err) => ({ __err: err }));
          window.FlixParticles.playCardMorph(card.dataset.title, card.dataset.accent, {
            fastGather: _hasFinePointer,
            onReveal: () => openMovieModal(movieId, { detailPromise, warpReveal: true }),
          });
          return;
        }
        openMovieModal(movieId);
      }
    });
    if (!_hasFinePointer) return;
    // Interactive 3D tilt + spotlight sheen + space particles ONLY on mouse/trackpad devices
    let tiltRaf = null;
    card.addEventListener("pointerenter", () => {
      if (window.FlixParticles && card.dataset.title) {
        window.FlixParticles.formTitle(card.dataset.title, card.dataset.accent);
      }
      document.body.classList.add("title-forming");
    });
    card.addEventListener("pointermove", (e) => {
      const evX = e.clientX;
      const evY = e.clientY;
      if (tiltRaf) return;
      tiltRaf = requestAnimationFrame(() => {
        tiltRaf = null;
        const rect = card.getBoundingClientRect();
        const px = (evX - rect.left) / Math.max(rect.width, 1);
        const py = (evY - rect.top) / Math.max(rect.height, 1);
        card.style.setProperty("--mx", `${(px * 100).toFixed(1)}%`);
        card.style.setProperty("--my", `${(py * 100).toFixed(1)}%`);
        const rx = ((0.5 - py) * 7.0).toFixed(2);
        const ry = ((px - 0.5) * 8.5).toFixed(2);
        card.style.transform = `perspective(700px) translateY(-6px) scale(1.03) rotateX(${rx}deg) rotateY(${ry}deg)`;
      });
    });
    card.addEventListener("pointerleave", () => {
      if (tiltRaf) {
        cancelAnimationFrame(tiltRaf);
        tiltRaf = null;
      }
      card.style.transform = "";
      if (window.FlixParticles?.isCardActive?.()) return;
      document.body.classList.remove("title-forming");
      if (window.FlixParticles) {
        window.FlixParticles.release(200);
      }
    });
  });

  container.querySelectorAll("[data-wl]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      const id = btn.dataset.wl;
      const saved = btn.dataset.saved === "1";
      try {
        const profile = await api(`/api/watchlist/${encodeURIComponent(id)}`, {
          method: saved ? "DELETE" : "POST",
        });
        updateProfileUI(profile);
        toast(saved ? "Removed from My List" : "Added to My List");
        await refreshActiveView();
      } catch (err) {
        toast(err.message);
      }
    });
  });

  container.querySelectorAll("[data-dismiss]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      try {
        const profile = await api(`/api/dismiss/${encodeURIComponent(btn.dataset.dismiss)}`, { method: "POST" });
        updateProfileUI(profile);
        toast("Hidden from recommendations");
        await refreshActiveView();
      } catch (err) {
        toast(err.message);
      }
    });
  });

  container.querySelectorAll(".mini-stars").forEach((group) => {
    const movieId = group.dataset.movieId;
    const buttons = [...group.querySelectorAll(".star-btn")];
    buttons.forEach((btn, idx) => {
      btn.addEventListener("mouseenter", () => {
        buttons.forEach((b, i) => b.classList.toggle("hovered", i <= idx));
      });
      btn.addEventListener("mouseleave", () => {
        buttons.forEach((b) => b.classList.remove("hovered"));
      });
      btn.addEventListener("click", async (e) => {
        e.stopPropagation();
        await handleRate(movieId, Number(btn.dataset.rate));
      });
    });
  });
}

function renderNetflixRows(rows) {
  const container = document.getElementById("rows-container");
  const allMovies = [];
  container.innerHTML = rows
    .map((row) => {
      allMovies.push(...row.movies);
      const isTop10 = row.style === "top10";
      const cardsHTML = row.movies
        .map((m, idx) => {
          state.lastRecMap.set(m.id, m);
          if (isTop10) {
            return `
              <div class="top10-item">
                <span class="top10-rank">${idx + 1}</span>
                ${renderMovieCard(m, { showMatch: true, showDismiss: true })}
              </div>
            `;
          }
          return renderMovieCard(m, { showMatch: Boolean(m.match_percent), showDismiss: false });
        })
        .join("");

      return `
        <div class="carousel-section">
          <div class="carousel-head">
            <h2 class="carousel-title">${esc(row.title)}</h2>
          </div>
          <div class="carousel-wrapper">
            <button type="button" class="carousel-arrow prev" data-scroll="-1" aria-label="Scroll left">‹</button>
            <div class="carousel-track">${cardsHTML}</div>
            <button type="button" class="carousel-arrow next" data-scroll="1" aria-label="Scroll right">›</button>
          </div>
        </div>
      `;
    })
    .join("");

  attachCardEvents(container);
  container.querySelectorAll(".carousel-arrow").forEach((btn) => {
    btn.addEventListener("click", () => {
      const track = btn.parentElement.querySelector(".carousel-track");
      const dir = Number(btn.dataset.scroll);
      track.scrollBy({ left: dir * Math.max(520, track.clientWidth * 0.78), behavior: "smooth" });
    });
  });

  // Lazily upgrade visible rows immediately & observe the rest as user scrolls!
  observeMissingPosters(container);
  queuePostersForMovies(allMovies.slice(0, 24));
}

function renderPipelineStrip(pipeline) {
  const el = document.getElementById("pipeline-strip");
  if (!el || !pipeline || !pipeline.stage1_total) {
    if (el) el.classList.add("hidden");
    return;
  }
  el.innerHTML = `
    <span><strong>${pipeline.stage1_total.toLocaleString()}</strong> films</span>
    <span>→</span>
    <span><strong>${pipeline.stage1_filtered.toLocaleString()}</strong> aisle filtered</span>
    <span>→</span>
    <span><strong>${pipeline.stage2_candidates.toLocaleString()}</strong> vibe candidates ranked</span>
    <span>→</span>
    <span><strong>${pipeline.final_returned}</strong> shown (${pipeline.elapsed_ms} ms)</span>
    <span class="pipeline-tag">Sparse AI · ${pipeline.sparse_memory_mb} MB RAM</span>
  `;
  el.classList.remove("hidden");
}

// ------------------------------------------------------------------
// Home / Recommendations Loading
// ------------------------------------------------------------------
async function handleRate(movieId, rating) {
  try {
    const profile = await api("/api/rate", {
      method: "POST",
      body: JSON.stringify({ movie_id: movieId, rating }),
    });
    updateProfileUI(profile);
    toast(`Rated ${rating}/5 — AI updated`);
    await refreshActiveView();
  } catch (err) {
    toast(err.message);
  }
}

function updateProfileUI(profile) {
  state.profile = profile;
  document.getElementById("watchlist-count").textContent = profile.watchlist_count;
  const pill = document.getElementById("status-pill");
  const label = document.getElementById("status-label");
  label.textContent = `${profile.personalization_level}${profile.total_rated ? ` · ${profile.total_rated}` : ""}`;
  pill.classList.toggle("active", profile.total_rated > 0);
}

async function loadRecommendations() {
  const onboarding = document.getElementById("onboarding-banner");
  const twinStrip = document.getElementById("twin-strip");
  const recControls = document.getElementById("rec-controls");
  const rowsContainer = document.getElementById("rows-container");
  const gridWrap = document.getElementById("rec-grid-wrap");
  const grid = document.getElementById("rec-grid");
  const empty = document.getElementById("rec-empty");
  const feedTitle = document.getElementById("feed-title");
  const feedSub = document.getElementById("feed-subtitle");

  const t = document.getElementById("rec-type").value;
  const g = document.getElementById("rec-genre").value;
  const mo = document.getElementById("rec-mood").value;
  const d = document.getElementById("rec-decade").value;
  const rt = document.getElementById("rec-runtime").value;
  const hasFilter = Boolean(t || g || mo || d || rt);

  // Vibe search mode -> detailed grid
  if (state.vibeQuery) {
    onboarding.classList.add("hidden");
    recControls.classList.add("hidden");
    document.getElementById("tune-drawer").classList.add("hidden");
    rowsContainer.classList.add("hidden");
    gridWrap.classList.remove("hidden");

    const data = await api("/api/search/vibe", {
      method: "POST",
      body: JSON.stringify({ query: state.vibeQuery, limit: 24 }),
    });

    const cueEl = document.getElementById("parsed-cues");
    const pills = [];
    (data.parsed.matched_genres || []).forEach((x) => pills.push(`<span class="cue-pill">Genre: ${esc(x)}</span>`));
    (data.parsed.matched_moods || []).forEach((x) => pills.push(`<span class="cue-pill">Mood: ${esc(x)}</span>`));
    if (data.parsed.max_runtime) pills.push(`<span class="cue-pill">Max ${data.parsed.max_runtime}m</span>`);
    if (data.parsed.min_runtime) pills.push(`<span class="cue-pill">Min ${data.parsed.min_runtime}m</span>`);
    if (data.parsed.year_range) pills.push(`<span class="cue-pill">Era ${data.parsed.year_range[0]}–${data.parsed.year_range[1]}</span>`);
    (data.parsed.negated || []).forEach((x) => pills.push(`<span class="cue-pill neg">No ${esc(x)}</span>`));
    cueEl.innerHTML = pills.join("");
    cueEl.classList.toggle("hidden", !pills.length);

    feedTitle.textContent = `Vibe matches for "${data.query}"`;
    feedSub.textContent = `Ranked by sparse TF-IDF semantic similarity${state.profile?.total_rated ? " + your personal taste" : ""}.`;
    renderPipelineStrip(data.pipeline);
    state.lastRecMap.clear();
    data.results.forEach((m) => state.lastRecMap.set(m.id, m));

    if (!data.results.length) {
      grid.innerHTML = "";
      empty.classList.remove("hidden");
      return;
    }
    empty.classList.add("hidden");
    grid.innerHTML = data.results.map((m) => renderMovieCard(m, { showMatch: true })).join("");
    attachCardEvents(grid);
    queuePostersForMovies(data.results);
    return;
  }

  recControls.classList.remove("hidden");

  // Default Netflix Carousel Home!
  if (state.recMode === "hybrid" && !hasFilter) {
    rowsContainer.classList.remove("hidden");
    gridWrap.classList.add("hidden");
    const data = await api("/api/rows");
    state.featured = data.featured || [];
    if (state.featured.length) {
      renderHeroBillboard(state.featuredIdx);
      queuePostersForMovies(state.featured);
    }
    onboarding.classList.toggle("hidden", !data.cold_start);
    renderPipelineStrip(data.pipeline);
    if (data.taste_twins && data.taste_twins.length && !data.cold_start) {
      twinStrip.innerHTML =
        `<span class="twin-label">Twins:</span>` +
        data.taste_twins.slice(0, 2).map((t) => `<span class="twin-chip">${esc(t.profile)}</span>`).join("");
      twinStrip.classList.remove("hidden");
    } else {
      twinStrip.classList.add("hidden");
    }
    state.lastRecMap.clear();
    renderNetflixRows(data.rows || []);
    return;
  }

  // Content / Collaborative / Filtered Grid Mode
  rowsContainer.classList.add("hidden");
  gridWrap.classList.remove("hidden");

  const wC = Number(document.getElementById("w-content").value) / 100;
  const wF = Number(document.getElementById("w-collab").value) / 100;
  const wQ = Number(document.getElementById("w-quality").value) / 100;
  const params = new URLSearchParams({
    mode: state.recMode,
    content_weight: wC.toFixed(2),
    collab_weight: wF.toFixed(2),
    quality_weight: wQ.toFixed(2),
    limit: "24",
  });
  if (t) params.set("media_type", t);
  if (g) params.set("genre", g);
  if (mo) params.set("mood", mo);
  if (d) params.set("decade", d);
  if (rt) params.set("max_runtime", rt);

  const data = await api(`/api/recommendations?${params.toString()}`);
  onboarding.classList.toggle("hidden", !data.cold_start);
  renderPipelineStrip(data.pipeline);

  feedTitle.textContent =
    state.recMode === "content"
      ? "Content-Based Matches (TF-IDF)"
      : state.recMode === "collaborative"
        ? "Collaborative Picks (75 Sample Seed Profiles)"
        : "Filtered Hybrid Matches";
  feedSub.textContent =
    state.recMode === "collaborative"
      ? "Predicted from 75 synthetic sample seed profiles (not real FlixMatch users)."
      : `Blend: ${Math.round(data.weights.content * 100)}% Content · ${Math.round(data.weights.collaborative * 100)}% Collaborative (sample profiles) · ${Math.round(data.weights.quality * 100)}% Quality`;

  state.lastRecMap.clear();
  data.results.forEach((m) => state.lastRecMap.set(m.id, m));

  if (!data.results.length) {
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");
  grid.innerHTML = data.results.map((m) => renderMovieCard(m, { showMatch: true, showDismiss: true })).join("");
  attachCardEvents(grid);
  queuePostersForMovies(data.results);
}

// ------------------------------------------------------------------
// Discover (Local SQLite FTS5 + Live OMDb/TMDB)
// ------------------------------------------------------------------
async function loadDiscover(append = false) {
  if (!append) {
    state.discoverOffset = 0;
    state.discoverPage = 1;
  }
  const liveEnabled = document.getElementById("disc-live-toggle").checked;
  const params = new URLSearchParams({
    live: liveEnabled ? "true" : "false",
    page: String(state.discoverPage),
    limit: String(state.discoverLimit),
    offset: String(state.discoverOffset),
  });
  const s = document.getElementById("disc-search").value.trim();
  const t = document.getElementById("disc-type").value;
  const g = document.getElementById("disc-genre").value;
  const mo = document.getElementById("disc-mood").value;
  const r = document.getElementById("disc-rating").value;
  const d = document.getElementById("disc-decade").value;
  const l = document.getElementById("disc-language").value;
  const sort = document.getElementById("disc-sort").value;
  if (s) params.set("search", s);
  if (t) params.set("media_type", t);
  if (g) params.set("genre", g);
  if (mo) params.set("mood", mo);
  if (Number(r) > 0) params.set("min_rating", r);
  if (d) params.set("decade", d);
  if (l) params.set("language", l);
  if (sort) params.set("sort_by", sort);

  const data = await api(`/api/universal/discover?${params.toString()}`);

  document.getElementById("live-toggle-wrap").classList.toggle("active", data.mode === "universal_live");
  document.getElementById("discover-connect-cta").classList.toggle(
    "hidden",
    data.tmdb_connected || (state.meta?.imdb_movies || 0) >= 5000
  );

  const grid = document.getElementById("discover-grid");
  const empty = document.getElementById("discover-empty");
  const moreWrap = document.getElementById("discover-more-wrap");
  const shown = append ? grid.children.length + data.movies.length : data.movies.length;

  document.getElementById("discover-count").textContent =
    data.mode === "universal_live"
      ? `Showing ${shown.toLocaleString()} of ~${data.total.toLocaleString()} live movies & series (${(data.provider || "TMDB").toUpperCase()}).`
      : `Showing ${shown.toLocaleString()} of ${data.total.toLocaleString()} matching titles (${state.meta.total_movies.toLocaleString()} indexed locally).`;

  if (!append && !data.movies.length) {
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    moreWrap.classList.add("hidden");
    return;
  }
  empty.classList.add("hidden");
  const html = data.movies.map((m) => renderMovieCard(m)).join("");
  if (append) grid.insertAdjacentHTML("beforeend", html);
  else grid.innerHTML = html;
  attachCardEvents(grid);
  moreWrap.classList.toggle("hidden", !data.has_more);
  observeMissingPosters(grid);
  queuePostersForMovies(data.movies.slice(0, 24));
}

function loadWatchlist() {
  const list = state.profile?.watchlist || [];
  const grid = document.getElementById("watchlist-grid");
  const empty = document.getElementById("watchlist-empty");
  if (!list.length) {
    grid.innerHTML = "";
    empty.classList.remove("hidden");
    return;
  }
  empty.classList.add("hidden");
  grid.innerHTML = list.map((m) => renderMovieCard(m)).join("");
  attachCardEvents(grid);
  queuePostersForMovies(list);
}

function renderBarList(containerId, items, cls = "") {
  const el = document.getElementById(containerId);
  if (!items || !items.length) {
    el.innerHTML = `<p class="panel-note" style="margin:0;">Rate a few films to unlock this breakdown.</p>`;
    return;
  }
  const maxVal = Math.max(...items.map((x) => Math.max(x.strength, 0.2)));
  el.innerHTML = items
    .map((item) => {
      const pct = Math.max(10, Math.min(100, Math.round((Math.max(item.strength, 0.1) / maxVal) * 100)));
      return `
        <div class="bar-item">
          <div class="bar-meta"><span>${esc(item.name)}</span><span>★ ${item.avg_rating} (${item.count})</span></div>
          <div class="bar-track"><div class="bar-fill ${cls}" style="width:${pct}%"></div></div>
        </div>
      `;
    })
    .join("");
}

function loadProfileView() {
  const p = state.profile;
  if (!p) return;
  document.getElementById("profile-stats").innerHTML = `
    <div class="stat-card"><div class="stat-label">Movies Rated</div><div class="stat-value accent">${p.total_rated}</div></div>
    <div class="stat-card"><div class="stat-label">Average Rating</div><div class="stat-value">${p.avg_rating ? `★ ${p.avg_rating}` : "—"}</div></div>
    <div class="stat-card"><div class="stat-label">My List Saved</div><div class="stat-value">${p.watchlist_count}</div></div>
    <div class="stat-card"><div class="stat-label">AI Calibration</div><div class="stat-value" style="font-size:1.4rem;">${esc(p.personalization_level)}</div></div>
  `;
  renderBarList("top-genres", p.taste.top_genres, "cb");
  renderBarList("top-moods", p.taste.top_moods, "cf");
  renderBarList("top-directors", p.taste.top_directors, "");

  const twinsEl = document.getElementById("profile-twins");
  twinsEl.innerHTML = !p.taste_twins.length
    ? `<p class="panel-note" style="margin:0;">Rate 2–3 varied films to compare against the 75 sample seed profiles.</p>`
    : p.taste_twins
        .map((t) => `<div class="twin-row"><span>${esc(t.profile)} <small style="color:var(--text-dim);">(${t.shared} shared · sample profile)</small></span><span>${Math.min(99, Math.round(50 + t.similarity * 55))}% align</span></div>`)
        .join("");

  loadEvaluationDashboard();

  const ratedGrid = document.getElementById("rated-grid");
  const ratedEmpty = document.getElementById("rated-empty");
  document.getElementById("rated-history-sub").textContent = p.total_rated ? `${p.total_rated} film${p.total_rated === 1 ? "" : "s"}` : "";
  if (!p.rated_movies.length) {
    ratedGrid.innerHTML = "";
    ratedEmpty.classList.remove("hidden");
  } else {
    ratedEmpty.classList.add("hidden");
    ratedGrid.innerHTML = p.rated_movies.map((m) => renderMovieCard(m)).join("");
    attachCardEvents(ratedGrid);
    queuePostersForMovies(p.rated_movies);
  }
}

async function refreshActiveView() {
  if (state.activeTab === "for-you") await loadRecommendations();
  else if (state.activeTab === "discover") await loadDiscover(false);
  else if (state.activeTab === "watchlist") loadWatchlist();
  else if (state.activeTab === "profile") loadProfileView();
}

async function switchTab(tabName) {
  state.activeTab = tabName;
  document.querySelectorAll(".nav-tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${tabName}`));
  window.scrollTo({ top: 0, behavior: "smooth" });
  await refreshActiveView();
}

// ------------------------------------------------------------------
// Movie Detail Modal
// ------------------------------------------------------------------
async function openMovieModal(movieId, { detailPromise = null, warpReveal = false } = {}) {
  const backdrop = document.getElementById("modal-backdrop");
  const content = document.getElementById("modal-content");
  backdrop.classList.remove("morph-closing");
  backdrop.classList.toggle("warp-reveal", warpReveal);
  backdrop.classList.remove("hidden");
  document.body.style.overflow = "hidden";
  if (!modalHistoryPushed) {
    modalHistoryPushed = true;
    try { history.pushState({ flixModal: true }, ""); } catch {}
  }
  if (!detailPromise) {
    content.innerHTML = `<div style="padding:54px;text-align:center;color:var(--text-muted);">Loading details…</div>`;
  }

  try {
    const resolved = detailPromise ? await detailPromise : await api(`/api/movies/${encodeURIComponent(movieId)}`);
    if (resolved && resolved.__err) throw resolved.__err;
    const m = resolved;
    syncModalParticleBorder();
    const recInfo = state.lastRecMap.get(m.id);
    const exp = recInfo?.explanation || null;
    const ytFallback = `https://www.youtube.com/results?search_query=${encodeURIComponent(`${m.title} ${m.year || ""} official trailer`)}`;
    const trailerHref = m.trailer_url || ytFallback;
    const bgUrl = m.backdrop_url || m.poster_url || "";
    const backdropHTML = bgUrl ? `<div class="modal-hero-bg" style="background-image:url('${esc(bgUrl)}');"></div>` : "";
    const sourceBadge = m.media_type === "series"
      ? `<span class="source-badge" style="background:rgba(94,168,232,0.25);color:#bae6fd;">SERIES</span>`
      : m.source === "tmdb"
        ? `<span class="source-badge">LIVE</span>`
        : "";

    const expFacts = [];
    if (exp?.shared_genres?.length) expFacts.push(`<div class="exp-fact"><strong>Shared Genres</strong>${esc(exp.shared_genres.join(", "))}</div>`);
    if (exp?.shared_themes?.length) expFacts.push(`<div class="exp-fact"><strong>Similar Themes</strong>${esc(exp.shared_themes.join(", "))}</div>`);
    else if (exp?.shared_moods?.length) expFacts.push(`<div class="exp-fact"><strong>Matching Moods</strong>${esc(exp.shared_moods.join(", "))}</div>`);
    if (exp?.anchor_movies?.length) expFacts.push(`<div class="exp-fact"><strong>Because You Liked</strong>${esc(exp.anchor_movies.join(" & "))}</div>`);
    if (exp?.cf_summary) expFacts.push(`<div class="exp-fact"><strong>Sample Seed Profiles</strong>${esc(exp.cf_summary)}</div>`);

    const explainHTML = recInfo && recInfo.score_breakdown
      ? `
        <div class="explain-box">
          <h4>Why This Film Was Recommended · ${recInfo.match_percent}% match</h4>
          ${expFacts.length ? `<div class="exp-grid">${expFacts.join("")}</div>` : ""}
          <div class="reason-list">${(recInfo.reasons || []).map((r) => `<span class="reason-pill">${esc(r)}</span>`).join("")}</div>
          <div class="score-bars">
            ${recInfo.score_breakdown.query !== undefined ? `<div class="bar-item"><div class="bar-meta"><span>Vibe Query Match</span><span>${Math.round(recInfo.score_breakdown.query * 100)}%</span></div><div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, Math.round(recInfo.score_breakdown.query * 100))}%"></div></div></div>` : ""}
            <div class="bar-item"><div class="bar-meta"><span>Content Similarity (TF-IDF)</span><span>${Math.round((recInfo.score_breakdown.content || 0) * 100)}%</span></div><div class="bar-track"><div class="bar-fill cb" style="width:${Math.min(100, Math.round((recInfo.score_breakdown.content || 0) * 100))}%"></div></div></div>
            <div class="bar-item"><div class="bar-meta"><span>Collaborative (75 Sample Profiles)</span><span>${Math.round((recInfo.score_breakdown.collaborative || 0) * 100)}%</span></div><div class="bar-track"><div class="bar-fill cf" style="width:${Math.min(100, Math.round((recInfo.score_breakdown.collaborative || 0) * 100))}%"></div></div></div>
          </div>
        </div>`
      : "";

    const simHTML = (m.similar || []).slice(0, 6).map((s) => {
      const sAccent = (s.palette && s.palette[2]) || "#e50914";
      return `<div class="sim-card" data-sim-open="${esc(s.id)}" data-sim-accent="${esc(sAccent)}">${buildPosterHTML(s, { showMatch: true, compact: true })}</div>`;
    }).join("");

    content.innerHTML = `
      <div class="modal-hero">
        ${backdropHTML}
        <div class="modal-poster">${buildPosterHTML(m)}</div>
        <div class="modal-info">
          <h2 class="modal-title" id="modal-title">${esc(m.title)} ${sourceBadge}</h2>
          <p class="modal-tagline">${m.tagline ? `"${esc(m.tagline)}"` : ""}</p>
          <div class="modal-meta">
            <span>${esc(m.year_display || m.year || "—")}</span><span>·</span>
            <span>${m.runtime || "—"} min${m.media_type === "series" ? "/ep" : ""}</span><span>·</span>
            <span>${esc(m.language || "")}</span><span>·</span>
            <span style="color:var(--gold);font-weight:700;">★ ${Number(m.rating).toFixed(1)}</span>
          </div>
          <div class="card-tags">
            ${(m.genres || []).map((g) => `<span class="tag">${esc(g)}</span>`).join("")}
            ${(m.moods || []).map((mo) => `<span class="tag" style="color:#ffe88c;background:var(--gold-soft);">${esc(mo)}</span>`).join("")}
          </div>
          <p class="modal-overview">${esc(m.overview)}</p>
          <div class="modal-credits">
            <div><strong>${m.media_type === "series" ? "Creator / Writer:" : "Director:"}</strong> ${esc(m.director || "Unknown")}</div>
            <div><strong>Cast:</strong> ${esc((m.cast || []).join(", ") || "Ensemble / Archival")}</div>
          </div>
          <div class="modal-actions">
            <a class="btn-trailer" href="${esc(trailerHref)}" target="_blank" rel="noopener noreferrer">▶ ${m.trailer_url ? "Watch Trailer" : "Find Trailer"}</a>
            <button type="button" class="btn-outline ${m.in_watchlist ? "active" : ""}" id="modal-wl-btn">
              ${m.in_watchlist ? "✓ In My List" : "+ My List"}
            </button>
            <div class="modal-rate-box">
              <span style="font-size:0.76rem;color:var(--text-muted);">${m.user_rating ? "Rated:" : "Rate:"}</span>
              ${renderStarButtons(m.id, m.user_rating)}
              ${m.user_rating ? `<button type="button" class="link-btn" id="modal-unrate">Clear</button>` : ""}
            </div>
          </div>
        </div>
      </div>
      <div class="modal-body">
        ${explainHTML}
        <div>
          <h3 style="font-size:1.15rem;font-weight:700;margin-bottom:12px;">More Like This</h3>
          <div class="similar-strip">${simHTML}</div>
        </div>
      </div>
    `;

    content.querySelectorAll(".mini-stars .star-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await handleRate(m.id, Number(btn.dataset.rate));
        openMovieModal(m.id);
      });
    });
    const unrateBtn = document.getElementById("modal-unrate");
    if (unrateBtn) {
      unrateBtn.addEventListener("click", async () => {
        const profile = await api(`/api/rate/${encodeURIComponent(m.id)}`, { method: "DELETE" });
        updateProfileUI(profile);
        toast("Rating removed");
        await refreshActiveView();
        openMovieModal(m.id);
      });
    }
    document.getElementById("modal-wl-btn").addEventListener("click", async () => {
      const profile = await api(`/api/watchlist/${encodeURIComponent(m.id)}`, { method: m.in_watchlist ? "DELETE" : "POST" });
      updateProfileUI(profile);
      toast(m.in_watchlist ? "Removed from My List" : "Added to My List");
      await refreshActiveView();
      openMovieModal(m.id);
    });
    content.querySelectorAll("[data-sim-open]").forEach((c) => {
      c.addEventListener("click", () => {
        const simId = c.dataset.simOpen;
        const simAccent = c.dataset.simAccent || "#e50914";
        if (window.FlixParticles?.playCardSwap) {
          const r = c.getBoundingClientRect();
          const backdrop = document.getElementById("modal-backdrop");
          backdrop.classList.add("morph-closing");
          // Prefetch the suggested film right away while particles zip onto it & expand!
          const detailPromise = api(`/api/movies/${encodeURIComponent(simId)}`).catch((err) => ({ __err: err }));
          window.FlixParticles.playCardSwap(
            { x: r.left, y: r.top, w: r.width, h: r.height, r: 8 },
            simAccent,
            () => {
              const modalEl = backdrop.querySelector(".modal");
              if (modalEl) modalEl.scrollTop = 0;
              openMovieModal(simId, { detailPromise, warpReveal: true });
            }
          );
          return;
        }
        openMovieModal(simId);
      });
    });

    queuePostersForMovies([m, ...(m.similar || []).slice(0, 6)]);
    setTimeout(syncModalParticleBorder, 60);
    setTimeout(syncModalParticleBorder, 240);
  } catch (err) {
    content.innerHTML = `<div style="padding:48px;text-align:center;color:var(--danger);">${esc(err.message)}</div>`;
  }
}

function renderEvaluationReport(k) {
  const report = state.evalReport;
  const el = document.getElementById("eval-content");
  if (!report || !report.models || !report.models.length) {
    el.innerHTML = `<p class="panel-note" style="margin:0;">Evaluation unavailable.</p>`;
    return;
  }
  const kStr = String(k);
  const bestPrec = Math.max(...report.models.map((m) => m.metrics[kStr].precision));
  const bestRec = Math.max(...report.models.map((m) => m.metrics[kStr].recall));
  const bestNdcg = Math.max(...report.models.map((m) => m.metrics[kStr].ndcg));
  const bestHit = Math.max(...report.models.map((m) => m.metrics[kStr].hit_rate));

  document.getElementById("eval-subtitle").textContent =
    `${report.protocol} · ${report.evaluated_profiles} synthetic seed profiles · ${report.total_heldout_likes.toLocaleString()} held-out likes · Pool: ${report.candidate_pool_size} films.`;

  const rowsHTML = report.models
    .map((m) => {
      const s = m.metrics[kStr];
      const isH = m.id === "hybrid" ? "is-hybrid" : "";
      return `
        <tr class="${isH}">
          <td>${esc(m.name)}</td>
          <td class="${s.precision === bestPrec ? "eval-best" : ""}">${s.precision.toFixed(3)}</td>
          <td class="${s.recall === bestRec ? "eval-best" : ""}">${s.recall.toFixed(3)}</td>
          <td>${s.f1.toFixed(3)}</td>
          <td class="${s.ndcg === bestNdcg ? "eval-best" : ""}">${s.ndcg.toFixed(3)}</td>
          <td class="${s.hit_rate === bestHit ? "eval-best" : ""}">${(s.hit_rate * 100).toFixed(1)}%</td>
          <td>${(s.coverage * 100).toFixed(1)}%</td>
        </tr>
      `;
    })
    .join("");

  const barMax = Math.max(bestPrec, 0.05);
  const barsHTML = report.models
    .map((m) => {
      const s = m.metrics[kStr];
      const pct = Math.max(6, Math.round((s.precision / barMax) * 100));
      const cls = m.id === "content" ? "cb" : m.id === "collaborative" ? "cf" : "";
      return `
        <div class="bar-item">
          <div class="bar-meta"><span>${esc(m.name)}</span><span>Prec@${k} = ${s.precision.toFixed(3)} · NDCG@${k} = ${s.ndcg.toFixed(3)}</span></div>
          <div class="bar-track"><div class="bar-fill ${cls}" style="width:${pct}%"></div></div>
        </div>
      `;
    })
    .join("");

  el.innerHTML = `
    <div class="eval-table-wrap">
      <table class="eval-table">
        <thead>
          <tr>
            <th>Model</th>
            <th>Precision@${k}</th>
            <th>Recall@${k}</th>
            <th>F1@${k}</th>
            <th>NDCG@${k}</th>
            <th>Hit Rate@${k}</th>
            <th>Coverage@${k}</th>
          </tr>
        </thead>
        <tbody>${rowsHTML}</tbody>
      </table>
    </div>
    <div class="eval-bars">${barsHTML}</div>
    <p class="eval-note">ℹ️ ${esc(report.data_note)} Reproducible via CLI: <code>python evaluate.py</code>.</p>
  `;
}

async function loadEvaluationDashboard() {
  try {
    if (!state.evalReport) {
      state.evalReport = await api("/api/evaluation");
    }
    renderEvaluationReport(state.evalK);
  } catch (err) {
    document.getElementById("eval-content").innerHTML = `<p class="panel-note" style="color:var(--danger);margin:0;">Failed to evaluate: ${esc(err.message)}</p>`;
  }
}

// Interactive Rate-to-Personalize Onboarding Wizard
async function openOnboardingModal() {
  const backdrop = document.getElementById("onboarding-backdrop");
  backdrop.classList.remove("hidden");
  document.body.style.overflow = "hidden";
  state.obPrevIds = [];
  await refreshOnboardingData();
}

function closeOnboardingModal() {
  document.getElementById("onboarding-backdrop").classList.add("hidden");
  document.body.style.overflow = "";
  refreshActiveView();
}

async function refreshOnboardingData() {
  const data = await api("/api/onboarding");
  const pct = Math.min(100, Math.round((data.total_rated / data.target_count) * 100));
  document.getElementById("ob-progress-fill").style.width = `${pct}%`;
  document.getElementById("ob-progress-label").textContent =
    data.total_rated >= data.target_count
      ? `✓ ${data.total_rated} rated — Hybrid AI unlocked!`
      : `${data.total_rated} / ${data.target_count} rated`;
  document.getElementById("ob-preview-badge").textContent = data.cold_start ? "Starter" : "Live Personalized";

  const grid = document.getElementById("ob-starter-grid");
  grid.innerHTML = data.starters
    .map(
      (m) => `
      <div class="ob-card ${m.user_rating ? "rated" : ""}">
        ${buildPosterHTML(m, { compact: true })}
        <div class="ob-card-rate">
          ${renderStarButtons(m.id, m.user_rating)}
          <span class="card-rating-label">${m.user_rating ? `${m.user_rating}★` : ""}</span>
        </div>
      </div>
    `
    )
    .join("");
  queuePostersForMovies(data.starters);

  grid.querySelectorAll(".mini-stars").forEach((grp) => {
    const mid = grp.dataset.movieId;
    grp.querySelectorAll(".star-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const profile = await api("/api/rate", {
          method: "POST",
          body: JSON.stringify({ movie_id: mid, rating: Number(btn.dataset.rate) }),
        });
        updateProfileUI(profile);
        await refreshOnboardingData();
      });
    });
  });

  const prevSet = new Set(state.obPrevIds);
  const previewEl = document.getElementById("ob-preview-list");
  previewEl.innerHTML = data.preview
    .map((m) => {
      const isNew = prevSet.size > 0 && !prevSet.has(m.id);
      const why = m.explanation?.chips?.[0] || m.reasons?.[0] || `${m.genres[0]} · ★ ${m.rating}`;
      return `
        <div class="ob-prev-row ${isNew ? "is-new" : ""}">
          <div class="ob-prev-thumb">${m.poster_url ? `<img src="${esc(m.poster_url)}" alt="" />` : ""}</div>
          <div class="ob-prev-info">
            <div class="ob-prev-title">${esc(m.title)}</div>
            <div class="ob-prev-why">${esc(why)}</div>
          </div>
          ${isNew ? `<span class="ob-delta">NEW</span>` : `<span class="match-pill">${m.match_percent}%</span>`}
        </div>
      `;
    })
    .join("");
  state.obPrevIds = data.preview.map((m) => m.id);
  queuePostersForMovies(data.preview);
}

function syncModalParticleBorder() {
  const backdrop = document.getElementById("modal-backdrop");
  if (!backdrop || backdrop.classList.contains("hidden")) return;
  const modal = backdrop.querySelector(".modal");
  if (!modal || !window.FlixParticles?.updateCardRect) return;
  const r = modal.getBoundingClientRect();
  if (r.width < 120 || r.height < 120) return;
  window.FlixParticles.updateCardRect({
    x: r.left,
    y: r.top,
    w: r.width,
    h: r.height,
    r: window.innerWidth <= 720 ? 14 : 18,
  });
}

let modalHistoryPushed = false;
function closeModal(fromPopState = false) {
  const backdrop = document.getElementById("modal-backdrop");
  if (!backdrop || backdrop.classList.contains("hidden")) return;
  backdrop.classList.add("morph-closing");
  if (window.FlixParticles?.returnFromCard) {
    window.FlixParticles.returnFromCard(() => {
      backdrop.classList.add("hidden");
      backdrop.classList.remove("morph-closing", "warp-reveal");
      document.body.style.overflow = "";
    });
  } else {
    backdrop.classList.add("hidden");
    backdrop.classList.remove("morph-closing", "warp-reveal");
    document.body.style.overflow = "";
  }
  if (!fromPopState && modalHistoryPushed) {
    modalHistoryPushed = false;
    try { history.back(); } catch {}
  }
}

window.addEventListener("resize", () => {
  if (document.body.classList.contains("card-border-live")) {
    syncModalParticleBorder();
  }
}, { passive: true });
window.addEventListener("popstate", () => {
  const backdrop = document.getElementById("modal-backdrop");
  if (backdrop && !backdrop.classList.contains("hidden")) {
    modalHistoryPushed = false;
    closeModal(true);
  }
});

// ------------------------------------------------------------------
// Modals, Presets & Init
// ------------------------------------------------------------------
function fillSelect(id, options, placeholder) {
  const sel = document.getElementById(id);
  sel.innerHTML = `<option value="">${placeholder}</option>` + options.map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join("");
}

function renderPresets(targetId) {
  const el = document.getElementById(targetId);
  if (!el || !state.meta) return;
  el.innerHTML = state.meta.presets
    .map((p) => `<button type="button" class="preset-card" data-preset="${esc(p.id)}"><div class="preset-card-title">${esc(p.name)}</div><div class="preset-card-desc">${esc(p.description)}</div></button>`)
    .join("");
  el.querySelectorAll("[data-preset]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const profile = await api("/api/preset", { method: "POST", body: JSON.stringify({ preset_id: btn.dataset.preset }) });
      updateProfileUI(profile);
      toast("Loaded taste profile!");
      state.vibeQuery = "";
      document.getElementById("vibe-input").value = "";
      document.getElementById("vibe-clear").classList.add("hidden");
      document.getElementById("parsed-cues").classList.add("hidden");
      await switchTab("for-you");
    });
  });
}

function applyMetaCounts() {
  if (!state.meta) return;
  const total = state.meta.total_movies || 0;
  const ob = document.getElementById("onboarding-desc");
  if (ob) ob.textContent = `Rate any movies or click a starter taste to personalize FlixMatch across all ${total.toLocaleString()} films.`;
  const liveReady = Boolean(state.omdbStatus?.configured || state.tmdbStatus?.configured);
  const libPill = document.getElementById("library-pill-label");
  if (libPill) {
    libPill.textContent = liveReady ? `Live · ${total.toLocaleString()} Cached` : `${total.toLocaleString()} Ready`;
  }
  fillSelect("rec-genre", state.meta.genres, "All Genres");
  fillSelect("rec-mood", state.meta.moods, "All Moods");
  fillSelect("rec-decade", state.meta.decades, "Any Decade");
  fillSelect("disc-genre", state.meta.genres, "All Genres");
  fillSelect("disc-mood", state.meta.moods, "All Moods");
  fillSelect("disc-decade", state.meta.decades, "Any Decade");
  fillSelect("disc-language", state.meta.languages, "Any Language");
}

function renderLibraryModal() {
  const m = state.meta;
  if (!m) return;
  document.getElementById("library-stats-row").innerHTML = `
    <div class="tmdb-mini-stat"><span>Total Indexed</span><strong>${m.total_movies.toLocaleString()}</strong></div>
    <div class="tmdb-mini-stat"><span>Movies</span><strong>${(m.movies_only ?? m.total_movies).toLocaleString()}</strong></div>
    <div class="tmdb-mini-stat"><span>TV &amp; Web Series</span><strong>${(m.series_count || 0).toLocaleString()}</strong></div>
    <div class="tmdb-mini-stat"><span>IMDb Archive</span><strong>${(m.imdb_movies || 0).toLocaleString()}</strong></div>
    <div class="tmdb-mini-stat"><span>Real Posters</span><strong>${(m.movies_with_posters || 0).toLocaleString()}</strong></div>
    <div class="tmdb-mini-stat"><span>Sparse AI RAM</span><strong>${m.sparse_memory_mb} MB</strong></div>
    <div class="tmdb-mini-stat"><span>SQLite DB Size</span><strong>${m.db_size_mb} MB</strong></div>
  `;
}

function renderTMDBStatus() {
  const s = state.tmdbStatus || { configured: false, synced_count: 0, cached_posters: 0 };
  const o = state.omdbStatus || { configured: false };
  document.getElementById("tmdb-open-btn").classList.toggle("connected", s.configured || o.configured);
  document.getElementById("tmdb-stats-row").innerHTML = `
    <div class="tmdb-mini-stat"><span>Total AI Catalog</span><strong>${(state.meta?.total_movies || 0).toLocaleString()}</strong></div>
    <div class="tmdb-mini-stat"><span>OMDb API</span><strong>${o.configured ? "Connected" : "Off"}</strong></div>
    <div class="tmdb-mini-stat"><span>TMDB API</span><strong>${s.configured ? "Connected" : "Off"}</strong></div>
    <div class="tmdb-mini-stat"><span>Cached Posters</span><strong>${(state.meta?.movies_with_posters || s.cached_posters).toLocaleString()}</strong></div>
  `;
  document.getElementById("tmdb-connected-tools").classList.toggle("hidden", !s.configured);
  document.getElementById("tmdb-disconnect-btn").classList.toggle("hidden", !s.configured || s.source === "env");
  document.getElementById("omdb-enrich-btn").classList.toggle("hidden", !o.configured);
  document.getElementById("omdb-disconnect-btn").classList.toggle("hidden", !o.configured || o.source === "env");
  document.getElementById("omdb-key-input").placeholder = o.configured
    ? `OMDb connected (${o.masked_key}). Paste new key to replace...`
    : "Paste free OMDb API key (from omdbapi.com/apikey.aspx)...";
  document.getElementById("tmdb-key-input").placeholder = s.configured
    ? `Connected (${s.masked_key} · ${s.auth_mode}). Paste a new key to replace...`
    : "Paste TMDB v3 API key or v4 Read Access Token...";
}

function openLibraryModal() { renderLibraryModal(); document.getElementById("library-backdrop").classList.remove("hidden"); document.body.style.overflow = "hidden"; }
function closeLibraryModal() { document.getElementById("library-backdrop").classList.add("hidden"); document.body.style.overflow = ""; }
function openTMDBModal() { renderTMDBStatus(); document.getElementById("tmdb-backdrop").classList.remove("hidden"); document.body.style.overflow = "hidden"; }
function closeTMDBModal() { document.getElementById("tmdb-backdrop").classList.add("hidden"); document.body.style.overflow = ""; }

function renderSyncProgress(p) {
  const bar = document.getElementById("auto-sync-bar");
  const syncMsg = document.getElementById("auto-sync-msg");
  const syncPct = document.getElementById("auto-sync-pct");
  const syncFill = document.getElementById("auto-sync-fill");
  const wrap = document.getElementById("imdb-progress-wrap");
  const msg = document.getElementById("imdb-progress-msg");
  const pct = document.getElementById("imdb-progress-pct");
  const modalFill = document.getElementById("imdb-progress-bar");
  const autoState = document.getElementById("library-auto-state");

  if (bar && syncMsg && syncPct && syncFill) {
    bar.classList.toggle("hidden", !p.running);
    syncMsg.textContent = p.message || "Auto-loading IMDb movies & series…";
    syncPct.textContent = `${p.percent || 0}%`;
    syncFill.style.width = `${p.percent || 0}%`;
  }
  if (wrap && msg && pct && modalFill) {
    wrap.classList.toggle("hidden", !p.running && p.stage === "idle");
    msg.textContent = p.message || "";
    pct.textContent = `${p.percent || 0}%`;
    modalFill.style.width = `${p.percent || 0}%`;
  }
  if (autoState) {
    autoState.textContent = p.running
      ? `↻ ${p.message || "Auto-loading catalog…"}`
      : p.error
        ? `⚠ Last optional sync issue: ${p.error}`
        : `✓ Lightweight live mode active — 0 MB startup download (${(state.meta?.total_movies || 0).toLocaleString()} cached locally).`;
  }
}

function pollIMDbImport() {
  clearInterval(state.imdbPollTimer);
  state.imdbPollTimer = setInterval(async () => {
    try {
      const res = await api("/api/library/import-progress");
      const p = res.imdb_import;
      renderSyncProgress(p);
      if (!p.running) {
        clearInterval(state.imdbPollTimer);
        state.imdbPollTimer = null;
        if (res.meta) {
          state.meta = res.meta;
          applyMetaCounts();
          renderLibraryModal();
          renderTMDBStatus();
          renderSyncProgress(p);
          await refreshActiveView();
        }
        toast(p.error ? p.message : `Catalog ready! ${state.meta.total_movies.toLocaleString()} movies & series loaded automatically.`);
      }
    } catch {
      clearInterval(state.imdbPollTimer);
      state.imdbPollTimer = null;
    }
  }, 1500);
}

function updateWeightSummary() {
  const c = Number(document.getElementById("w-content").value);
  const f = Number(document.getElementById("w-collab").value);
  const q = Number(document.getElementById("w-quality").value);
  document.getElementById("w-content-val").textContent = c;
  document.getElementById("w-collab-val").textContent = f;
  document.getElementById("w-quality-val").textContent = q;
  const total = Math.max(c + f + q, 1);
  document.getElementById("weight-summary").textContent = `${Math.round((c / total) * 100)}% CB · ${Math.round((f / total) * 100)}% CF · ${Math.round((q / total) * 100)}% Quality`;
}

async function init() {
  window.addEventListener("scroll", () => {
    document.getElementById("navbar").classList.toggle("scrolled", window.scrollY > 36);
  }, { passive: true });

  const [meta, profile, tmdbStatus, omdbStatus, libStatus] = await Promise.all([
    api("/api/meta"),
    api("/api/profile"),
    api("/api/tmdb/status"),
    api("/api/omdb/status"),
    api("/api/library/status"),
  ]);
  state.meta = meta;
  state.tmdbStatus = tmdbStatus;
  state.omdbStatus = omdbStatus;
  updateProfileUI(profile);
  applyMetaCounts();
  renderLibraryModal();
  renderTMDBStatus();
  renderPresets("preset-grid");
  renderPresets("profile-presets");
  if (libStatus?.imdb_import) {
    renderSyncProgress(libStatus.imdb_import);
    if (libStatus.imdb_import.running) {
      pollIMDbImport();
    }
  }

  document.querySelectorAll("[data-tab]").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
  document.querySelectorAll("[data-goto]").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.goto)));

  // Vibe search
  const vibeInput = document.getElementById("vibe-input");
  const vibeClear = document.getElementById("vibe-clear");
  document.getElementById("vibe-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    state.vibeQuery = vibeInput.value.trim();
    vibeClear.classList.toggle("hidden", !state.vibeQuery);
    await loadRecommendations();
  });
  vibeClear.addEventListener("click", async () => {
    state.vibeQuery = "";
    vibeInput.value = "";
    vibeClear.classList.add("hidden");
    document.getElementById("parsed-cues").classList.add("hidden");
    await loadRecommendations();
  });
  document.querySelectorAll(".chip-prompt").forEach((chip) => {
    chip.addEventListener("click", async () => {
      vibeInput.value = chip.dataset.query;
      state.vibeQuery = chip.dataset.query;
      vibeClear.classList.remove("hidden");
      await loadRecommendations();
    });
  });

  // Modes & tune drawer
  document.querySelectorAll(".seg-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      state.recMode = btn.dataset.mode;
      document.querySelectorAll(".seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document.getElementById("weight-sliders").style.opacity = state.recMode === "hybrid" ? "1" : "0.45";
      await loadRecommendations();
    });
  });
  document.getElementById("toggle-tune").addEventListener("click", (e) => {
    const open = document.getElementById("tune-drawer").classList.toggle("hidden");
    e.currentTarget.classList.toggle("active", !open);
  });
  ["w-content", "w-collab", "w-quality"].forEach((id) => {
    const el = document.getElementById(id);
    el.addEventListener("input", updateWeightSummary);
    el.addEventListener("change", () => loadRecommendations());
  });
  ["rec-type", "rec-genre", "rec-mood", "rec-decade", "rec-runtime"].forEach((id) => {
    document.getElementById(id).addEventListener("change", () => loadRecommendations());
  });
  document.getElementById("clear-rec-filters").addEventListener("click", () => {
    ["rec-type", "rec-genre", "rec-mood", "rec-decade", "rec-runtime"].forEach((id) => (document.getElementById(id).value = ""));
    loadRecommendations();
  });

  // Discover filters
  document.getElementById("disc-search").addEventListener("input", () => {
    clearTimeout(state.discoverTimer);
    state.discoverTimer = setTimeout(() => loadDiscover(false), 220);
  });
  ["disc-type", "disc-genre", "disc-mood", "disc-rating", "disc-decade", "disc-language", "disc-sort", "disc-live-toggle"].forEach((id) => {
    document.getElementById(id).addEventListener("change", () => loadDiscover(false));
  });
  document.getElementById("discover-load-more").addEventListener("click", () => {
    state.discoverOffset += state.discoverLimit;
    state.discoverPage += 1;
    loadDiscover(true);
  });
  document.querySelectorAll("[data-disc-q]").forEach((chip) => {
    chip.addEventListener("click", () => {
      document.getElementById("disc-search").value = chip.dataset.discQ;
      loadDiscover(false);
    });
  });
  ["cta-open-tmdb", "empty-open-tmdb"].forEach((id) => document.getElementById(id)?.addEventListener("click", openTMDBModal));
  ["cta-open-library", "empty-open-library"].forEach((id) => document.getElementById(id)?.addEventListener("click", openLibraryModal));

  // Reset profile
  document.getElementById("reset-profile-btn").addEventListener("click", async () => {
    if (!confirm("Reset all your ratings, My List, and dismissed picks?")) return;
    updateProfileUI(await api("/api/reset", { method: "POST" }));
    toast("Taste profile reset");
    loadProfileView();
  });

  // Modal closes
  document.getElementById("modal-close").addEventListener("click", closeModal);
  document.getElementById("modal-backdrop").addEventListener("click", (e) => { if (e.target.id === "modal-backdrop") closeModal(); });
  document.getElementById("library-open-btn").addEventListener("click", openLibraryModal);
  document.getElementById("library-close").addEventListener("click", closeLibraryModal);
  document.getElementById("library-backdrop").addEventListener("click", (e) => { if (e.target.id === "library-backdrop") closeLibraryModal(); });
  document.getElementById("tmdb-open-btn").addEventListener("click", openTMDBModal);
  document.getElementById("tmdb-close").addEventListener("click", closeTMDBModal);
  document.getElementById("tmdb-backdrop").addEventListener("click", (e) => { if (e.target.id === "tmdb-backdrop") closeTMDBModal(); });

  // Automatic IMDb sync runs on server startup — no manual import/clear buttons needed.

  // OMDb actions
  document.getElementById("omdb-key-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = document.getElementById("omdb-save-btn");
    const key = document.getElementById("omdb-key-input").value.trim();
    if (!key) return toast("Paste your OMDb API key first");
    btn.disabled = true;
    btn.textContent = "Testing...";
    try {
      const res = await api("/api/omdb/config", { method: "POST", body: JSON.stringify({ api_key: key }) });
      state.omdbStatus = res.status;
      state.meta = res.meta;
      document.getElementById("omdb-key-input").value = "";
      renderTMDBStatus();
      toast("OMDb connected! Real posters will now auto-load.");
      await refreshActiveView();
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Save & Test";
    }
  });
  document.getElementById("omdb-enrich-btn").addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Upgrading...";
    try {
      const res = await api("/api/omdb/enrich-posters", { method: "POST", body: JSON.stringify({ limit: 30 }) });
      state.meta = res.meta;
      state.omdbStatus = res.status;
      renderTMDBStatus();
      toast(`Upgraded ${res.enrich.enriched} posters!`);
      await refreshActiveView();
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Upgrade 30 Posters";
    }
  });
  document.getElementById("omdb-disconnect-btn").addEventListener("click", async () => {
    const res = await api("/api/omdb/config", { method: "POST", body: JSON.stringify({ api_key: "" }) });
    state.omdbStatus = res.status;
    renderTMDBStatus();
    toast("OMDb disconnected");
  });

  // TMDB actions
  document.getElementById("tmdb-key-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = document.getElementById("tmdb-save-btn");
    const key = document.getElementById("tmdb-key-input").value.trim();
    if (!key) return toast("Paste your TMDB API key first");
    btn.disabled = true;
    btn.textContent = "Testing...";
    try {
      const res = await api("/api/tmdb/config", { method: "POST", body: JSON.stringify({ api_key: key }) });
      state.tmdbStatus = res.status;
      state.meta = res.meta;
      document.getElementById("tmdb-key-input").value = "";
      renderTMDBStatus();
      toast("TMDB connected!");
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Save & Test";
    }
  });
  document.getElementById("tmdb-disconnect-btn").addEventListener("click", async () => {
    const res = await api("/api/tmdb/config", { method: "POST", body: JSON.stringify({ api_key: "" }) });
    state.tmdbStatus = res.status;
    renderTMDBStatus();
    toast("TMDB disconnected");
  });
  document.getElementById("tmdb-sync-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Syncing...";
    try {
      const res = await api("/api/tmdb/sync", {
        method: "POST",
        body: JSON.stringify({ category: document.getElementById("tmdb-category").value, pages: Number(document.getElementById("tmdb-pages").value) }),
      });
      state.meta = res.meta;
      state.tmdbStatus = res.status;
      applyMetaCounts();
      renderTMDBStatus();
      const out = document.getElementById("tmdb-sync-result");
      out.textContent = `Added ${res.sync.added} movies, upgraded ${res.sync.enriched_curated_posters} posters!`;
      out.classList.remove("hidden");
      await refreshActiveView();
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Sync Now";
    }
  });
  document.getElementById("tmdb-enrich-btn")?.addEventListener("click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "Upgrading...";
    try {
      const res = await api("/api/tmdb/enrich-posters", { method: "POST", body: JSON.stringify({ limit: 40 }) });
      state.meta = res.meta;
      state.tmdbStatus = res.status;
      renderTMDBStatus();
      toast(`Upgraded ${res.enrich.enriched} posters!`);
      await refreshActiveView();
    } catch (err) {
      toast(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Upgrade 40 Posters";
    }
  });
  document.getElementById("tmdb-search-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const q = document.getElementById("tmdb-search-input").value.trim();
    const box = document.getElementById("tmdb-search-results");
    if (!q) return;
    box.innerHTML = `<p class="panel-note" style="margin:0;">Searching TMDB...</p>`;
    try {
      const res = await api(`/api/tmdb/search?q=${encodeURIComponent(q)}`);
      box.innerHTML = res.results.length
        ? res.results.map((hit) => `<div class="tmdb-hit">${hit.poster_url ? `<img src="${esc(hit.poster_url)}" alt="" />` : `<div style="width:44px;height:66px;border-radius:5px;background:var(--bg);"></div>`}<div class="tmdb-hit-info"><div class="tmdb-hit-title">${esc(hit.title)}</div><div class="tmdb-hit-meta">${hit.year || "—"} · ★ ${hit.rating}</div></div><button type="button" class="btn-outline" data-import-id="${hit.tmdb_id}">+ Add</button></div>`).join("")
        : `<p class="panel-note" style="margin:0;">No matches found.</p>`;
      box.querySelectorAll("[data-import-id]").forEach((b) => {
        b.addEventListener("click", async () => {
          b.disabled = true;
          b.textContent = "Adding...";
          try {
            const imp = await api(`/api/tmdb/import/${b.dataset.importId}`, { method: "POST" });
            state.meta = imp.meta;
            state.tmdbStatus = imp.status;
            applyMetaCounts();
            renderTMDBStatus();
            b.textContent = "Added ✓";
            toast(`Imported "${imp.movie.title}"`);
            await refreshActiveView();
          } catch (err) {
            b.disabled = false;
            b.textContent = "+ Add";
            toast(err.message);
          }
        });
      });
    } catch (err) {
      box.innerHTML = `<p class="panel-note" style="color:var(--danger);margin:0;">${esc(err.message)}</p>`;
    }
  });
  document.getElementById("tmdb-clear-btn")?.addEventListener("click", async () => {
    if (!confirm("Remove all synced TMDB movies?")) return;
    const res = await api("/api/tmdb/clear", { method: "POST" });
    state.meta = res.meta;
    state.tmdbStatus = res.status;
    applyMetaCounts();
    renderTMDBStatus();
    toast(`Removed ${res.removed} synced movies`);
    await refreshActiveView();
  });

  document.getElementById("open-onboarding-btn")?.addEventListener("click", openOnboardingModal);
  document.getElementById("profile-onboarding-btn")?.addEventListener("click", openOnboardingModal);
  document.getElementById("ob-close")?.addEventListener("click", closeOnboardingModal);
  document.getElementById("ob-done-btn")?.addEventListener("click", () => {
    closeOnboardingModal();
    switchTab("for-you");
  });
  document.getElementById("onboarding-backdrop")?.addEventListener("click", (e) => {
    if (e.target.id === "onboarding-backdrop") closeOnboardingModal();
  });

  document.querySelectorAll("#eval-k-tabs [data-eval-k]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.evalK = Number(btn.dataset.evalK);
      document.querySelectorAll("#eval-k-tabs .seg-btn").forEach((b) => b.classList.toggle("active", b === btn));
      if (state.evalReport) renderEvaluationReport(state.evalK);
    });
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      closeModal();
      closeTMDBModal();
      closeLibraryModal();
      closeOnboardingModal();
    }
  });

  await loadRecommendations();
}

init().catch((err) => {
  console.error(err);
  toast(`Failed to load FlixMatch: ${err.message}`);
});
