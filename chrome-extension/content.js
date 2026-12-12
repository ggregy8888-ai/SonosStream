// Delays the video picture on web pages so lip-sync matches Sonos Wi-Fi audio.
// Audio stays untouched (routed by Windows and streamed by Sonos Stream).
// A transparent overlay canvas displays video frames captured N ms earlier.
(() => {
  if (window.__sonosStreamDelay) return;
  window.__sonosStreamDelay = true;

  // Capture EVERY video frame at its native cadence (30/60 fps) and render it
  // exactly delayMs after the browser's scheduled presentation timestamp.
  const MAX_WIDTH = 1920;
  const MEMORY_BUDGET_BYTES = 128 * 1024 * 1024;
  const MAX_PENDING_CAPTURES = 4;
  const RETENTION_MARGIN_MS = 500;

  let enabled = false;
  let delayMs = 2000;
  let video = null;
  let canvas = null;
  let ctx = null;
  let badge = null;
  let badgeTimer = null;
  const frames = [];           // [{t, bmp, bytes}], ordered by display time
  let bufferedBytes = 0;
  let pendingBytes = 0;
  let pendingCaptures = 0;
  let lastDrawnTime = -Infinity;
  let frameInterval = 1000 / 30;  // estimated frame duration, refined dynamically from video metadata
  let lastFrameTime = 0;
  let rafId = null;
  let videoFrameId = null;
  let generation = 0;          // invalidates stale callbacks after switching videos
  const broken = new WeakSet();
  let sequence = 0;
  let session = "";
  let score = 0;
  let unsupported = false;
  let failures = 0;
  let pendingPoll = false;
  let pollStarted = 0;
  let lastConfirmation = 0;
  let appliedDelay = 0;

  // ---------- pick the largest active <video> element on the page
  function pickVideo() {
    let best = null;
    let bestArea = 0;
    unsupported = false;
    for (const v of document.querySelectorAll("video")) {
      if (broken.has(v) || v.mediaKeys || !v.requestVideoFrameCallback) {
        unsupported = true;
        continue;
      }
      if (v.readyState < 2 || v.seeking) continue;
      const r = v.getBoundingClientRect();
      const width = Math.min(r.right ?? r.width, window.innerWidth ?? r.width) - Math.max(0, r.left ?? 0);
      const height = Math.min(r.bottom ?? r.height, window.innerHeight ?? r.height) - Math.max(0, r.top ?? 0);
      if (width <= 0 || height <= 0) continue;
      const style = getComputedStyle(v);
      if (style.visibility === "hidden" || style.opacity === "0") continue;
      const area = width * height * (v.paused ? 0.5 : 1);
      if (area > bestArea) {
        best = v;
        bestArea = area;
      }
    }
    score = bestArea > 40000 ? bestArea : 0;
    return score ? best : null;
  }

  // ---------- canvas overlay over the video element
  function resetVideo() {
    detach();
    tick();
  }

  function attach(v) {
    v.addEventListener("seeking", resetVideo);
    v.addEventListener("emptied", resetVideo);
    v.addEventListener("loadstart", resetVideo);
    failures = 0;
    video = v;
    generation++;
    canvas = document.createElement("canvas");
    canvas.dataset.sonosStream = "1";
    Object.assign(canvas.style, {
      position: "absolute",
      pointerEvents: "none",
      background: "#000",
      visibility: "hidden",
      objectFit: "contain",
      margin: "0",
      padding: "0",
      border: "0",
    });
    const z = getComputedStyle(v).zIndex;
    canvas.style.zIndex = z && z !== "auto" ? z : "0";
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
    badge.style.zIndex = canvas.style.zIndex;
    canvas.insertAdjacentElement("afterend", badge);

    syncFullscreen();
    const gen = generation;
    const onFrame = (now, meta) => {
      if (gen !== generation || !enabled) return;
      videoFrameId = v.requestVideoFrameCallback(onFrame);
      capture(v, gen, (meta && meta.expectedDisplayTime) || now);
    };
    videoFrameId = v.requestVideoFrameCallback(onFrame);
    rafId = requestAnimationFrame(render);
    showBadge();
  }

  function detach() {
    generation++;
    if (video) {
      video.removeEventListener("seeking", resetVideo);
      video.removeEventListener("emptied", resetVideo);
      video.removeEventListener("loadstart", resetVideo);
    }
    clearTimeout(badgeTimer);
    if (rafId !== null) cancelAnimationFrame(rafId);
    if (videoFrameId !== null) video.cancelVideoFrameCallback(videoFrameId);
    rafId = videoFrameId = null;
    discardFrames(frames.length);
    lastDrawnTime = -Infinity;
    appliedDelay = 0;
    lastFrameTime = 0;
    frameInterval = 1000 / 30;
    if (canvas) canvas.remove();
    if (badge) badge.remove();
    canvas = ctx = badge = video = null;
  }

  function syncFullscreen() {
    if (!video || !canvas || !canvas.showPopover) return;
    if (document.fullscreenElement === video) {
      // A sibling normally sits behind a native fullscreen <video>.
      canvas.popover = "manual";
      canvas.style.position = "fixed";
      canvas.style.inset = "auto";
      if (!canvas.matches(":popover-open")) canvas.showPopover();
    } else if (canvas.popover) {
      if (canvas.matches(":popover-open")) canvas.hidePopover();
      canvas.removeAttribute("popover");
      canvas.style.position = "absolute";
      canvas.style.inset = "";
    }
    position();
  }

  function position() {
    if (!video || !canvas) return;
    const s = canvas.style;
    const rect = canvas.popover ? video.getBoundingClientRect() : null;
    const left = (rect ? rect.left : video.offsetLeft) + "px";
    const top = (rect ? rect.top : video.offsetTop) + "px";
    const w = (rect ? rect.width : video.offsetWidth) + "px";
    const h = (rect ? rect.height : video.offsetHeight) + "px";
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
  function discardFrames(count) {
    for (const { bmp, bytes } of frames.splice(0, count)) {
      bmp.close();
      bufferedBytes -= bytes;
    }
  }

  function captureSize(w, h) {
    const slots = Math.ceil((delayMs + RETENTION_MARGIN_MS) / frameInterval)
      + MAX_PENDING_CAPTURES + 2;
    const scale = Math.min(1, MAX_WIDTH / w, Math.sqrt(MEMORY_BUDGET_BYTES / (slots * w * h * 4)));
    return {
      width: Math.max(1, Math.floor(w * scale)),
      height: Math.max(1, Math.floor(h * scale)),
    };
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
    const oldestTime = showAt - delayMs - RETENTION_MARGIN_MS;
    const keepFrom = frames.findIndex((frame) => frame.t >= oldestTime);
    discardFrames(keepFrom === -1 ? frames.length : keepFrom);
    if (pendingCaptures >= MAX_PENDING_CAPTURES) return;

    const { width, height } = captureSize(w, h);
    const bytes = width * height * 4;
    if (bufferedBytes + pendingBytes + bytes > MEMORY_BUDGET_BYTES) return;

    pendingCaptures++;
    pendingBytes += bytes;
    const opts = width === w && height === h ? {} : {
      resizeWidth: width,
      resizeHeight: height,
      resizeQuality: "low",
    };
    createImageBitmap(v, opts)
      .then((bmp) => {
        if (gen !== generation || !enabled || showAt <= lastDrawnTime) {
          bmp.close();
          return;
        }
        // The pending reservation stays charged until finally runs.
        failures = 0;
        const actualBytes = bmp.width * bmp.height * 4;
        if (bufferedBytes + pendingBytes - bytes + actualBytes > MEMORY_BUDGET_BYTES) {
          bmp.close();
          return;
        }
        let i = frames.length;
        while (i > 0 && frames[i - 1].t > showAt) i--;
        frames.splice(i, 0, { t: showAt, bmp, bytes: actualBytes });
        bufferedBytes += actualBytes;
      })
      .catch((e) => {
        if (gen === generation && (e?.name === "SecurityError" || ++failures >= 3)) {
          broken.add(v);
          detach();
        }
      })
      .finally(() => {
        pendingCaptures--;
        pendingBytes -= bytes;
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
    if (idx < 0) return;
    const { t, bmp } = frames[idx];
    if (canvas.width !== bmp.width || canvas.height !== bmp.height) {
      canvas.width = bmp.width;
      canvas.height = bmp.height;
    }
    try {
      ctx.drawImage(bmp, 0, 0);
    } catch {
      broken.add(video);
      detach();
      return;
    }
    if (canvas.style.visibility === "hidden") canvas.style.visibility = "visible";
    appliedDelay = delayMs;
    lastDrawnTime = t;
    discardFrames(idx + 1);
  }

  // ---------- sync with the Sonos Stream desktop app
  async function poll() {
    const ticket = ++sequence;
    const candidate = pickVideo();
    if (canvas?.isConnected === false) detach();
    const drawn = canvas && video === candidate && appliedDelay === delayMs && lastDrawnTime !== -Infinity;
    const mode = drawn ? "rendering" : video ? "buffering" : unsupported && !candidate ? "unsupported" : "idle";
    pendingPoll = true;
    pollStarted = performance.now();
    let st;
    try {
      st = await chrome.runtime.sendMessage({type: "sonos-state", score, mode, appliedMs: drawn ? appliedDelay : 0,
        size: drawn ? canvas.width + "x" + canvas.height : ""});
    } catch {
      st = null;
    }
    if (ticket !== sequence) return;
    pendingPoll = false;
    if (document.hidden) return;
    const next = Math.min(5000, Math.max(0, st?.video_delay_ms || 0));
    const key = st?.session + "/" + st?.generation;
    enabled = !!(st?.playing && st.video_delay_enabled && st.selected !== false && next > 0);
    if (!enabled || key !== session || video !== candidate) {
      if (video) detach();
      session = key;
    }
    // Keep the frame history while tuning. A longer delay holds the last
    // picture until the buffer catches up. A shorter one skips ahead.
    if (delayMs !== next) {
      delayMs = next;
      if (video) showBadge();
    }
    if (enabled) {
      lastConfirmation = performance.now();
      if (!video && candidate?.isConnected && !candidate.seeking) {
        try {
          attach(candidate);
        } catch {
          broken.add(candidate);
          detach();
        }
      }
    }
  }

  function tick() {
    if (document.hidden) return;
    const now = performance.now();
    if ((video && now - lastConfirmation >= 2400) || (pendingPoll && now - pollStarted >= 2400)) {
      sequence++;
      pendingPoll = enabled = false;
      detach();
    }
    if (!pendingPoll && (enabled || document.querySelector("video"))) poll();
  }
  document.addEventListener("fullscreenchange", syncFullscreen);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      sequence++;
      pendingPoll = enabled = false;
      detach();
    } else {
      tick();
    }
  });
  setInterval(tick, 1000);
  tick();
})();
