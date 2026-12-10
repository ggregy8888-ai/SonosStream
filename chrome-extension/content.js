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
      visibility: "hidden",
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
    if (rafId !== null) cancelAnimationFrame(rafId);
    if (videoFrameId !== null) video.cancelVideoFrameCallback(videoFrameId);
    rafId = videoFrameId = null;
    discardFrames(frames.length);
    lastDrawnTime = -Infinity;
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
        if (e && e.name === "SecurityError" && gen === generation) {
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
    ctx.drawImage(bmp, 0, 0);
    if (canvas.style.visibility === "hidden") canvas.style.visibility = "visible";
    lastDrawnTime = t;
    discardFrames(idx + 1);
  }

  // ---------- sync with the Sonos Stream desktop app
  async function poll() {
    let st = null;
    try {
      st = await chrome.runtime.sendMessage({ type: "sonos-state" });
    } catch (e) {
      st = null; // extension was reloaded; page recovers automatically on reload
    }
    if (document.hidden) return;
    const on = !!(st && st.playing && st.video_delay_enabled);
    if (st && Number.isFinite(st.video_delay_ms)) {
      const nextDelay = Math.max(0, Math.min(5000, st.video_delay_ms));
      if (nextDelay !== delayMs) {
        delayMs = nextDelay;
        if (enabled) showBadge();
      }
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
    if (!document.hidden && (enabled || document.querySelector("video"))) poll();
  }
  document.addEventListener("fullscreenchange", syncFullscreen);
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      enabled = false;
      detach();
    } else {
      tick();
    }
  });
  setInterval(tick, 1000);
  tick();
})();
