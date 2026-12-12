// Polls the local Sonos Stream desktop app for video-delay state and latency settings.
const PORTS = [8765, 8766, 8767, 8768];
let goodPort = null;

const tabs = new Map();
let inFlight = null;
let lastReport = { mode: "idle", size: "" };

function expireFrames() {
  const now = Date.now();
  for (const [id, frames] of tabs) {
    for (const [key, frame] of frames) {
      if (now - frame.at > 2300) frames.delete(key);
    }
    if (!frames.size) tabs.delete(id);
  }
}

function chooseFrame(tabId, frameId, msg) {
  const frames = tabs.get(tabId) || new Map();
  if (msg) {
    frames.set(frameId, {at: Date.now(), score: msg.score, mode: msg.mode, size: msg.size});
    tabs.set(tabId, frames);
  }
  let winner;
  for (const [id, frame] of frames) {
    if (!winner || frame.score > winner.score) winner = {...frame, id};
  }
  return winner;
}

function getState() {
  if (!inFlight) inFlight = readState().finally(() => { inFlight = null; });
  return inFlight;
}

async function readState() {
  const order = goodPort ? [goodPort, ...PORTS.filter((p) => p !== goodPort)] : PORTS;
  for (const port of order) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/api/state`, {
        cache: "no-store",
        headers: {"X-Sonos-Video": lastReport.mode, "X-Sonos-Size": lastReport.size || ""},
        signal: AbortSignal.timeout(400),
      });
      if (!r.ok) continue;
      const data = await r.json();
      if (data && data.app === "SonosStream") {
        goodPort = port;
        return data;
      }
    } catch (e) {
      // Desktop app is stopped or listening on another port — try the next candidate
    }
  }
  return null;
}

async function startCalibration(cancelId) {
  const state = await getState();
  if (!cancelId && !state?.playing) return { message: "Start Sonos Stream playback first." };
  if (!state?.version) return {message: "Update Sonos Stream to 1.5."};
  if (!cancelId && !state.can_calibrate) return {message: "Wait for system audio to reach Sonos."};
  const port = goodPort;
  try {
    const response = await fetch("http://127.0.0.1:" + port + "/api/calibrate", {
      method: "POST",
      headers: {
        "X-Sonos-Calibration": "1",
        "X-Sonos-Action": cancelId ? "cancel" : "start",
        "X-Sonos-Job": cancelId || "",
      },
      signal: AbortSignal.timeout(2000),
    });
    if (response.status === 202 || response.status === 409) return await response.json();
  } catch (e) {
    // The local app may have stopped while the popup was open.
  }
  return { message: "Could not start calibration. Check Sonos Stream and try again." };
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg?.type === "sonos-state") {
    const tabId = sender.tab?.id ?? msg.tabId;
    const frameId = sender.frameId;
    expireFrames();
    const winner = chooseFrame(tabId, frameId, sender.tab && msg.mode ? msg : null);
    lastReport = winner || {mode: "idle", size: ""};
    for (const id of tabs.keys()) {
      const active = chooseFrame(id);
      if (active?.mode === "rendering") {
        lastReport = active;
        break;
      }
    }
    getState().then(state => {
      if (!state) return sendResponse(null);
      const current = chooseFrame(tabId);
      sendResponse({...state, selected: !sender.tab || current?.id === frameId,
        mode: current?.mode || "idle", size: current?.size || ""});
    });
    return true;
  }
  if (msg?.type === "sonos-calibrate" && sender.url === chrome.runtime.getURL("popup.html")) {
    startCalibration(msg.cancelId).then(sendResponse);
    return true;
  }
});
