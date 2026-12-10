const button = document.querySelector("#calibrate");
const status = document.querySelector("#status");
let requesting = false;
let startError = "";

function render(state) {
  const calibration = state?.calibration;
  const measuring = requesting || calibration?.status === "running";
  button.disabled = measuring || !state?.can_calibrate;
  if (measuring) {
    status.textContent = "Measuring three test tones through Sonos...";
  } else if (!state?.playing) {
    status.textContent = "Start Sonos Stream playback first.";
  } else if (!state.can_calibrate) {
    status.textContent = calibration
      ? "Choose a System audio source in Sonos Stream."
      : "Open the updated Sonos Stream desktop app.";
  } else if (startError) {
    status.textContent = startError;
  } else if (calibration?.status === "error") {
    status.textContent = calibration.message;
  } else if (calibration?.status === "done") {
    status.textContent = "Calibration complete. Measured delay: " + (calibration.delay_ms / 1000).toFixed(2) + " s.";
  } else {
    status.textContent = "Current delay: " + (state.video_delay_ms / 1000).toFixed(2) + " s.";
  }
}

async function refresh() {
  try {
    render(await chrome.runtime.sendMessage({ type: "sonos-state" }));
  } catch (e) {
    render(null);
  }
}

button.addEventListener("click", async () => {
  requesting = true;
  startError = "";
  render(null);
  try {
    const reply = await chrome.runtime.sendMessage({ type: "sonos-calibrate" });
    startError = reply?.message || "";
  } catch (e) {
    startError = "Could not reach Sonos Stream. Try again.";
  } finally {
    requesting = false;
  }
  await refresh();
});

async function poll() {
  await refresh();
  setTimeout(poll, 750);
}

poll();
