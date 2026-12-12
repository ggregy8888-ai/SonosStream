"""Acoustic calibration of the active Sonos audio stream."""

import uuid
import threading
import time

import numpy as np

from measure_latency import detect, sweep

VIDEO_API_PORTS = (8765, 8766, 8767, 8768)
# Non-overlapping chirps let the microphone distinguish late replies to earlier probes.
PROBE_BANDS = ((500, 1050), (1350, 2200), (2550, 4000))
PROBE_COUNT = len(PROBE_BANDS)
PROBE_SPACING_S = 6.0
RECORD_BLOCK = 1024
MAX_SPREAD_S = 0.12


def probe_tones(sample_rate):
    return tuple(sweep(sample_rate, start_hz=low, end_hz=high) for low, high in PROBE_BANDS)


def estimate_delay(recording, sample_rate, sent_times, max_delay):
    """Accept an estimate only when at least two of the three probes agree."""
    results = [
        detect(recording, tone, [sent_at], rate=sample_rate, min_delay=0.08, max_delay=max_delay + 0.5)[0]
        for sent_at, tone in zip(sent_times, probe_tones(sample_rate))
    ]
    delays = sorted(delay for delay, _ in results if delay is not None)
    if len(delays) < 2:
        raise RuntimeError("Could not hear enough test tones. Check the Windows microphone and Sonos volume.")
    if delays[-1] - delays[0] > MAX_SPREAD_S:
        # Keep the nearest pair only if the third probe falls outside the agreed window.
        closest = min(zip(delays, delays[1:]), key=lambda pair: pair[1] - pair[0])
        if closest[1] - closest[0] > MAX_SPREAD_S:
            raise RuntimeError("The test tones gave different delays. Pause other audio and try again.")
        delays = closest
    delay = float(np.median(delays))
    if delay > max_delay:
        raise RuntimeError(f"Measured delay ({delay:.2f} s) exceeds the {max_delay:g} s video buffer.")
    return round(delay * 1000)


class LatencyCalibration:
    """A session-scoped microphone recording and encoder probe sequence."""

    def __init__(self, sample_rate, stop, max_delay, *, apply=True):
        self.job_id = uuid.uuid4().hex
        self.phase = "Opening microphone"
        self._stop = stop
        self._max_delay = max_delay
        self.apply = apply
        self._tones = tuple(0.20 * tone for tone in probe_tones(sample_rate))
        self._probe = self._tones[0]
        self._offset = len(self._probe)
        self._sent_at = []
        self._next_probe = float("inf")
        self._lock = threading.Lock()
        self._status = {"status": "running"}

    @property
    def busy(self):
        return self._status["status"] in ("running", "measured", "applying")

    def snapshot(self):
        return self._status.copy()

    def cancel(self, message):
        with self._lock:
            if self._status["status"] in ("running", "measured"):
                self._status = {"status": "error", "message": message}

    def claim(self):
        with self._lock:
            if self._status["status"] != "measured" or self._stop.is_set():
                return None
            self._status = dict(self._status, status="applying")
            return self._status["delay_ms"]

    def mark_applied(self):
        with self._lock:
            if self._status["status"] in ("measured", "applying"):
                self._status = dict(self._status, status="done")

    def mix(self, audio):
        """Add a probe immediately before encoding, only while calibration is active."""
        with self._lock:
            if self._stop.is_set() or self._status["status"] != "running":
                return audio
            if self._offset == len(self._probe):
                now = time.perf_counter()
                if len(self._sent_at) == PROBE_COUNT or now < self._next_probe:
                    return audio
                self._probe = self._tones[len(self._sent_at)]
                self._sent_at.append(now)
                self.phase = f"Tone {len(self._sent_at)} of {PROBE_COUNT}"
                self._next_probe = now + PROBE_SPACING_S
                self._offset = 0
            count = min(len(audio), len(self._probe) - self._offset)
            probe = self._probe[self._offset:self._offset + count]
            self._offset += count
        mixed = audio.copy()
        mixed[:count] = np.clip(audio[:count] + probe[:, None], -1.0, 1.0)
        return mixed

    def record(self, microphone, rate):
        """Record in short blocks so Stop or a format change can interrupt the measurement."""
        try:
            self._record(microphone, rate)
        except Exception as e:
            self.cancel(str(e) or "The microphone could not be used.")

    def _record(self, microphone, rate):
        if self._stop.is_set() or not self.busy:
            return
        with microphone.recorder(samplerate=rate, blocksize=RECORD_BLOCK) as recorder:
            if self._stop.is_set() or not self.busy:
                return
            recorder.record(numframes=RECORD_BLOCK)
            blocks = []
            origin = None
            deadline = time.perf_counter() + 2 + PROBE_SPACING_S * (PROBE_COUNT - 1) + self._max_delay + 0.8
            while not self._stop.is_set() and self.busy:
                chunk = recorder.record(numframes=RECORD_BLOCK)
                # Select the first input channel instead of summing a stereo microphone.
                mono = chunk[:, 0] if chunk.ndim == 2 else chunk
                if not len(mono):
                    raise RuntimeError("Windows returned an empty microphone recording.")
                blocks.append(mono)
                now = time.perf_counter()
                if origin is None:
                    origin = now - len(mono) / rate
                    with self._lock:
                        self._next_probe = now + 0.30
                with self._lock:
                    sent = tuple(self._sent_at)
                if len(sent) == PROBE_COUNT and now >= sent[-1] + self._max_delay + 0.8:
                    break
                if now >= deadline:
                    raise RuntimeError("Calibration timed out waiting for the Sonos test tones.")
            else:
                return
        if self._stop.is_set() or not self.busy:
            return
        self.phase = "Analyzing recording"
        delay_ms = estimate_delay(np.concatenate(blocks), rate, [ts - origin for ts in sent], self._max_delay)
        with self._lock:
            if not self._stop.is_set() and self._status["status"] == "running":
                self._status = {"status": "measured", "delay_ms": delay_ms}
