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

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg && msg.type === "sonos-state") {
    getState().then(sendResponse);
    return true; // response is resolved asynchronously
  }
});
