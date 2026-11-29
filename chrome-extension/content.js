// Delays the video picture on web pages so lip-sync matches Sonos Wi-Fi audio.
// Audio stays untouched (routed by Windows and streamed by Sonos Stream).
// A transparent overlay canvas displays video frames captured N ms earlier.
(() => {
  if (window.__sonosStreamDelay) return;
  window.__sonosStreamDelay = true;

  // Capture EVERY video frame at its native cadence (30/60 fps) and render it
  // exactly delayMs after the browser's scheduled presentation timestamp.
  const MAX_WIDTH = 1920;          // cap frame buffer resolution at 1080p
  const MEMORY_BUDGET_MB = 2000;   // frame buffer memory budget
  const SCALE_STEPS = [1, 0.9, 0.8, 0.75, 0.667, 0.5];  // downscale resolution before dropping fps

  let enabled = false;
  let delayMs = 2000;
  let video = null;
  let canvas = null;
  let ctx = null;
  let badge = null;
  let badgeTimer = null;
  let frames = [];             // [{t, bmp}], where t is scheduled display time (performance.now)
  let lastDrawn = null;
  let frameInterval = 1000 / 30;  // estimated frame duration, refined dynamically from video metadata
  let lastFrameTime = 0;
  let rafId = null;
  let generation = 0;          // invalidates stale callbacks after switching videos
  const broken = new WeakSet();

  // ---------- pick the largest active <video> element on the page
  function pickVideo() {
    let best = null;
    let bestArea = 0;
    for (const v of document.querySelectorAll("video")) {
      if (broken.has(v) || v.readyState < 2) continue;
      const r = v.getBoundingClientRect();
      const area = r.width * r.height * (v.paused ? 0.5 : 1);
      if (area > bestArea) {
        best = v;
        bestArea = area;
      }
    }
    return bestArea > 40000 ? best : null;
  }

  // ---------- canvas overlay over the video element
  function attach(v) {
    video = v;
    generation++;
    canvas = document.createElement("canvas");
    canvas.dataset.sonosStream = "1";
    Object.assign(canvas.style, {
      position: "absolute",
      pointerEvents: "none",
      background: "#000",
      objectFit: "contain",
      margin: "0",
      padding: "0",
      border: "0",
    });
    const z = getComputedStyle(v).zIndex;
    if (z && z !== "auto") canvas.style.zIndex = z;
    ctx = canvas.getContext("2d", { alpha: false });
    v.insertAdjacentElement("afterend", canvas);

    badge = document.createElement("div");
    Object.assign(badge.style, {
      position: "absolute",
      pointerEvents: "none",
      padding: "4px 10px",
      font: "600 14px/1.4 Segoe UI, Arial, sans-serif",
      color: "#fff",
      background: "rgba(0,0,0,.65)",
      borderRadius: "6px",
      opacity: "0",
      transition: "opacity .3s",
    });
    canvas.insertAdjacentElement("afterend", badge);

    position();
    const gen = generation;
    const onFrame = (now, meta) => {
      if (gen !== generation || !enabled) return;
      v.requestVideoFrameCallback(onFrame);
      capture(v, gen, (meta && meta.expectedDisplayTime) || now);
    };
    v.requestVideoFrameCallback(onFrame);
    rafId = requestAnimationFrame(render);
    showBadge();
  }

  function detach() {
    generation++;
    if (rafId) cancelAnimationFrame(rafId);
    rafId = null;
    for (const f of frames) f.bmp.close();
    frames = [];
    lastDrawn = null;
    lastFrameTime = 0;
    if (canvas) canvas.remove();
    if (badge) badge.remove();
    canvas = ctx = badge = video = null;
  }

  function position() {
    if (!video || !canvas) return;
    const s = canvas.style;
    const left = video.offsetLeft + "px";
    const top = video.offsetTop + "px";
    const w = video.offsetWidth + "px";
    const h = video.offsetHeight + "px";
    if (s.left !== left) s.left = left;
    if (s.top !== top) s.top = top;
    if (s.width !== w) s.width = w;
    if (s.height !== h) s.height = h;
    badge.style.left = video.offsetLeft + 12 + "px";
    badge.style.top = video.offsetTop + 12 + "px";
  }

  function showBadge() {
    if (!badge) return;
    badge.textContent = `Sonos: video −${(delayMs / 1000).toFixed(2)} s`;
    badge.style.opacity = "1";
    clearTimeout(badgeTimer);
    badgeTimer = setTimeout(() => badge && (badge.style.opacity = "0"), 2000);
  }

  // ---------- frame capture into the ring buffer
  function pickScale(w, h) {
    // frames to retain: target delay + 0.5 s safety margin
    const need = Math.ceil(((delayMs + 500) / frameInterval));
    const bytes = need * w * h * 4;
    const budget = MEMORY_BUDGET_MB * 1024 * 1024;
    let k = Math.min(1, MAX_WIDTH / w);
    for (const step of SCALE_STEPS) {
      if (step > k) continue;
      if (bytes * step * step <= budget) return step;
    }
    return SCALE_STEPS[SCALE_STEPS.length - 1];
  }

  function capture(v, gen, showAt) {
    const w = v.videoWidth;
    const h = v.videoHeight;
    if (!w || !h) return;
    if (lastFrameTime) {
      const d = showAt - lastFrameTime;
      if (d > 4 && d < 200) frameInterval = frameInterval * 0.9 + d * 0.1;
    }
    lastFrameTime = showAt;
    const k = pickScale(w, h);
    const opts = k === 1 ? undefined : {
      resizeWidth: Math.round(w * k),
      resizeHeight: Math.round(h * k),
      resizeQuality: "low",
    };
    createImageBitmap(v, opts)
      .then((bmp) => {
        if (gen !== generation || !enabled) {
          bmp.close();
          return;
        }
        // keep frames sorted by presentation timestamp
        let i = frames.length;
        while (i > 0 && frames[i - 1].t > showAt) i--;
        frames.splice(i, 0, { t: showAt, bmp });
        // safety cap: retain at most delay + 1 s of frames
        const keep = Math.ceil((delayMs + 1000) / frameInterval) + 10;
        while (frames.length > keep) {
          const f = frames.shift();
          if (f !== lastDrawn) f.bmp.close();
        }
      })
      .catch((e) => {
        // DRM-protected or cross-origin tainted video cannot be drawn; leave video untouched
        if (e && e.name === "SecurityError" && gen === generation) {
          broken.add(v);
          detach();
        }
      });
  }

  // ---------- render delayed frames
  function render(now) {
    rafId = requestAnimationFrame(render);
    if (!video || !canvas) return;
    position();
    // pick the latest frame whose delayed presentation time has arrived
    const target = (now || performance.now()) - delayMs + frameInterval / 2;
    let idx = -1;
    for (let i = 0; i < frames.length; i++) {
      if (frames[i].t <= target) idx = i;
      else break;
    }
    if (idx < 0) return; // buffer not filled to delayMs yet — keep previous frame
    const f = frames[idx];
    if (f !== lastDrawn) {
      const bmp = f.bmp;
      if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
        canvas.width = bmp.width;
        canvas.height = bmp.height;
      }
      ctx.drawImage(bmp, 0, 0);
      if (lastDrawn && lastDrawn !== f) lastDrawn.bmp.close();
      lastDrawn = f;
    }
    for (let i = 0; i < idx; i++) {
      if (frames[i] !== lastDrawn) frames[i].bmp.close();
    }
    frames.splice(0, idx);
  }

  // ---------- sync with the Sonos Stream desktop app
  async function poll() {
    let st = null;
    try {
      st = await chrome.runtime.sendMessage({ type: "sonos-state" });
    } catch (e) {
      st = null; // extension was reloaded; page recovers automatically on reload
    }
    const on = !!(st && st.playing && st.video_delay_enabled);
    if (st && typeof st.video_delay_ms === "number" && st.video_delay_ms !== delayMs) {
      delayMs = st.video_delay_ms;
      if (enabled) showBadge();
    }
    if (on !== enabled) {
      enabled = on;
      if (!on) detach();
    }
    if (enabled) {
      const v = pickVideo();
      if (v !== video) {
        detach();
        if (v) attach(v);
      }
    }
  }

  function tick() {
    // poll the desktop app only when a <video> element exists or delay is active
    if (document.querySelector("video") || enabled) poll();
  }
  setInterval(tick, 1000);
  tick();
})();
