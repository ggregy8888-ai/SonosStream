"""Measure full end-to-end latency: PC -> Sonos Stream -> Wi-Fi -> Sonos -> microphone.

Plays three short sweeps (500-4000 Hz) into the same playback device that Sonos Stream
captures from, records simultaneously from the microphone, and measures the acoustic delay.
Before running: start Sonos Stream playback, pause other audio, and place the mic near the speaker.
Usage: py -3 measure_latency.py   (also appends results to latency_result.txt)
"""
import json
import os
import sys
import threading
import time
import warnings

import numpy as np

warnings.filterwarnings("ignore")
HERE = os.path.dirname(os.path.abspath(__file__))
RATE = 48000
BEEP_AT = [1.0, 8.0, 15.0]      # probe timestamps in seconds (7 s spacing handles up to ~6.5 s delay)
TOTAL = 22.5                    # microphone recording duration in seconds
SWEEP_S = 0.15


def sweep():
    t = np.arange(int(RATE * SWEEP_S)) / RATE
    f0, f1 = 500.0, 4000.0
    k = np.log(f1 / f0) / SWEEP_S
    s = np.sin(2 * np.pi * f0 * (np.exp(k * t) - 1) / k)
    return (s * np.hanning(len(s))).astype(np.float32)


def find_source_speaker():
    """Return the playback device corresponding to Sonos Stream's selected source, or the default speaker."""
    import soundcard as sc

    label = ""
    try:
        path = os.path.join(os.environ.get("APPDATA", ""), "SonosStream", "settings.json")
        label = json.load(open(path, encoding="utf-8")).get("source_label", "")
    except Exception:
        pass
    speakers = sc.all_speakers()
    for spk in speakers:
        if spk.name and spk.name in label:
            return spk, "from Sonos Stream settings"
    for spk in speakers:
        if "voicemeeter aux input" in spk.name.lower():
            return spk, "Voicemeeter AUX Input"
    return sc.default_speaker(), "default output device"


def detect(mic, template, expected_times):
    """Find the first strong correlation peak after each probe transmission."""
    mono = mic.mean(axis=1) if mic.ndim == 2 else mic
    corr = np.abs(np.correlate(mono, template, mode="valid"))
    noise = np.median(corr) + 1e-9
    results = []
    for t0 in expected_times:
        a = int(t0 * RATE)
        b = min(len(corr), a + int(6.8 * RATE))
        if b <= a:
            results.append((None, 0.0))
            continue
        seg = corr[a:b]
        thr = max(seg.max() * 0.5, noise * 8)
        above_threshold = seg > thr
        if not above_threshold.any():
            results.append((None, 0.0))
            continue
        idx = int(np.argmax(above_threshold))
        # refine: peak inside the 20 ms window following threshold crossing
        win = seg[idx: idx + int(0.02 * RATE)]
        idx += int(np.argmax(win))
        snr = float(seg[idx] / noise)
        results.append(((a + idx) / RATE - t0, snr))
    return results


def main():
    import soundcard as sc

    tmpl = sweep()
    out = np.zeros((int(RATE * (BEEP_AT[-1] + 1.0)), 2), dtype=np.float32)
    for t0 in BEEP_AT:
        i = int(t0 * RATE)
        out[i:i + len(tmpl), 0] += tmpl * 0.5
        out[i:i + len(tmpl), 1] += tmpl * 0.5

    speaker, how = find_source_speaker()
    mic_dev = sc.default_microphone()
    lines = [f"Outputting to: {speaker.name} ({how})", f"Microphone: {mic_dev.name}"]
    print("\n".join(lines))
    print("Measuring for ~23 s, please stay quiet...")

    rec = {}
    started = threading.Event()

    def record():
        with mic_dev.recorder(samplerate=RATE, channels=1, blocksize=1024) as r:
            r.record(numframes=1024)                  # warm-up
            rec["t0"] = time.perf_counter()
            started.set()
            rec["data"] = r.record(numframes=int(RATE * TOTAL))

    th = threading.Thread(target=record, daemon=True)
    th.start()
    started.wait(5)
    with speaker.player(samplerate=RATE, channels=2, blocksize=1024) as p:
        t_play = time.perf_counter()
        p.play(out)
    th.join(TOTAL + 5)

    offset = t_play - rec["t0"]                       # mic recording started earlier by offset
    mic = rec["data"]
    res = detect(mic, tmpl, [t + offset for t in BEEP_AT])
    good = [d for d, snr in res if d is not None and snr >= 6]
    for n, (d, snr) in enumerate(res, 1):
        lines.append(f"Beep {n}: " + (f"{d:.2f} s (SNR {snr:.0f})" if d is not None else "not detected"))
    if good:
        lines.append(f"TOTAL latency: {np.median(good):.2f} s  (spread {max(good) - min(good):.2f} s)")
    else:
        lines.append(
            "Probes not detected: verify Sonos Stream is playing, volume is up, "
            "and the microphone is enabled near the speaker."
        )
    lines.append(f"Peak mic level: {float(np.abs(mic).max()):.3f}")
    text = "\n".join(lines)
    with open(os.path.join(HERE, "latency_result.txt"), "a", encoding="utf-8") as f:
        f.write(time.strftime("=== %Y-%m-%d %H:%M:%S\n") + text + "\n\n")
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(text)


if __name__ == "__main__":
    main()
