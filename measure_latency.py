"""Measure Sonos Stream Fixed 1.6.2 latency without changing the saved Chrome delay.

The running desktop app injects probes into its stream and records the Windows microphone.
Usage: py -3 measure_latency.py (also appends results to latency_result.txt)
"""
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import numpy as np
from scipy import signal

HERE = os.path.dirname(os.path.abspath(__file__))
RATE = 48000
SWEEP_S = 0.15


def sweep(rate=RATE, *, start_hz=500.0, end_hz=4000.0):
    t = np.arange(int(rate * SWEEP_S)) / rate
    k = np.log(end_hz / start_hz) / SWEEP_S
    s = np.sin(2 * np.pi * start_hz * np.expm1(k * t) / k)
    return (s * np.hanning(len(s))).astype(np.float32)


def detect(mic, template, expected_times, *, rate=RATE, min_delay=0.0, max_delay=6.8):
    """Find the first strong correlation peak after each probe transmission."""
    mono = mic.mean(axis=1) if mic.ndim == 2 else mic
    if len(mono) < len(template):
        return [(None, 0.0) for _ in expected_times]
    corr = np.abs(signal.correlate(mono, template, mode="valid", method="fft"))
    noise = np.median(corr) + 1e-9
    # Relative peak height alone can accept spectral leakage from the wrong chirp.
    energy = np.empty(len(mono) + 1, dtype=np.float64)
    energy[0] = 0.0
    np.cumsum(np.square(mono, dtype=np.float64), out=energy[1:])
    window_energy = np.maximum(0.0, energy[len(template):] - energy[:-len(template)])
    norm = np.sqrt(window_energy) * np.linalg.norm(template)
    results = []
    for t0 in expected_times:
        a = max(0, int((t0 + min_delay) * rate))
        b = min(len(corr), int((t0 + max_delay) * rate))
        if b <= a:
            results.append((None, 0.0))
            continue
        seg = corr[a:b]
        thr = max(seg.max() * 0.5, noise * 8)
        above_threshold = (seg > thr) & (seg > 0.20 * norm[a:b]) & (norm[a:b] > 1e-8)
        if not above_threshold.any():
            results.append((None, 0.0))
            continue
        idx = int(np.argmax(above_threshold))
        # refine: peak inside the 20 ms window following threshold crossing
        win = seg[idx: idx + int(0.02 * rate)]
        idx += int(np.argmax(win))
        snr = float(seg[idx] / noise)
        results.append(((a + idx) / rate - t0, snr))
    return results


def read_json(url_or_request):
    with urlopen(url_or_request, timeout=1.5) as response:
        return json.load(response)


def measure_via_app():
    from latency_calibration import VIDEO_API_PORTS

    for port in VIDEO_API_PORTS:
        base_url = f"http://127.0.0.1:{port}"
        try:
            state = read_json(base_url + "/api/state")
        except (URLError, OSError, ValueError):
            continue
        if isinstance(state, dict) and state.get("app") == "SonosStreamFixed160" and state.get("playing"):
            break
    else:
        raise RuntimeError("Start Sonos Stream Fixed 1.6.2 playback before measuring.")

    print("Measuring through Sonos. Keep other audio paused...", flush=True)
    request = Request(
        base_url + "/api/calibrate?apply=0",
        method="POST",
        headers={"X-Sonos-Calibration": "1"},
    )
    try:
        job_id = read_json(request).get("job_id")
    except HTTPError as exc:
        if exc.code == 409:
            reply = json.load(exc)
            raise RuntimeError(reply["message"]) from exc
        raise

    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        time.sleep(0.5)
        state = read_json(base_url + "/api/state")
        result = state["calibration"]
        if job_id and result.get("job_id") != job_id:
            raise RuntimeError("The measurement session changed.")
        if result["status"] == "done":
            return result["delay_ms"]
        if result["status"] == "error":
            raise RuntimeError(result["message"])
    raise RuntimeError("Timed out waiting for the microphone measurement.")


def main():
    try:
        delay_ms = measure_via_app()
    except (RuntimeError, URLError, OSError, ValueError, KeyError) as exc:
        print(f"Could not measure latency: {exc}")
        return 1
    text = f"Sonos latency: {delay_ms / 1000:.3f} s"
    with open(os.path.join(HERE, "latency_result.txt"), "a", encoding="utf-8") as log:
        log.write(time.strftime("=== %Y-%m-%d %H:%M:%S\n") + text + "\n\n")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
