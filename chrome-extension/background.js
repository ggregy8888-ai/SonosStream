// Polls the local Sonos Stream Fixed 1.6.1 desktop app for video-delay state and latency settings.
const PORTS = [8785, 8786, 8787, 8788];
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
    frames.set(frameId, {at: Date.now(), score: msg.score, appliedMs: msg.appliedMs, drawMs: msg.drawMs, mode: msg.mode, size: msg.size});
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
      if (data && data.app === "SonosStreamFixed160") {
        goodPort = port;
        return data;
      }
    } catch (e) {
      // Desktop app is stopped or listening on another port — try the next candidate
    }
  }
  return null;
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
      const changing = current?.mode === "rendering" && current.appliedMs !== state.video_delay_ms;
      sendResponse({...state, selected: !sender.tab || current?.id === frameId,
        drawMs: current?.drawMs, mode: changing ? "buffering" : current?.mode || "idle", size: current?.size || ""});
    });
    return true;
  }
});
