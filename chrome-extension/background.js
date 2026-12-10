// Polls the local Sonos Stream desktop app for video-delay state and latency settings.
const PORTS = [8765, 8766, 8767, 8768];
let goodPort = null;

async function getState() {
  const order = goodPort ? [goodPort, ...PORTS.filter((p) => p !== goodPort)] : PORTS;
  for (const port of order) {
    try {
      const r = await fetch(`http://127.0.0.1:${port}/api/state`, {
        cache: "no-store",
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

async function startCalibration() {
  const state = await getState();
  if (!state?.playing) return { message: "Start Sonos Stream playback first." };
  if (!state.can_calibrate) return { message: "Choose a System audio source in Sonos Stream." };
  const port = goodPort;
  try {
    const response = await fetch("http://127.0.0.1:" + port + "/api/calibrate", {
      method: "POST",
      headers: { "X-Sonos-Calibration": "1" },
      signal: AbortSignal.timeout(2000),
    });
    if (response.status === 202 || response.status === 409) return await response.json();
  } catch (e) {
    // The local app may have stopped while the popup was open.
  }
  return { message: "Could not start calibration. Check Sonos Stream and try again." };
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (msg && msg.type === "sonos-state") {
    getState().then(sendResponse);
    return true; // response is resolved asynchronously
  }
  if (msg?.type === "sonos-calibrate" && sender.url === chrome.runtime.getURL("popup.html")) {
    startCalibration().then(sendResponse);
    return true;
  }
});
