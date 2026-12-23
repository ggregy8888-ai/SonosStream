// Delays the video picture on web pages so lip-sync matches Sonos Wi-Fi audio.
// Audio stays untouched (routed by Windows and streamed by Sonos Stream Fixed 1.6.1).
// A transparent overlay canvas displays video frames captured N ms earlier.
(() => {
  if (window.__sonosStreamDelay) return;
  window.__sonosStreamDelay = true;

  // Capture every video frame at its native cadence, including low/VFR video,
  // and render it after the browser's scheduled presentation timestamp plus delayMs.
  const MAX_WIDTH = 1920;
  const MEMORY_BUDGET_BYTES = 128 * 1024 * 1024;
  const MAX_PENDING_CAPTURES = 4;
  const RETENTION_MARGIN_MS = 500;
  const FRAME_INTERVAL_SAMPLES = 5;
  const MAX_FRAME_INTERVAL_MS = 2000;
  const OVERLAY_RELEASE_MARGIN_MS = 250;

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
  let frameInterval = 1000 / 30;  // median of recent frame durations, refined dynamically
  const frameIntervals = [];
  let lastFrameTime = null;
  let lastCaptureAt = 0;
  let releaseTimer = null;
  let releaseDue = Infinity;
  let overlayReleased = false;
  let rafId = null;
  let videoFrameId = null;
  let generation = 0;          // invalidates stale callbacks after switching videos
  let captureEpoch = 0;        // invalidates pending bitmaps across overlay releases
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
  let drawDelay = null;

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
    v.addEventListener("pause", onPlaybackInterrupt);
    v.addEventListener("stalled", onPlaybackInterrupt);
    v.addEventListener("ended", onPlaybackInterrupt);
    v.addEventListener("playing", onPlaybackResume);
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
      if (v.paused || v.ended) {
        scheduleRelease(v);
        return;
      }
      capture(v, gen, meta?.expectedDisplayTime ?? now);
    };
    videoFrameId = v.requestVideoFrameCallback(onFrame);
    rafId = requestAnimationFrame(render);
    showBadge();
  }

  function detach() {
    generation++;
    captureEpoch++;
    if (video) {
      video.removeEventListener("seeking", resetVideo);
      video.removeEventListener("emptied", resetVideo);
      video.removeEventListener("loadstart", resetVideo);
      video.removeEventListener("pause", onPlaybackInterrupt);
      video.removeEventListener("stalled", onPlaybackInterrupt);
      video.removeEventListener("ended", onPlaybackInterrupt);
      video.removeEventListener("playing", onPlaybackResume);
    }
    clearTimeout(badgeTimer);
    clearRelease();
    if (rafId !== null) cancelAnimationFrame(rafId);
    if (videoFrameId !== null) video.cancelVideoFrameCallback(videoFrameId);
    rafId = videoFrameId = null;
    discardFrames(frames.length);
    lastDrawnTime = -Infinity;
    appliedDelay = 0;
    drawDelay = null;
    lastFrameTime = null;
    lastCaptureAt = 0;
    frameIntervals.length = 0;
    frameInterval = 1000 / 30;
    overlayReleased = false;
    if (canvas) canvas.remove();
    if (badge) badge.remove();
    canvas = ctx = badge = video = null;
  }

  function clearRelease() {
    if (releaseTimer !== null) clearTimeout(releaseTimer);
    releaseTimer = null;
    releaseDue = Infinity;
  }

  function releaseOverlay() {
    if (!video || !canvas) return;
    clearRelease();
    overlayReleased = true;
    captureEpoch++;
    canvas.style.visibility = "hidden";
    appliedDelay = 0;
    drawDelay = null;
    lastDrawnTime = -Infinity;
    lastFrameTime = null;
    lastCaptureAt = 0;
    discardFrames(frames.length);
  }

  function scheduleRelease(v) {
    if (!v || v !== video || !canvas || releaseTimer !== null || overlayReleased) return;
    const now = performance.now();
    const capturedAt = lastCaptureAt;
    const hold = capturedAt ? Math.max(0,
      capturedAt + delayMs + Math.max(OVERLAY_RELEASE_MARGIN_MS, frameInterval) + OVERLAY_RELEASE_MARGIN_MS - now
    ) : 0;
    releaseDue = now + hold;
    releaseTimer = setTimeout(() => {
      releaseTimer = null;
      if (video === v && lastCaptureAt === capturedAt) releaseOverlay();
    }, hold);
  }

  function onPlaybackInterrupt() {
    if (video) scheduleRelease(video);
  }

  function onPlaybackResume() {
    if (!video) return;
    clearRelease();
    overlayReleased = false;
    lastConfirmation = performance.now();
  }

  function overlayFresh(now) {
    if (!video || !canvas || overlayReleased) return false;
    if (releaseDue !== Infinity && now >= releaseDue) {
      releaseOverlay();
      return false;
    }
    if ((video.paused || video.ended) && releaseTimer === null) scheduleRelease(video);
    const staleAfter = delayMs + Math.max(1000, frameInterval * 3) + RETENTION_MARGIN_MS;
    if (lastCaptureAt && now - lastCaptureAt > staleAfter) {
      releaseOverlay();
      return false;
    }
    return lastDrawnTime !== -Infinity;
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
    badge.textContent = `Sonos Stream Fixed 1.6.1: video −${(delayMs / 1000).toFixed(2)} s`;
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
    if (v.paused || v.ended) {
      scheduleRelease(v);
      return;
    }
    clearRelease();
    overlayReleased = false;
    lastCaptureAt = performance.now();
    if (lastFrameTime !== null) {
      const d = showAt - lastFrameTime;
      if (d > 4 && d <= MAX_FRAME_INTERVAL_MS) {
        frameIntervals.push(d);
        if (frameIntervals.length > FRAME_INTERVAL_SAMPLES) frameIntervals.shift();
        const sorted = [...frameIntervals].sort((a, b) => a - b);
        // The lower median rejects a single VFR outlier; two consistent low-FPS
        // samples replace the initial 30 fps estimate without a slow EWMA tail.
        if (sorted.length > 1) frameInterval = sorted[Math.floor((sorted.length - 1) / 2)];
      }
    }
    lastFrameTime = showAt;
    const oldestTime = showAt - delayMs - RETENTION_MARGIN_MS;
    const keepFrom = frames.findIndex((frame) => frame.t >= oldestTime);
    discardFrames(keepFrom === -1 ? frames.length : keepFrom);
    if (pendingCaptures >= MAX_PENDING_CAPTURES) return;

    const { width, height } = captureSize(w, h);
    const bytes = width * height * 4;
    if (bufferedBytes + pendingBytes + bytes > MEMORY_BUDGET_BYTES) return;

    const epoch = captureEpoch;
    pendingCaptures++;
    pendingBytes += bytes;
    const opts = width === w && height === h ? {} : {
      resizeWidth: width,
      resizeHeight: height,
      resizeQuality: "low",
    };
    createImageBitmap(v, opts)
      .then((bmp) => {
        if (epoch !== captureEpoch || gen !== generation || !enabled || overlayReleased || v.paused || v.ended || showAt <= lastDrawnTime) {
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
    const timestamp = now || performance.now();
    position();
    overlayFresh(timestamp);
    if (overlayReleased) return;
    // pick the latest frame whose delayed presentation time has arrived
    // expectedDisplayTime is already a presentation timestamp. Adding half
    // the source frame interval can display a 1 fps frame 500 ms early.
    const target = timestamp - delayMs;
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
    drawDelay = Math.round(timestamp - t);
    lastDrawnTime = t;
    discardFrames(idx + 1);
  }

  // ---------- sync with the Sonos Stream Fixed 1.6.1 desktop app
  async function poll() {
    const ticket = ++sequence;
    const candidate = pickVideo();
    if (canvas?.isConnected === false) detach();
    const drawn = canvas && video === candidate && appliedDelay === delayMs && overlayFresh(performance.now());
    const mode = drawn ? "rendering" : video ? (overlayReleased ? "idle" : "buffering") : unsupported && !candidate ? "unsupported" : "idle";
    pendingPoll = true;
    pollStarted = performance.now();
    let st;
    try {
      st = await chrome.runtime.sendMessage({type: "sonos-state", score, mode, appliedMs: drawn ? appliedDelay : 0,
        drawMs: drawn ? drawDelay : null, size: drawn ? canvas.width + "x" + canvas.height : ""});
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
