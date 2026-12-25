const $ = id => document.getElementById(id);
$("version").textContent = "v" + chrome.runtime.getManifest().version;

function render(state) {
  $("status").className = state ? "online" : "";
  $("status").textContent = !state ? "Disconnected" :
    !state.version ? "Update desktop app to 1.6.2" : "Connected";
  $("room").textContent = state?.room || "—";
  $("format").textContent = state?.format?.toUpperCase() || "—";

  const enabled = state?.playing && state.video_delay_enabled && state.video_delay_ms > 0;
  const active = enabled && state.mode === "rendering";
  $("delay").textContent = active ? state.video_delay_ms + " ms" : "—";
  $("draw").textContent = active && Number.isFinite(state.drawMs) ? state.drawMs + " ms" : "—";
  const modes = {
    rendering: state?.size ? "Active · " + state.size : "Active",
    buffering: "Buffering",
    unsupported: "Capture unavailable",
    idle: "No active video",
  };
  $("video").textContent = enabled ? modes[state.mode] || "Waiting" : "Off";
}

async function poll() {
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    render(await chrome.runtime.sendMessage({type: "sonos-state", tabId: tab?.id}));
  } catch {
    render(null);
  }
  setTimeout(poll, 750);
}
poll();
