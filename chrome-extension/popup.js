const $ = id => document.getElementById(id);
const button = $("calibrate");
$("version").textContent = "v" + chrome.runtime.getManifest().version;
let currentJob = null;
let requestPending = false;
let revision = 0;
let error = "";
let context = "";

function render(state) {
  const key = [state?.session, state?.format, state?.room, state?.calibration?.job_id].join("/");
  if (key !== context) error = "";
  context = key;
  const job = state?.calibration;
  currentJob = job?.status === "running" ? job.job_id : null;
  button.textContent = currentJob ? "Cancel measurement" : "Measure delay";
  button.disabled = requestPending || !state?.version || (!currentJob && !state.can_calibrate);
  $("help").hidden = !state?.can_calibrate;
  $("room").textContent = state?.room ? state.room + " · " + state.format.toUpperCase() : "";
  let video = "Original video";
  if (state?.playing && state.video_delay_enabled && state.video_delay_ms > 0) {
    const labels = {
      rendering: "Video delayed · " + state.video_delay_ms + " ms",
      buffering: "Buffering video",
      unsupported: "Video capture unavailable",
      idle: "No active video reported",
    };
    video = labels[state.mode] || video;
  }
  $("video").textContent = video;
  let detail = "Start playback in Sonos Stream.";
  if (state && !state.version) detail = "Update the desktop app to 1.5.";
  else if (currentJob) detail = job.phase + " · Windows microphone";
  else if (state && !state.playing) detail = "Waiting for audio to reach Sonos.";
  else if (state) {
    detail = "Setting " + state.video_delay_ms + " ms";
    if (state.base_ms != null) {
      detail += " · Measured " + state.base_ms + " ms · Adjustment " +
        (state.offset_ms >= 0 ? "+" : "") + state.offset_ms + " ms";
    }
    if (!state.loopback) detail += " · Choose System audio to measure.";
    if (job?.status === "error") detail += " · " + job.message;
  }
  $("status").textContent = error || detail;
}

async function refresh() {
  const ticket = ++revision;
  try {
    const [tab] = await chrome.tabs.query({active: true, currentWindow: true});
    const state = await chrome.runtime.sendMessage({type: "sonos-state", tabId: tab?.id});
    if (ticket === revision) render(state);
  } catch {
    if (ticket === revision) render(null);
  }
}

button.addEventListener("click", async () => {
  requestPending = button.disabled = true;
  try {
    const result = await chrome.runtime.sendMessage({type: "sonos-calibrate", cancelId: currentJob});
    error = result?.message || "";
  } catch {
    error = "Could not reach Sonos Stream.";
  } finally {
    requestPending = false;
    await refresh();
  }
});

async function poll() {
  await refresh();
  setTimeout(poll, 750);
}
poll();
