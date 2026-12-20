"""Read-only diagnostic: prints the native sample rate of each loopback device and tests a 0.25 s capture.
Usage: py -3 check_rates.py   (also writes check_rates.txt alongside this script)"""
import os
import sys
import traceback
import warnings
from importlib.machinery import SourceFileLoader

here = os.path.dirname(os.path.abspath(__file__))
ss = SourceFileLoader("sonos_stream", os.path.join(here, "sonos_stream.pyw")).load_module()
import numpy as np
import soundcard as sc

lines = [f"python {sys.version.split()[0]}, soundcard {getattr(sc, '__version__', '?')}"]
try:
    lines.append(f"Default output device: {sc.default_speaker().name}")
except Exception as e:
    lines.append(f"default_speaker: error {e}")
for mic in sc.all_microphones(include_loopback=True):
    if not mic.isloopback:
        continue
    try:
        rate = ss.device_rate(mic)
        used = rate or ss.SAMPLE_RATE
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore", message=r".*buffer discontinuities.*", category=UserWarning, module=r"soundcard(\.|$)"
            )
            with mic.recorder(samplerate=used, channels=2, blocksize=ss.BLOCK_FRAMES) as rec:
                d = rec.record(numframes=used // 4)
        peak = float(np.abs(d).max()) if d.size else 0.0
        lines.append(
            f"{mic.name}: device_rate={rate} -> capture {used} Hz, device channels {mic.channels}, "
            f"0.25 s test OK ({d.shape[0]} frames, peak {peak:.3f})"
        )
    except Exception as e:
        lines.append(f"{mic.name}: ERROR {type(e).__name__}: {e}")
        lines.append(traceback.format_exc())
out = "\n".join(lines)
with open(os.path.join(here, "check_rates.txt"), "w", encoding="utf-8") as f:
    f.write(out + "\n")
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
print(out)
