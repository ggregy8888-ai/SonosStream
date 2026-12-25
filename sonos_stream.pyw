"""
Sonos Stream Fixed 1.6.2 — streams Windows laptop audio to Sonos speakers over Wi-Fi.

How it works:
  1. Captures audio from the chosen source (system loopback or microphone/input).
  2. Optionally applies procedural Vinyl or Cassette analog emulation.
  3. Encodes the stream as 16-bit WAV (default, lowest latency), 24-bit FLAC, or MP3 320 kbps.
  4. Serves the stream over the local network and instructs the Sonos speaker to play it.

Launch: double-click the "Sonos Stream Fixed 1.6.2" Desktop shortcut (created by install.bat).
"""

import argparse
import uuid
from datetime import datetime
import json
import os
import queue
import socket
import struct
import sys
import threading
import time
import traceback
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

_APP_DIR = os.path.dirname(os.path.abspath(__file__))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import stream_settings
from level_meter import Meter
from studio import DEFAULT, Tuning
from stream_clock import ClockCorrection, bridge_gap
from analog_presets import PRESET_CHOICES, PRESET_CONFIGS, AnalogPresetStreamProcessor
from latency_calibration import LatencyCalibration, VIDEO_API_PORTS

APP_NAME = "Sonos Stream Fixed 1.6.2"
APP_VERSION = "1.6.2"
SAMPLE_RATE = 44100
CHANNELS = 2
BLOCK_FRAMES = 1024            # ~21-23 ms per capture block
BITRATE_KBPS = 320
SEND_BUFFER_BYTES = 8 * 1024   # small Windows socket buffer so lag cannot hide inside it
SILENCE_TIMEOUT = 0.025        # longest single wait for a capture block
# WASAPI drops audio once this fills, so it must outlast a brief stall of the
# process. It is only capacity: packets are still read as soon as they arrive.
CAPTURE_BUFFER_S = 0.200
# A late block is usually still on its way. Insert silence only after this lag,
# otherwise the gap is heard AND the real block has to be discarded later.
# Together with the buffer above this keeps the lead under the 120 ms limiter.
SILENCE_GRACE_S = 0.100

# Send immediately. Allow short network stalls to clear before discarding
# stale audio, regardless of the encoder or its packet size.
MAX_BACKLOG_S = 1.0

# Stream formats: WAV (lowest latency), 24-bit FLAC, MP3 320 kbps
FORMATS = {
    "wav": {
        "label": "WAV 16-bit · lowest latency",
        "path": "/stream.wav",
        "mime": "audio/wav",
    },
    "flac": {
        "label": "FLAC 24-bit · lossless, ~3.5 s",
        "path": "/stream.flac",
        "mime": "audio/flac",
    },
    "mp3": {
        "label": "MP3 320 kbps · weak Wi-Fi, ~4 s",
        "path": "/stream.mp3",
        "mime": "audio/mpeg",
    },
}
DEFAULT_FORMAT = "wav"
PURE = "pure"
SOUND_CHOICES = [(PURE, "Pure Digital"), ("none", "Clean Protected")] + [
    pair for pair in PRESET_CHOICES if pair[0] != "none"
]


def sound_description(preset, fmt):
    if preset == PURE:
        detail = {"flac": "24-bit, no added noise.", "wav": "16-bit PCM.",
                  "mp3": "MP3 compression is still lossy."}
        return "No effects or peak limiter. " + detail[fmt]
    return PRESET_CONFIGS[preset].description


API_PATH = "/api/state"
CALIBRATE_PATH = "/api/calibrate"
VIDEO_DELAY_MAX = 5.0          # seconds

# Thresholds for silent automatic latency resync (without switching formats)
AUTO_RESYNC_SILENCE_S = 1.5
AUTO_RESYNC_COOLDOWN_S = 30.0
AUTO_RESYNC_PERIOD_S = 1200.0  # 20 min — compensates crystal clock drift between PC and Sonos
DRY_SILENCE_PEAK = 3e-4        # ~ -70 dBFS before adding vinyl crackle or tape hiss
RESYNC_TIMEOUT_S = 3.0
DSP_ERROR_LOG_INTERVAL_S = 5.0

SETTINGS_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "SonosStreamFixed160")
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "settings.json")
LOG_FILE = os.path.join(SETTINGS_DIR, "stream_log.txt")
LOG_MAX_LINES = 20000


class StreamLog:
    """Diagnostic log with one backup, rotated only when a new session opens it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._f = None
        self._t0 = time.monotonic()
        self._lines = 0

    def _rotate_locked(self):
        if self._f:
            self._f.close()
            self._f = None
        if os.path.exists(LOG_FILE):
            os.replace(LOG_FILE, LOG_FILE + ".prev")
        self._f = open(LOG_FILE, "w", encoding="utf-8")
        self._lines = 0

    def open(self):
        with self._lock:
            try:
                os.makedirs(SETTINGS_DIR, exist_ok=True)
                self._rotate_locked()
            except Exception:
                self._f = None
            self._t0 = time.monotonic()
            self._lines = 0

    def write(self, text):
        with self._lock:
            if not self._f:
                return
            try:
                self._f.write(f"{time.monotonic() - self._t0:8.2f}  {text}\n")
                self._f.flush()
                self._lines += 1
                if self._lines > LOG_MAX_LINES:
                    self._rotate_locked()
            except Exception:
                pass

    def close(self):
        with self._lock:
            if self._f:
                try:
                    self._f.close()
                except Exception:
                    pass
            self._f = None


LOG = StreamLog()


# ---------------------------------------------------------------- settings

def load_settings():
    return stream_settings.load(SETTINGS_FILE)


def save_settings(data):
    stream_settings.save(SETTINGS_FILE, data)


APP_LOG = os.path.join(SETTINGS_DIR, "app.log")
APP_LOG_MAX_BYTES = 512 * 1024


def log_event(text):
    """Timestamped lines in a persistent app log: startup, fatal crashes, Tk callback errors.

    pythonw.exe swallows stderr, so without this file a startup crash leaves no trace.
    """
    try:
        os.makedirs(SETTINGS_DIR, exist_ok=True)
        if os.path.exists(APP_LOG) and os.path.getsize(APP_LOG) > APP_LOG_MAX_BYTES:
            os.replace(APP_LOG, APP_LOG + ".prev")
        with open(APP_LOG, "a", encoding="utf-8") as f:
            for line in text.splitlines() or [""]:
                f.write(f"{datetime.now().isoformat(timespec='seconds')}  {line}\n")
    except OSError:
        pass


# ---------------------------------------------------------------- stream broadcaster

STALL_STOP_WINDOW_S = 20.0  # Sonos was seen giving up 12.7 s after a delivery stall.


class Broadcaster:
    """Distributes audio chunks to all connected listeners with lag trimming and generations."""

    def __init__(self):
        self._clients = set()
        self._lock = threading.Lock()
        self.preamble = b""
        self.fmt = DEFAULT_FORMAT
        self.ready = threading.Event()
        self.ready.set()
        self.error = None
        self.dropped_s = 0.0
        self.dropped_since_sync_s = 0.0
        self.last_delivery = None
        self.source_changed = False
        self.mp3_rate = None
        self.reconnect_attempts = 0
        self.transport_state = None
        self.last_stall_at = None
        self.fault_stop = False
        self.gen = 0
        self._drop_lock = threading.Lock()
        self.stats = {}
        self.reset_stats()

    def reset_stats(self):
        self.stats = {
            "pushed_bytes": 0,
            "sent_bytes": 0,
            "dropped_items": 0,
            "cap_blocks": 0,
            "cap_frames": 0,
            "sil_blocks": 0,
            "drift_drops": 0,
            "clock_frames": 0,
            "overflows": 0,
        }

    def receiving(self):
        delivery = self.last_delivery
        return bool(delivery and delivery[0] == self.gen and self.count()
                    and time.monotonic() - delivery[1] < 3 and not self.source_changed)

    def queued(self):
        with self._lock:
            return sum(q.qsize() for q in self._clients)

    def note_dropped(self, seconds):
        with self._drop_lock:
            self.dropped_s += seconds
            self.dropped_since_sync_s += seconds

    def note_transport(self, previous, state, now):
        """Tell a stop caused by a delivery stall apart from one the listener asked for."""
        if state == "STOPPED":
            stall = self.last_stall_at
            if previous in ("PLAYING", "TRANSITIONING") and stall is not None:
                if now - stall <= STALL_STOP_WINDOW_S:
                    self.fault_stop = True
                    LOG.write(f"STOPPED {now - stall:.1f} s after a delivery stall; restarting")
                self.last_stall_at = None
        elif state == "PAUSED_PLAYBACK" or (state == "PLAYING" and self.receiving()):
            self.fault_stop = False

    def reset(self, need_preamble=False, fmt=DEFAULT_FORMAT):
        self.error = None
        self.last_stall_at = None
        self.fault_stop = False
        self.flush_and_bump_gen(need_preamble, fmt=fmt)
        with self._drop_lock:
            self.dropped_s = 0.0
        self.reset_stats()

    def flush_and_bump_gen(self, need_preamble=False, *, fmt=None):
        """Advance the stream generation and invalidate its previous header."""
        with self._lock:
            self.gen += 1
            if fmt is not None:
                self.fmt = fmt
            self.preamble = b""
            self.mp3_rate = None
            if need_preamble:
                self.ready.clear()
            else:
                self.ready.set()
            clients = list(self._clients)
        for q in clients:
            self._drain_queue(q)
        with self._drop_lock:
            self.dropped_since_sync_s = 0.0

    def commit_reset(self, *, fmt, preamble, ready, mp3_rate=None):
        """Atomically publish a prepared encoder format, generation and header."""
        with self._lock:
            self.gen += 1
            self.fmt = fmt
            self.mp3_rate = mp3_rate
            self.preamble = bytes(preamble)
            if ready:
                self.ready.set()
            else:
                self.ready.clear()
            clients = list(self._clients)
        for q in clients:
            self._drain_queue(q)
        with self._drop_lock:
            self.dropped_since_sync_s = 0.0

    def stream_info(self):
        with self._lock:
            return self.gen, FORMATS[self.fmt], self.preamble, self.ready.is_set()

    @staticmethod
    def _drain_queue(q):
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                break

    def set_preamble(self, data, *, mp3_rate=None):
        with self._lock:
            self.mp3_rate = mp3_rate
            self.preamble = bytes(data)
            self.ready.set()

    def add(self):
        q = queue.Queue(maxsize=400)
        with self._lock:
            self._clients.add(q)
            gen = self.gen
        return q, gen

    def remove(self, q):
        with self._lock:
            self._clients.discard(q)
            if not self._clients:
                self.last_delivery = None

    def count(self):
        with self._lock:
            return len(self._clients)

    def push(self, data):
        item = (time.monotonic(), data)
        self.stats["pushed_bytes"] += len(data)
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(item)
            except queue.Full:
                try:
                    removed_at, _ = q.get_nowait()
                    self.stats["overflows"] += 1
                    self.note_dropped(item[0] - removed_at)
                    q.put_nowait(item)
                except (queue.Empty, queue.Full):
                    pass


class StreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"
    timeout = 3.0

    def _allowed(self):
        if self.client_address[0] in self.server.allowed_clients:
            return True
        self.send_error(403)
        return False

    def _headers(self, fmt):
        self.send_response(200)
        self.send_header("Content-Type", fmt["mime"])
        self.send_header("Cache-Control", "no-cache, no-store")
        self.send_header("Connection", "close")
        if fmt["mime"] == "audio/mpeg":
            self.send_header("icy-name", APP_NAME)
        self.end_headers()

    def _log_request(self, method):
        LOG.write(
            f"HTTP {method} {self.path} from {self.client_address[0]}:{self.client_address[1]} "
            f"Range={self.headers.get('Range')} UA={self.headers.get('User-Agent')}"
        )

    def do_HEAD(self):
        if not self._allowed():
            return
        self._log_request("HEAD")
        _, fmt, _, _ = self.server.broadcaster.stream_info()
        if self.path.split("?", 1)[0] != fmt["path"]:
            self.send_error(404)
            return
        self._headers(fmt)

    def do_GET(self):
        if not self._allowed():
            return
        path = self.path.split("?", 1)[0]
        self._log_request("GET")
        server = self.server
        b = server.broadcaster
        _, fmt, _, _ = b.stream_info()
        if path != fmt["path"]:
            self.send_error(404)
            return
        b.ready.wait(5)
        q, my_gen = b.add()
        try:
            mp3_rate = b.mp3_rate
            gen, fmt, preamble, ready = b.stream_info()
            if path != fmt["path"]:
                self.send_error(404)
                return
            if gen != my_gen or not ready or b.error or server.stopping.is_set():
                self.send_error(503)
                return
            # Every listener starts with an empty bit reservoir. Its queue
            # contains PCM, so trimming never splices LAME byte fragments.
            mp3 = make_mp3_encoder(mp3_rate) if mp3_rate else None
            self._headers(fmt)
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER_BYTES)
            except OSError:
                pass
            if preamble:
                self.wfile.write(preamble)
            previous = None
            trimmed = False
            write_started = None
            while not server.stopping.is_set() and b.gen == my_gen:
                try:
                    ts, data = q.get(timeout=0.25)
                except queue.Empty:
                    continue
                if b.gen != my_gen or server.stopping.is_set():
                    break
                if time.monotonic() - ts > MAX_BACKLOG_S:
                    trimmed = True
                    ts_first = ts
                    while data is not None and time.monotonic() - ts > MAX_BACKLOG_S:
                        try:
                            ts, data = q.get_nowait()
                        except queue.Empty:
                            data = None
                    cut = ts - ts_first if data is not None else time.monotonic() - ts_first
                    b.note_dropped(cut)
                    b.stats["dropped_items"] += 1
                    b.last_stall_at = time.monotonic()
                    LOG.write(f"TRIM lag {cut:.2f} s (client {self.client_address[1]})")
                    if data is None:
                        continue
                if mp3 is not None or fmt["mime"] == "audio/wav":
                    if trimmed and previous is not None and not isinstance(data, PurePCM) and len(data) % 4 == 0:
                        data = to_pcm16(bridge_gap(previous, to_float(data)))
                    if len(data) >= 4:
                        previous = to_float(data[-4:])[-1]
                    trimmed = False
                if mp3 is not None:
                    data = mp3.encode(data)
                    if not data:
                        continue
                if server.stopping.is_set() or b.gen != my_gen:
                    break
                write_started = time.monotonic()
                self.wfile.write(data)
                write_started = None
                b.last_delivery = (my_gen, time.monotonic())
                b.stats["sent_bytes"] += len(data)
        except (ConnectionError, OSError) as e:
            code = getattr(e, "winerror", None) or e.errno
            if b.gen == my_gen and write_started and time.monotonic() - write_started > MAX_BACKLOG_S:
                b.last_stall_at = time.monotonic()
            LOG.write(
                f"client {self.client_address[1]} disconnected: {type(e).__name__} "
                f"code={code}, queue={q.qsize()}, stop={server.stopping.is_set()}, "
                f"generation={my_gen}/{b.gen}"
            )
        finally:
            server.broadcaster.remove(q)
            LOG.write(f"client {self.client_address[1]} closed")

    def log_message(self, *args):
        pass


class VideoStateHandler(BaseHTTPRequestHandler):
    timeout = 1.0

    def do_GET(self):
        if not self._local_host():
            self.send_error(400)
            return
        if self.path.split("?", 1)[0] != API_PATH:
            self.send_error(404)
            return
        report = self.headers.get("X-Sonos-Video", "")
        if report in ("idle", "buffering", "rendering", "unsupported"):
            self.server.last_api_hit = time.monotonic()
            self.server.video_report = report
            size = self.headers.get("X-Sonos-Size", "")
            self.server.buffer_size = size if size.replace("x", "").isdigit() and len(size) <= 11 else ""
        self._json(200, self.server.state_fn())

    def do_POST(self):
        if not self._local_host():
            self.send_error(400)
            return
        path, _, query = self.path.partition("?")
        if path != CALIBRATE_PATH or query not in ("", "apply=0") or self.server.calibrate_fn is None:
            self.send_error(404)
            return
        # A regular web page cannot add this header without a CORS preflight.
        origin = self.headers.get("Origin")
        if self.headers.get("X-Sonos-Calibration") != "1" or (
            origin and not origin.startswith("chrome-extension://")
        ):
            self.send_error(403)
            return
        try:
            action = self.headers.get("X-Sonos-Action", "start")
            if action == "cancel":
                job_id = self.server.calibrate_fn(cancel=self.headers.get("X-Sonos-Job", ""))
            elif action == "start":
                job_id = self.server.calibrate_fn(apply=query != "apply=0")
            else:
                raise RuntimeError("Unknown action.")
        except RuntimeError as e:
            self._json(409, {"message": str(e)})
            return
        self._json(202, {"status": "running" if action == "start" else "cancelled", "job_id": job_id})

    def _local_host(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def _json(self, status, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class SonosHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")
    allow_reuse_port = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def start_serving(self):
        threading.Thread(
            target=self.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
        ).start()


def start_http_server(broadcaster, stopping, *, host="127.0.0.1", allowed_clients=("127.0.0.1",)):
    srv = SonosHTTPServer((host, 0), StreamHandler)
    srv.broadcaster = broadcaster
    srv.stopping = stopping
    srv.allowed_clients = frozenset(allowed_clients)
    srv.start_serving()
    return srv


def start_video_api(state_fn, calibrate_fn=None):
    for port in VIDEO_API_PORTS:
        try:
            srv = SonosHTTPServer(("127.0.0.1", port), VideoStateHandler)
        except OSError:
            continue
        srv.state_fn = state_fn
        srv.calibrate_fn = calibrate_fn
        srv.last_api_hit = 0.0
        srv.video_report = "idle"
        srv.buffer_size = ""
        srv.start_serving()
        return srv
    return None


# ---------------------------------------------------------------- audio capture

def list_sources():
    """Return [(id, label)]: system loopback devices first, then microphones/line-in."""
    import soundcard as sc

    sources = []
    try:
        default_out = sc.default_speaker().name
    except Exception:
        default_out = None
    for mic in sc.all_microphones(include_loopback=True):
        if mic.isloopback:
            mark = " (default)" if mic.name == default_out else ""
            sources.append((mic.id, f"System audio -> {mic.name}{mark}"))
    sources.sort(key=lambda s: "(default)" not in s[1])
    for mic in sc.all_microphones(include_loopback=False):
        sources.append((mic.id, f"Input: {mic.name}"))
    return sources


def select_source_index(sources, source_id=None, source_label=None):
    """Prefer a validated stable ID; never guess between duplicate labels."""
    if not sources:
        return -1
    if source_id:
        matches = [i for i, (uid, _) in enumerate(sources) if uid == source_id]
        if len(matches) == 1:
            return matches[0]
    if source_label:
        matches = [i for i, (_, label) in enumerate(sources) if label == source_label]
        if len(matches) == 1:
            return matches[0]
        if matches:
            return -1
    return 0 if not source_id and not source_label else -1


def select_room_index(rooms, uid=None, name=None):
    """A missing UID never authorizes switching to a different room."""
    if uid:
        matches = [i for i, room in enumerate(rooms) if room[2] == uid]
    elif name:
        matches = [i for i, room in enumerate(rooms) if room[0] == name]
    else:
        return 0 if len(rooms) == 1 else -1
    return matches[0] if len(matches) == 1 else -1


def device_rate(mic):
    """Native Windows device sample rate (usually 48000 or 44100)."""
    try:
        from soundcard import mediafoundation as mf
        pp_client = mic._audio_client()
        pp_fmt = mf._ffi.new("WAVEFORMATEXTENSIBLE**")
        try:
            hr = pp_client[0][0].lpVtbl.GetMixFormat(pp_client[0], pp_fmt)
            mf._com.check_error(hr)
            rate = int(pp_fmt[0][0].Format.nSamplesPerSec)
            mf._ole32.CoTaskMemFree(pp_fmt[0])
        finally:
            mf._com.release(pp_client)
        return rate if rate in (44100, 48000) else None
    except Exception:
        return None


def reject_false_idle(rec):
    """Stop SoundCard from inventing silence while real packets are waiting.

    After a stall of 40 ms or more it returns zeros for the elapsed time without
    looking at the device again. The real audio then follows as surplus and has
    to be discarded. These are private attributes, so do nothing without them.
    """
    read = getattr(rec, "_record_chunk", None)
    available = getattr(rec, "_capture_available_frames", None)
    if read is None or available is None or not hasattr(rec, "_idle_start_time"):
        return

    def record_chunk():
        chunk = read()
        # A real packet clears the idle timer; synthesized zeros leave it running.
        if rec._idle_start_time is not None and available():
            return read()
        return chunk

    rec._record_chunk = record_chunk


def capture_soundcard(source_id, pcm_q, stop, fmt=None):
    """Push float32 blocks of shape (frames, 2) at the device's native sample rate."""
    import soundcard as sc

    # SoundCard reports WASAPI gaps via warnings, including on pythonw
    # where there is no stderr. Keep other warnings visible.
    with warnings.catch_warnings():
        original_warning = warnings.showwarning
        owner = threading.get_ident()
        gaps = 0
        last_report = -float("inf")

        def capture_warning(message, category, filename, lineno, file=None, line=None):
            nonlocal gaps, last_report
            if (threading.get_ident() == owner and issubclass(category, RuntimeWarning)
                    and "data discontinuity in recording" in str(message).lower()):
                gaps += 1
                if fmt is not None:
                    fmt["discontinuities"] = gaps
                now = time.monotonic()
                if now - last_report >= 5:
                    LOG.write(f"CAPTURE discontinuities={gaps}")
                    last_report = now
                return
            original_warning(message, category, filename, lineno, file=file, line=line)

        warnings.filterwarnings("always", message="data discontinuity in recording",
                                category=RuntimeWarning, module=r"soundcard(\.|$)")
        warnings.showwarning = capture_warning
        mic = sc.get_microphone(source_id, include_loopback=True)
        rate = device_rate(mic) or SAMPLE_RATE
        if fmt is not None:
            fmt.update(rate=rate, loopback=mic.isloopback)
        ch = 2 if mic.channels >= 2 else 1
        with mic.recorder(samplerate=rate, channels=ch,
                          blocksize=round(rate * CAPTURE_BUFFER_S)) as rec:
            reject_false_idle(rec)
            while not stop.is_set():
                previous_gaps = gaps
                data = rec.record(numframes=BLOCK_FRAMES)
                if data.ndim == 1:
                    data = data[:, None]
                if data.shape[1] == 1:
                    data = np.repeat(data, 2, axis=1)
                elif data.shape[1] > 2:
                    data = data[:, :2]
                block = np.ascontiguousarray(data, dtype=np.float32)
                if gaps != previous_gaps:
                    block = CaptureGap(block)
                while not stop.is_set():
                    try:
                        pcm_q.put(block, timeout=0.1)
                        break
                    except queue.Full:
                        continue


class CaptureGap:
    """The driver signalled a discontinuity inside this capture block."""

    def __init__(self, data):
        self.data = data


# ---------------------------------------------------------------- DSP & encoding

def to_float(block):
    """Captured block -> float32 (frames, 2). Accepts float arrays or PCM16 bytes."""
    if isinstance(block, (bytes, bytearray)):
        return np.frombuffer(block, dtype="<i2").reshape(-1, CHANNELS).astype(np.float32) / 32768.0
    return np.asarray(block, dtype=np.float32)


SOFT_KNEE = 0.891   # -1 dBFS: signal below this threshold passes untouched


def soft_clip(x, ceiling=1.0):
    """Softly round peaks above -1 dBFS instead of hard digital clipping."""
    a = np.abs(x)
    over = a > SOFT_KNEE
    if not over.any():
        return x
    y = x.copy()
    k = ceiling - SOFT_KNEE
    y[over] = np.sign(x[over]) * (SOFT_KNEE + k * np.tanh((a[over] - SOFT_KNEE) / k))
    return y


def to_pcm16(x):
    return np.rint(np.clip(x * 32768.0, -32768, 32767)).astype("<i2").tobytes()


def to_int24(x):
    """float32 -> 24-bit PCM packed in the top bits of int32 (as expected by libsndfile)."""
    return np.rint(np.clip(x, -1.0, 1.0 - 1.0 / 8388608) * 8388608).astype(np.int32) << 8


_DSP_LOG_LOCK = threading.Lock()
_DSP_LAST_LOG = {}


def _log_dsp_error(preset, exc):
    key = (str(preset), type(exc).__name__, str(exc))
    now = time.monotonic()
    with _DSP_LOG_LOCK:
        if now - _DSP_LAST_LOG.get(key, -float("inf")) < DSP_ERROR_LOG_INTERVAL_S:
            return
        _DSP_LAST_LOG[key] = now
        LOG.write(f"DSP ERROR preset={preset} error={type(exc).__name__}: {exc}; using clean audio")


def process_float(block, analog_proc=None, preset_state=None):
    """Process a block in float32: analog preset (if enabled) -> soft-knee peak limiter."""
    if (preset_state or {}).get("preset") == PURE:
        return to_float(block)
    clean = to_float(block).copy()
    x = clean.copy()
    tuning = (preset_state or {}).get("tuning", DEFAULT)
    if analog_proc is not None:
        preset = (preset_state or {}).get("preset", "none")
        try:
            if isinstance(analog_proc, AnalogPresetStreamProcessor):
                analog_proc.tuning = tuning
            x = analog_proc.process(x, preset=preset)
            if preset != "none":
                # Leave space for rounding, even on high-drive profiles with
                # positive trim. This is sample protection, not a dBTP guarantee.
                return soft_clip(x, ceiling=10 ** (-0.3/20)) if tuning.protect else x
        except Exception as exc:
            x = clean.copy()
            _log_dsp_error(preset, exc)
    return soft_clip(x)


def process_block(block, analog_proc=None, preset_state=None):
    """Process a block and quantize to 16-bit PCM bytes."""
    return to_pcm16(process_float(block, analog_proc, preset_state))


def wav_header(rate, channels=CHANNELS, bits=16):
    """WAV header for an unbounded live HTTP stream."""
    block = channels * bits // 8
    return (
        b"RIFF"
        + struct.pack("<I", 0xFFFFFFFF)
        + b"WAVE"
        + b"fmt "
        + struct.pack("<IHHIIHH", 16, 1, channels, rate, rate * block, block, bits)
        + b"data"
        + struct.pack("<I", 0xFFFFFFFF - 36)
    )


class FlacSink:
    """In-memory file-like sink for libsndfile: captures the FLAC header then pushes frames live."""

    def __init__(self, broadcaster):
        self.b = broadcaster
        self.pos = 0
        self.len = 0
        self.header = b""
        self.started = False

    def write(self, data):
        data = bytes(data)
        n = len(data)
        if self.pos == self.len:
            if not self.started and data[:2] in (b"\xff\xf8", b"\xff\xf9"):
                self.started = True
                self.b.set_preamble(self.header)
            if self.started:
                self.b.push(data)
            else:
                self.header += data
            self.len += n
        self.pos += n
        self.len = max(self.len, self.pos)
        return n

    def seek(self, offset, whence=0):
        self.pos = offset if whence == 0 else (self.pos + offset if whence == 1 else self.len + offset)
        return self.pos

    def tell(self):
        return self.pos

    def read(self, n=-1):
        return b""


class PurePCM(bytes):
    """Mark blocks that must also bypass the HTTP gap smoother."""


def make_mp3_encoder(rate):
    import lameenc
    encoder = lameenc.Encoder()
    encoder.set_bit_rate(BITRATE_KBPS)
    encoder.set_in_sample_rate(rate)
    encoder.set_channels(CHANNELS)
    encoder.set_quality(2)
    return encoder


class Mp3Out:
    """Fan out whole PCM blocks. Only the HTTP writer owns a live LAME stream."""

    def __init__(self, broadcaster, rate):
        make_mp3_encoder(rate)  # fail at startup if the encoder is unavailable
        self.b = broadcaster
        self.pure = False
        broadcaster.set_preamble(b"", mp3_rate=rate)

    def write(self, x):
        pcm = to_pcm16(x)
        self.b.push(PurePCM(pcm) if self.pure else pcm)

    def close(self):
        pass


class WavOut:
    def __init__(self, broadcaster, rate):
        self.b = broadcaster
        self.pure = False
        broadcaster.set_preamble(wav_header(rate))

    def write(self, x):
        pcm = to_pcm16(x)
        self.b.push(PurePCM(pcm) if self.pure else pcm)

    def close(self):
        pass


FLAC_DITHER_LSB = 8   # TPDF dither +/-8 LSBs on 24-bit output (~-120 dBFS) so Sonos keeps playing


class FlacOut:
    """24-bit FLAC stream with subtle TPDF dither to prevent Sonos from stalling on pure digital zeros."""

    def __init__(self, broadcaster, rate):
        import soundfile as sf
        self.sink = FlacSink(broadcaster)
        self.f = sf.SoundFile(
            self.sink, "w", samplerate=rate, channels=CHANNELS, format="FLAC", subtype="PCM_24"
        )
        self.rng = np.random.default_rng()
        self.dither = True

    def write(self, x):
        if not self.dither:
            self.f.write(to_int24(x))
            return
        n = x.shape[0]
        tpdf = (self.rng.random((n, CHANNELS)) - self.rng.random((n, CHANNELS))) * (FLAC_DITHER_LSB / 8388608)
        self.f.write(to_int24(x + tpdf.astype(np.float32)))

    def close(self):
        try:
            self.f.close()
        except Exception:
            pass


OUTPUTS = {"mp3": Mp3Out, "flac": FlacOut, "wav": WavOut}


def _drain_queue(q):
    while True:
        try:
            q.get_nowait()
        except queue.Empty:
            break


def _reinit_cancelled(req):
    with req["lock"]:
        return bool(req.get("cancelled"))


def _cancel_reinit(req):
    with req["lock"]:
        req["cancelled"] = True
    req["decision"].set()


def _ack_reinit(ctrl, req):
    req["ack"].set()
    if ctrl is not None and ctrl.get("reinit_req") is req:
        ctrl["reinit_req"] = None


def _rebind_output(out, broadcaster):
    if hasattr(out, "b"):
        out.b = broadcaster
    if hasattr(out, "sink"):
        out.sink.b = broadcaster


def encode_loop(pcm_q, broadcaster, stop, preset_state=None, fmt=None, out_fmt=DEFAULT_FORMAT, ctrl=None):
    """Wrapper around _encode_loop that records encoder errors in broadcaster.error."""
    try:
        _encode_loop(pcm_q, broadcaster, stop, preset_state, fmt, out_fmt, ctrl)
    except Exception as e:
        broadcaster.error = f"Encoding error ({broadcaster.fmt.upper()}): {e}"
    finally:
        broadcaster.ready.set()
        req = ctrl and ctrl.get("reinit_req")
        if req is not None:
            with req["lock"]:
                req["cancelled"] = True
            req["done"].set()
            req["decision"].set()
            _ack_reinit(ctrl, req)


def _encode_loop(pcm_q, broadcaster, stop, preset_state=None, fmt=None, out_fmt=DEFAULT_FORMAT, ctrl=None):
    first = None
    t_end = time.time() + 3
    while not stop.is_set() and time.time() < t_end:
        try:
            first = pcm_q.get(timeout=0.1)
            break
        except queue.Empty:
            if fmt and fmt.get("rate"):
                break
    rate = (fmt or {}).get("rate") or SAMPLE_RATE
    if ctrl is not None:
        ctrl["encode_rate"] = rate
        ctrl["meter"] = Meter(rate)

    active_fmt = out_fmt if out_fmt in OUTPUTS else DEFAULT_FORMAT
    out = OUTPUTS[active_fmt](broadcaster, rate)
    try:
        silence_chunk = np.zeros((BLOCK_FRAMES, CHANNELS), dtype=np.float32)
        grace_frames = round(rate * SILENCE_GRACE_S)

        initial_preset = (preset_state or {}).get("preset", "none")
        seed = int((preset_state or {}).get("seed", 42))
        analog_proc = (None if initial_preset == PURE else
                       AnalogPresetStreamProcessor(rate, preset=initial_preset, seed=seed))

        clock_t0 = time.monotonic()
        emitted_frames = 0
        clock = ClockCorrection()
        previous = continuation = None
        was_gap = False
        dry_silence_s = 0.0

        while not stop.is_set():
            # Hot-reset encoder/buffer without restarting audio capture (manual, timer, or format change)
            if ctrl is not None:
                req = ctrl.get("reinit_req")
                if req is not None:
                    new_fmt = req.get("fmt") or active_fmt
                    if new_fmt not in OUTPUTS:
                        new_fmt = active_fmt
                    if _reinit_cancelled(req) or stop.is_set():
                        _ack_reinit(ctrl, req)
                        return
                    try:
                        out.close()
                    except Exception:
                        pass
                    if _reinit_cancelled(req) or stop.is_set():
                        _ack_reinit(ctrl, req)
                        return

                    # Construct against an isolated broadcaster. No current-session
                    # format, generation, preamble or client queue changes during prepare.
                    _drain_queue(pcm_q)
                    staged = Broadcaster()
                    staged.reset(need_preamble=True, fmt=new_fmt)
                    staged_out = OUTPUTS[new_fmt](staged, rate)
                    with req["lock"]:
                        prepared = not req.get("cancelled") and not stop.is_set()
                        if prepared:
                            req["out"] = staged_out
                            req["staged"] = staged
                            req["prepared"] = True
                            req["done"].set()
                    if not prepared:
                        try:
                            staged_out.close()
                        finally:
                            _ack_reinit(ctrl, req)
                        return

                    while not req["decision"].wait(0.1):
                        if stop.is_set():
                            _cancel_reinit(req)
                    with req["lock"]:
                        committed = bool(req.get("committed") and not req.get("cancelled"))
                    if not committed:
                        try:
                            staged_out.close()
                        finally:
                            _ack_reinit(ctrl, req)
                        return

                    out = staged_out
                    active_fmt = new_fmt
                    # Network ownership checks can be slow. Discard samples
                    # captured while the previous connection was being retired.
                    _drain_queue(pcm_q)
                    clock_t0 = time.monotonic()
                    ctrl["meter"] = Meter(rate)
                    emitted_frames = 0
                    clock = ClockCorrection()
                    previous = continuation = None
                    was_gap = False
                    dry_silence_s = 0.0
                    first = None
                    _ack_reinit(ctrl, req)
                    continue

            if first is not None:
                block, first = first, None
                from_capture = True
            else:
                try:
                    # On a capture gap, wait until the lag can no longer be a late block.
                    elapsed = time.monotonic() - clock_t0
                    until_due = (emitted_frames + grace_frames) / rate - elapsed
                    block = pcm_q.get(timeout=min(SILENCE_TIMEOUT, max(0.0, until_due)))
                    from_capture = True
                except queue.Empty:
                    from_capture = False
                    now = time.monotonic()
                    deficit = int((now - clock_t0) * rate) - emitted_frames
                    if deficit < grace_frames:
                        continue
                    # Avoid a large catch-up burst after Windows resumes from sleep.
                    max_deficit = rate // 4
                    if deficit > max_deficit:
                        clock_t0 += (deficit - max_deficit) / rate
                        deficit = max_deficit
                    n_sil = min(BLOCK_FRAMES, deficit)
                    block = silence_chunk[:n_sil]

            # Snapshot all mode flags once per block, including the FLAC choice.
            mode = (preset_state or {}).copy()
            pure = mode.get("preset") == PURE
            calibration = ctrl.get("calibration") if ctrl is not None else None
            measuring = calibration is not None and calibration.busy
            discontinuity = isinstance(block, CaptureGap)
            if discontinuity:
                block = block.data
            dry = to_float(block)
            if from_capture:
                broadcaster.stats["cap_blocks"] += 1
                broadcaster.stats["cap_frames"] += len(block)
                in_peak = float(np.max(np.abs(dry))) if dry.size else 0.0
                if in_peak < DRY_SILENCE_PEAK:
                    dry_silence_s += len(dry) / float(rate)
                else:
                    dry_silence_s = 0.0
                if ctrl is not None:
                    ctrl["dry_silence_s"] = dry_silence_s

                # Clock-lead limiter: prevent capture bursts from racing ahead and inflating Sonos's buffer
                now = time.monotonic()
                lead_s = (emitted_frames / float(rate)) - (now - clock_t0)
                if lead_s > 0.120 or (lead_s > 0.065 and in_peak < 5e-4):
                    broadcaster.stats["drift_drops"] += 1
                    if continuation is None:
                        # The start of the FIRST skipped block has never been sent.
                        continuation = dry[:128].copy()
                    continue
                if not pure and not measuring:
                    dry = clock.adjust(dry, lead_s)
                    broadcaster.stats["clock_frames"] += len(dry) - len(block)
                else:
                    clock.lead = 0.0
            else:
                broadcaster.stats["sil_blocks"] += 1
                dry_silence_s += len(block) / float(rate)
                if ctrl is not None:
                    ctrl["dry_silence_s"] = dry_silence_s

            gap = not from_capture
            if not pure and (discontinuity or continuation is not None or was_gap != gap):
                dry = bridge_gap(previous, dry, continuation)
            continuation = None
            was_gap = gap
            previous = dry[-1].copy()
            # Probes traverse the same filters and variable delay as music.
            if measuring:
                dry = calibration.mix(dry)
            if pure:
                x = dry
                if analog_proc is not None and analog_proc.preset != "none":
                    # Wind down the delayed analog path before the exact bypass.
                    n = min(len(dry), round(0.010 * rate))
                    old = process_float(dry[:n], analog_proc, {"preset": analog_proc.preset,
                                                               "tuning": analog_proc.tuning})
                    x = bridge_gap(old[0], dry, old, frames=n)
                analog_proc = None
            else:
                if analog_proc is None:
                    analog_proc = AnalogPresetStreamProcessor(rate, preset="none", seed=seed)
                x = process_float(dry, analog_proc, mode)
            if isinstance(out, FlacOut):
                out.dither = not pure and mode.get("flac_dither", True)
            if isinstance(out, (WavOut, Mp3Out)):
                out.pure = pure
            if ctrl is not None and ctrl.get("meter") is not None:
                try:
                    ctrl["meter"].feed(x)
                except Exception as exc:
                    ctrl["meter"] = None
                    LOG.write(f"Level meter disabled: {exc}")
            out.write(x)
            emitted_frames += len(x)
    finally:
        out.close()


class ReconnectPolicy:
    """Bound retries for one outage, even with repeated short-lived clients."""

    delays = (6, 12, 24)
    fault_delay = 2  # Sonos already gave up, so there is nothing to wait for.

    def __init__(self):
        self.started = None
        self.healthy = None
        self.attempts = 0

    def due(self, now, receiving, eligible, fault=False):
        if receiving:
            self.started = None
            if self.healthy is None:
                self.healthy = now
            if now - self.healthy >= 5:
                self.attempts = 0
            return False
        self.healthy = None
        if not eligible:
            self.started = None
            return False
        if self.started is None:
            self.started = now
        if self.attempts == len(self.delays):
            return False
        delay = self.fault_delay if fault and self.attempts == 0 else self.delays[self.attempts]
        if now - self.started < delay:
            return False
        self.attempts += 1
        self.started = now
        return True


class AudioStreamer:
    """Capture + encoding + HTTP server + silent pause resync without switching formats."""

    def __init__(self, capture_fn=capture_soundcard):
        self.capture_fn = capture_fn
        self.broadcaster = Broadcaster()
        self.stop_event = threading.Event()
        self.server = None
        self.video_server = None
        self.error = None
        self.speaker_ip = None
        self.speaker_uid = None
        self.out_fmt = DEFAULT_FORMAT
        self.fmt = {}
        self._ctrl = {"reinit_req": None, "dry_silence_s": 0.0}
        self._operation_lock = threading.Lock()
        self._workers = []
        self._calibration_worker = None
        self._coordinator = None
        self._last_sync_at = 0.0
        self._needs_resync = False
        self.auto_resync = True
        self.on_resync_cb = None

    @property
    def port(self):
        return self.server.server_address[1]

    @property
    def last_api_hit(self):
        return self.video_server.last_api_hit if self.video_server else 0.0

    @property
    def calibration(self):
        return self._ctrl.get("calibration")

    def start_calibration(self, session, *, apply=True):
        if not self._operation_lock.acquire(blocking=False):
            raise RuntimeError("Wait for the current playback operation to finish.")
        try:
            if session is not self.stop_event or session.is_set() or self.server is None:
                raise RuntimeError("Start Sonos playback before calibrating.")
            if not self.fmt.get("loopback"):
                raise RuntimeError("Choose a System audio source before calibrating.")
            if not self.broadcaster.receiving():
                raise RuntimeError("Wait for the Sonos speaker to connect before calibrating.")
            if self.calibration is not None and self.calibration.busy:
                raise RuntimeError("Calibration is already running.")
            if self._calibration_worker is not None and self._calibration_worker.is_alive():
                raise RuntimeError("The previous measurement is still closing the microphone. Try again.")
            calibration = LatencyCalibration(self._ctrl["encode_rate"], session, VIDEO_DELAY_MAX, apply=apply)
            self._ctrl["calibration"] = calibration

            def work():
                if session.is_set() or not calibration.busy:
                    return
                try:
                    import soundcard as sc

                    mic = sc.default_microphone()
                    if mic is None:
                        raise RuntimeError("Choose a default microphone in Windows settings.")
                    calibration.record(mic, device_rate(mic) or 48000)
                except Exception as e:
                    calibration.cancel(f"Could not open the Windows microphone: {e}")

            self._calibration_worker = threading.Thread(target=work, daemon=True)
            self._calibration_worker.start()
            return calibration.job_id
        finally:
            self._operation_lock.release()

    def start(
        self,
        source_id,
        state_fn=None,
        preset_state=None,
        out_fmt=DEFAULT_FORMAT,
        auto_resync=True,
        on_resync=None,
        *,
        speaker_ip=None,
        speaker_uid=None,
    ):
        with self._operation_lock:
            if self.server is not None:
                raise RuntimeError("Audio streaming is already running")
            stop = self.stop_event = threading.Event()
            broadcaster = self.broadcaster = Broadcaster()
            self.error = None
            self.speaker_ip = speaker_ip
            self.speaker_uid = speaker_uid
            self.out_fmt = out_fmt if out_fmt in FORMATS else DEFAULT_FORMAT
            self.auto_resync = bool(auto_resync)
            self.on_resync_cb = on_resync
            pcm_q = queue.Queue(maxsize=200)
            fmt = self.fmt = {}
            self._ctrl = {"reinit_req": None, "dry_silence_s": 0.0, "session": uuid.uuid4().hex}
            self._last_sync_at = time.monotonic()
            self._needs_resync = False
            self._stream_uris = set()
            self._release_only = False

            coordinator = self._current_coordinator()
            host = local_ip_towards(coordinator.ip_address) if coordinator else "127.0.0.1"
            allowed_clients = (speaker_ip, coordinator.ip_address) if coordinator else ("127.0.0.1",)
            broadcaster.reset(need_preamble=True, fmt=self.out_fmt)
            self.server = start_http_server(broadcaster, stop, host=host, allowed_clients=allowed_clients)
            def calibrate(*, apply=True, cancel=None):
                if cancel is not None:
                    job = self.calibration
                    if stop.is_set() or not job or cancel != job.job_id:
                        raise RuntimeError("Measurement session changed.")
                    job.cancel("Measurement cancelled.")
                    return job.job_id
                if not state_fn().get("playing"):
                    raise RuntimeError("Wait for playback to start.")
                return self.start_calibration(stop, apply=apply)

            self.video_server = start_video_api(state_fn, calibrate) if state_fn else None

            def run_capture():
                try:
                    if self.capture_fn is capture_soundcard:
                        self.capture_fn(source_id, pcm_q, stop, fmt)
                    else:
                        self.capture_fn(source_id, pcm_q, stop)
                except Exception as e:
                    if not stop.is_set():
                        self.error = f"Audio capture error: {e}"
                        broadcaster.ready.set()

            LOG.open()
            LOG.write(f"START format={self.out_fmt} source={source_id} port={self.port} "
                      f"speaker={speaker_ip} backlog={MAX_BACKLOG_S}s auto_resync={self.auto_resync}")
            self._workers = [
                threading.Thread(target=run_capture, daemon=True),
                threading.Thread(
                    target=encode_loop,
                    args=(pcm_q, broadcaster, stop, preset_state, fmt, self.out_fmt, self._ctrl),
                    daemon=True,
                ),
            ]
            for worker in self._workers:
                worker.start()
            if coordinator is not None:
                ready = broadcaster.ready.wait(5)
                error = self.error or broadcaster.error
                if error or not ready:
                    raise RuntimeError(error or "Audio encoder did not become ready")
                self._play_on_sonos(coordinator)
            threading.Thread(target=self._stats_loop, args=(stop, pcm_q, broadcaster), daemon=True).start()

    def _current_coordinator(self):
        if not self.speaker_ip:
            return None
        if self.speaker_uid:
            import soco
            if soco.SoCo(self.speaker_ip).uid != self.speaker_uid:
                raise RuntimeError("The speaker address changed. Refresh and select the room again.")
        return sonos_coordinator(self.speaker_ip)

    def _can_restart(self, coordinator, reason):
        if not owns_sonos_stream(coordinator, self._stream_uris):
            return False
        if reason in ("reconnect", "auto-pause"):
            try:
                state = coordinator.get_current_transport_info()["current_transport_state"]
                return state == "PLAYING" or (
                    reason == "reconnect" and state in ("STOPPED", "TRANSITIONING")
                    and self.broadcaster.fault_stop)
            except Exception:
                return False
        return True

    def _play_on_sonos(self, coordinator, *, refresh=False):
        self.server.allowed_clients = frozenset((self.speaker_ip, coordinator.ip_address))
        self._coordinator = coordinator
        host, port = self.server.server_address
        url = f"http://{host}:{port}{FORMATS[self.out_fmt]['path']}"
        if refresh:
            url += f"?r={int(time.monotonic() * 1000)}"
        self.broadcaster.source_changed = False
        self._stream_uris = {url}
        LOG.write(f"Sonos play_uri {url}")
        sonos_play(self.speaker_ip, url, self.out_fmt, coordinator=coordinator)

    def resync(self, new_fmt=None, reason="manual", *, session=None):
        """Prepare an encoder off to the side, then atomically commit the current session."""
        session = self.stop_event if session is None else session
        with self._operation_lock:
            if session is not self.stop_event or session.is_set() or self.server is None:
                return False
            if self.calibration is not None and self.calibration.busy:
                if reason in ("auto-pause", "reconnect"):
                    return False
                self.calibration.cancel("Calibration interrupted by a playback reset. Try again.")
            target_fmt = new_fmt if new_fmt in FORMATS else self.out_fmt
            if self.broadcaster.error:
                raise RuntimeError(self.broadcaster.error)
            pending = self._ctrl.get("reinit_req")
            if pending is not None:
                if not pending["ack"].is_set():
                    raise RuntimeError("The previous encoder reset is still closing. Try again shortly.")
                if self._ctrl.get("reinit_req") is pending:
                    self._ctrl["reinit_req"] = None
            coordinator = self._current_coordinator()
            if coordinator is not None:
                if reason == "reconnect" and self.broadcaster.receiving():
                    return False
                if not self._can_restart(coordinator, reason):
                    if reason in ("auto-pause", "reconnect"):
                        return False
                    raise RuntimeError("Could not confirm the current Sonos source. Stop and press Play to take over.")
            if session.is_set():
                return False

            req = {
                "fmt": target_fmt,
                "done": threading.Event(),
                "decision": threading.Event(),
                "ack": threading.Event(),
                "lock": threading.Lock(),
                "cancelled": False,
                "committed": False,
                "prepared": False,
                "out": None,
                "staged": None,
            }
            self._ctrl["reinit_req"] = req
            deadline = time.monotonic() + RESYNC_TIMEOUT_S
            while not req["done"].wait(0.05):
                if session is not self.stop_event or session.is_set():
                    _cancel_reinit(req)
                    return False
                if time.monotonic() >= deadline:
                    _cancel_reinit(req)
                    self.broadcaster.error = "Timed out resetting the audio encoder"
                    raise RuntimeError(self.broadcaster.error)
            if session is not self.stop_event or session.is_set():
                _cancel_reinit(req)
                return False
            if self.broadcaster.error:
                _cancel_reinit(req)
                raise RuntimeError(self.broadcaster.error)

            with req["lock"]:
                prepared = bool(req.get("prepared") and not req.get("cancelled"))
                staged = req.get("staged")
                staged_out = req.get("out")
            if not prepared or staged is None or staged_out is None:
                _cancel_reinit(req)
                raise RuntimeError(self.broadcaster.error or "Audio encoder reset was cancelled")
            if coordinator is not None:
                if not self._can_restart(coordinator, reason):
                    _cancel_reinit(req)
                    self._release_only = True
                    self.broadcaster.error = "Reset cancelled. Could not confirm the Sonos source or playback state."
                    return False

            try:
                with req["lock"]:
                    if req.get("cancelled") or session is not self.stop_event or session.is_set():
                        req["cancelled"] = True
                    else:
                        _, _, preamble, ready = staged.stream_info()
                        self.broadcaster.commit_reset(fmt=target_fmt, preamble=preamble, ready=ready,
                                                      mp3_rate=staged.mp3_rate)
                        _rebind_output(staged_out, self.broadcaster)
                        self.out_fmt = target_fmt
                        req["committed"] = True
                        req["decision"].set()
                if not req.get("committed"):
                    req["decision"].set()
                    if session is not self.stop_event or session.is_set():
                        return False
                    raise RuntimeError("Audio encoder reset was cancelled")
            except Exception:
                _cancel_reinit(req)
                raise

            # Only the resync thread publishes fmt/gen. An acknowledgement timeout
            # therefore cannot leave a late request able to mutate this session.
            if not req["ack"].wait(RESYNC_TIMEOUT_S):
                self.broadcaster.error = "Timed out waiting for the new audio encoder"
                raise RuntimeError(self.broadcaster.error)
            if session.is_set():
                return False
            if coordinator is not None:
                try:
                    # The group or source may have changed during encoder preparation.
                    coordinator = self._current_coordinator()
                    if not self._can_restart(coordinator, reason) or session.is_set():
                        self._release_only = True
                        self.broadcaster.error = "Playback changed during reset. Select Play to start again."
                        return False
                    self._play_on_sonos(coordinator, refresh=True)
                except Exception as e:
                    self.error = f"Could not restart Sonos playback: {e}"
                    if session is not self.stop_event or session.is_set():
                        return False
                    raise RuntimeError(self.error) from e
            if session is not self.stop_event or session.is_set():
                return False
            self._last_sync_at = time.monotonic()
            self._needs_resync = False
            LOG.write(f"RESYNC ({reason}) format={target_fmt}")
            if self.on_resync_cb is not None:
                try:
                    self.on_resync_cb(target_fmt, reason)
                except Exception as e:
                    LOG.write(f"RESYNC notification failed: {e}")
            return True

    def _stats_loop(self, stop, pcm_q, broadcaster):
        """Log stats once per second and trigger silent auto-resync during pauses when needed."""
        prev = dict(broadcaster.stats)
        coord = None
        last_sonos_state = None
        last_transport = None
        check_uri_at = 0.0
        retries = ReconnectPolicy()
        while not stop.wait(1.0):
            st = dict(broadcaster.stats)
            d = {k: st[k] - prev.get(k, 0) for k in st}
            prev = st
            sonos_state = None
            sonos = ""
            if self.speaker_ip:
                try:
                    if coord is None or time.monotonic() >= check_uri_at:
                        coord = self._current_coordinator()
                        check_uri_at = time.monotonic() + 3
                        generation = broadcaster.gen
                        uri = coord.get_current_media_info().get("uri", "")
                        if uri and generation == broadcaster.gen and not stop.is_set():
                            broadcaster.source_changed = normalize_uri(uri) not in self._stream_uris
                    info = coord.get_current_transport_info()
                    sonos_state = info.get("current_transport_state")
                    sonos = f" sonos={sonos_state}"
                except Exception as e:
                    sonos = f" sonos=? ({type(e).__name__})"
                    coord = None

            if stop.is_set():
                return
            now = time.monotonic()
            since_sync = now - self._last_sync_at
            broadcaster.transport_state = sonos_state
            if sonos_state:
                broadcaster.note_transport(last_transport, sonos_state, now)
                last_transport = sonos_state
            eligible = (self.auto_resync and self.speaker_ip
                        and (sonos_state == "PLAYING" or (sonos_state == "STOPPED" and broadcaster.fault_stop))
                        and not broadcaster.source_changed and not broadcaster.error
                        and not self.error and (not self.calibration or not self.calibration.busy))
            retry = retries.due(now, broadcaster.receiving(), eligible and since_sync >= 2,
                                fault=broadcaster.fault_stop)
            broadcaster.reconnect_attempts = retries.attempts
            if retry:
                LOG.write(f"RECONNECT attempt {retries.attempts}")
                try:
                    self.resync(reason="reconnect", session=stop)
                except Exception as exc:
                    LOG.write(f"RECONNECT failed: {exc}")
                continue
            if since_sync > 8.0:
                if broadcaster.dropped_since_sync_s >= 0.15:
                    self._needs_resync = True
                if last_sonos_state == "TRANSITIONING" and sonos_state == "PLAYING":
                    self._needs_resync = True
                if since_sync >= AUTO_RESYNC_PERIOD_S:
                    self._needs_resync = True
            if sonos_state:
                last_sonos_state = sonos_state

            rate = (self.fmt or {}).get("rate") or SAMPLE_RATE
            LOG.write(
                f"cap {d['cap_frames'] / rate:4.2f}s ({d['cap_blocks']} blk) sil {d['sil_blocks']} blk | "
                f"pushed {d['pushed_bytes'] / 1024:6.1f} KB, sent {d['sent_bytes'] / 1024:6.1f} KB | "
                f"queue {broadcaster.queued()} chunks, pcm_q {pcm_q.qsize()} | "
                f"trims {d['dropped_items']} overflows {d['overflows']} clock {d['clock_frames']:+d} drift {d['drift_drops']} | clients {broadcaster.count()}{sonos}"
            )

            if (
                self.auto_resync and broadcaster.receiving() and sonos_state == "PLAYING"
                and (self.calibration is None or not self.calibration.busy)
                and self._needs_resync
                and since_sync >= AUTO_RESYNC_COOLDOWN_S
                and self._ctrl.get("dry_silence_s", 0.0) >= AUTO_RESYNC_SILENCE_S
            ):
                LOG.write("AUTO-RESYNC latency during pause (silent resync)")
                try:
                    if not self.resync(reason="auto-pause", session=stop):
                        self._last_sync_at = time.monotonic()
                except Exception as e:
                    if not stop.is_set():
                        LOG.write(f"AUTO-RESYNC failed: {e}")
                        self._last_sync_at = time.monotonic()

    def stop(self):
        session = self.stop_event
        session.set()
        with self._operation_lock:
            if session is not self.stop_event:
                return
            LOG.write("STOP")
            if self.calibration is not None:
                self.calibration.cancel("Playback stopped during calibration.")
            req = self._ctrl.get("reinit_req")
            if req is not None:
                _cancel_reinit(req)
            self.broadcaster.ready.set()
            for srv in (self.server, self.video_server):
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
            self.server = self.video_server = None
            for worker in self._workers:
                if worker.ident is not None:
                    worker.join(timeout=1.0)
                if worker.is_alive():
                    LOG.write(f"Worker did not stop in time: {worker.name}")
            self._workers.clear()
            if self._coordinator is not None:
                if not self._release_only:
                    sonos_stop(self._coordinator, self._stream_uris)
                self._coordinator = None
            LOG.close()


# ---------------------------------------------------------------- Sonos

def find_speakers(timeout=5):
    """Keep distinct visible rooms even when their display names match."""
    import soco

    rooms = {}
    for zone in soco.discover(timeout=timeout) or ():
        try:
            if zone.is_visible:
                rooms[zone.uid] = (zone.player_name, zone.ip_address, zone.uid)
        except Exception as exc:
            LOG.write(f"Discovery failed: {type(exc).__name__}")
    return sorted(rooms.values(), key=lambda room: room[0].casefold())


def local_ip_towards(ip):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((ip, 1400))
        return s.getsockname()[0]
    finally:
        s.close()


def didl_for(url, title, mime):
    from xml.sax.saxutils import escape
    return (
        '<DIDL-Lite xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
        'xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/">'
        '<item id="-1" parentID="-1" restricted="1">'
        f'<dc:title>{escape(title)}</dc:title>'
        '<upnp:class>object.item.audioItem.musicTrack</upnp:class>'
        f'<res protocolInfo="http-get:*:{mime}:*">{escape(url)}</res>'
        '</item></DIDL-Lite>'
    )


def sonos_coordinator(speaker_ip):
    import soco

    return soco.SoCo(speaker_ip).group.coordinator


def sonos_play(speaker_ip, url, out_fmt=DEFAULT_FORMAT, *, coordinator=None):
    coord = coordinator if coordinator is not None else sonos_coordinator(speaker_ip)
    title = f"{APP_NAME} — {socket.gethostname()}"
    if out_fmt == "mp3":
        coord.play_uri(url, title=title, force_radio=True)
    else:
        coord.play_uri(url, meta=didl_for(url, title, FORMATS[out_fmt]["mime"]))


def normalize_uri(uri):
    return uri.replace("x-rincon-mp3radio:", "http:", 1)


def owns_sonos_stream(coordinator, stream_uris):
    try:
        uri = coordinator.get_current_media_info()["uri"]
        return normalize_uri(uri) in stream_uris
    except Exception:
        return False


def sonos_stop(coordinator, stream_uris):
    if owns_sonos_stream(coordinator, stream_uris):
        try:
            LOG.write("Sending Stop to Sonos for the current stream")
            coordinator.stop()
        except Exception as exc:
            LOG.write(f"Sonos Stop failed: {exc}")


def sonos_get_volume(speaker_ip):
    import soco
    return soco.SoCo(speaker_ip).group.volume


def sonos_set_volume(speaker_ip, value):
    import soco
    soco.SoCo(speaker_ip).group.volume = int(value)


# ---------------------------------------------------------------- GUI

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=APP_NAME)
    parser.add_argument(
        "--preset",
        choices=[key for key, _ in SOUND_CHOICES],
        default=None,
        help="Start with pure (Pure Digital), none (Clean Protected), vinyl or cassette",
    )
    parser.add_argument(
        "--format",
        dest="out_fmt",
        choices=list(FORMATS.keys()),
        default=None,
        help="Stream format: wav, flac, or mp3",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic seed for procedural analog artifacts",
    )
    args, _ = parser.parse_known_args(argv)
    return args


def main(argv=None):
    import tkinter as tk
    from tkinter import ttk, messagebox
    import studio_ui as ui

    cli_args = parse_args(argv)
    settings = load_settings()
    streamer = AudioStreamer()
    state = {
        "playing": False,
        "transition": None,
        "closing": False,
        "discovering": False,
        "started_at": 0.0,
        "sources": [],
        "speakers": [],
        "vol_job": None,
    }

    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    root.title(APP_NAME)
    root.resizable(False, False)

    def _log_callback_exception(exc, val, tb):
        log_event("CALLBACK ERROR\n" + "".join(traceback.format_exception(exc, val, tb)))

    root.report_callback_exception = _log_callback_exception
    scale = root.winfo_fpixels("1i") / 96
    accent = ui.MINT
    state.update(room_id="", undo=None, save_job=None, volume_seq=0, switch=False)
    save_error = tk.StringVar()
    def flush_settings():
        if state["save_job"]:
            root.after_cancel(state["save_job"])
            state["save_job"] = None
        try:
            save_settings(settings)
            save_error.set("")
        except OSError:
            save_error.set("Settings could not be saved. Check folder access.")

    def schedule_save():
        if state["save_job"]:
            root.after_cancel(state["save_job"])
        state["save_job"] = root.after(350, flush_settings)

    style = ui.theme(root)
    UI_COLORS = {
        "accent_hover": "#95efd5", "stop": "#b83739", "stop_hover": "#d74948",
        "disabled_bg": "#2b373c", "disabled_fg": ui.OFF, "ok": ui.MINT,
        "warn": ui.AMBER, "error": ui.RED, "idle": ui.SUB,
        "pin_off_bg": ui.BUTTON, "pin_off_hover": "#385158", "pin_off_fg": ui.TEXT,
    }

    BUTTON_FONT = ("Segoe UI", 10, "bold")
    # mode -> (text or None to keep the label, bg, hover bg, fg)
    BUTTON_MODES = {
        "play": ("▶ Play", accent, UI_COLORS["accent_hover"], ui.BASE),
        "stop": ("■ Stop", UI_COLORS["stop"], UI_COLORS["stop_hover"], "#FFFFFF"),
        "neutral": (None, UI_COLORS["pin_off_bg"], UI_COLORS["pin_off_hover"], UI_COLORS["pin_off_fg"]),
        "active": (None, accent, UI_COLORS["accent_hover"], ui.BASE),
    }

    class FlatButton(tk.Button):
        """Footer button: shared geometry for all footer buttons, ttk-like .state(), color modes."""

        def __init__(self, master, mode="neutral", text="", **kw):
            self._mode = mode
            self._label = text
            self._enabled = True
            super().__init__(
                master, font=BUTTON_FONT, relief="flat", borderwidth=0,
                highlightthickness=1, highlightbackground=ui.PANEL, cursor="hand2",
                padx=12, pady=5, text=text, **kw,
            )
            self._apply()

        def set_mode(self, mode, text=None):
            self._mode = mode
            if text is not None:
                self._label = text
            self._apply()

        def state(self, spec):
            if "disabled" in spec:
                self._enabled = False
                self.config(state="disabled")
            if "!disabled" in spec:
                self._enabled = True
                self.config(state="normal")
            self._apply()

        def _apply(self):
            text, bg, hover, fg = BUTTON_MODES[self._mode]
            if text is None:
                text = self._label
            if not self._enabled:
                bg = hover = UI_COLORS["disabled_bg"]
                fg = UI_COLORS["disabled_fg"]
                cursor = "arrow"
            else:
                cursor = "hand2"
            self.config(
                text=text, background=bg, foreground=fg,
                activebackground=hover, activeforeground=fg,
                disabledforeground=UI_COLORS["disabled_fg"], cursor=cursor,
            )

    canvas = tk.Canvas(
        root, background=ui.BASE, highlightthickness=0, borderwidth=0
    )
    vbar = ttk.Scrollbar(root, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vbar.set)
    canvas.grid(row=0, column=0, sticky="nsew")
    root.rowconfigure(0, weight=1)
    root.columnconfigure(0, weight=1)
    compact = root.winfo_screenwidth() / scale < 985
    margin = round(16 * scale)
    desk = ttk.Frame(canvas, style="Base.TFrame", padding=(margin, margin, margin, 0))
    desk.columnconfigure(0, weight=1)
    if not compact:
        desk.columnconfigure(1, weight=1, minsize=round(395*scale))
    header = ui.DeviceHeader(desk, compact)
    header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
    meters = ui.MeterPanel(desk, lambda: streamer._ctrl.get("meter") if state["playing"] else None, scale)
    meters.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 12))
    left = ttk.Frame(desk, padding=margin)
    left.grid(row=2, column=0, sticky="nsew", padx=(0, 0 if compact else 6))
    left.columnconfigure(0, weight=1)
    ttk.Label(left, text="PLAYBACK", style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 10))
    frm = ttk.Frame(left)
    frm.grid(row=1, column=0, sticky="ew")
    frm.columnconfigure(1, weight=1)
    content_window = canvas.create_window((0, 0), window=desk, anchor="nw")

    # Keep playback controls accessible when the settings need to scroll.
    footer = ttk.Frame(root, padding=(18, 10, 18, 14))
    footer.grid(row=1, column=0, columnspan=2, sticky="ew")
    footer.columnconfigure((0, 1), weight=1, uniform="playback")

    def fit_window():
        root.update_idletasks()
        w = max(round((465 if compact else 915) * scale), desk.winfo_reqwidth(), footer.winfo_reqwidth())
        h = desk.winfo_reqheight()
        max_h = max(180, root.winfo_screenheight() - footer.winfo_reqheight() - 120)
        canvas.configure(width=w, height=min(h, max_h), scrollregion=(0, 0, w, h))
        canvas.itemconfigure(content_window, width=w)
        if h > max_h:
            vbar.grid(row=0, column=1, sticky="ns")
        else:
            vbar.grid_remove()
            canvas.yview_moveto(0)

    def on_wheel(event):
        if desk.winfo_reqheight() > canvas.winfo_height():
            canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), "units")

    # The Windows ttk binding changes even a closed selector while the
    # user is only scrolling past it. The open list has its own bindings.
    root.unbind_class("TCombobox", "<MouseWheel>")
    root.bind("<MouseWheel>", on_wheel)

    def reveal_control(event):
        widget = event.widget
        if not str(widget).startswith(str(desk) + "."):
            return
        y = widget.winfo_rooty() - canvas.winfo_rooty()
        if y < 0 or y + widget.winfo_height() > canvas.winfo_height():
            canvas.yview_moveto((widget.winfo_rooty() - desk.winfo_rooty() - 12) / max(desk.winfo_height(), 1))
    root.bind("<FocusIn>", reveal_control, add="+")
    source_var = tk.StringVar()
    source_box = ttk.Combobox(frm, textvariable=source_var, state="readonly", width=39)
    source_box.grid(row=0, column=1, columnspan=2, sticky="ew", pady=(0, 6))
    ttk.Label(frm, text="Audio source", style="Field.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 14), pady=(0, 6))

    speaker_var = tk.StringVar()
    speaker_box = ttk.Combobox(frm, textvariable=speaker_var, state="readonly", width=29)
    speaker_box.grid(row=1, column=1, sticky="ew", pady=(0, 6))
    ttk.Label(frm, text="Sonos speaker", style="Field.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 14), pady=(0, 6))
    refresh_btn = ttk.Button(frm, text="↻ Refresh")
    refresh_btn.grid(row=1, column=2, sticky="ew", padx=(6, 0), pady=(0, 6))

    fmt_keys = list(FORMATS)
    fmt_saved = cli_args.out_fmt or settings.get("format", DEFAULT_FORMAT)
    fmt_saved = fmt_saved if fmt_saved in FORMATS else DEFAULT_FORMAT
    fmt_var = tk.StringVar(value=FORMATS[fmt_saved]["label"])
    fmt_box = ttk.Combobox(
        frm,
        textvariable=fmt_var,
        state="readonly",
        width=39,
        values=[FORMATS[k]["label"] for k in fmt_keys],
    )
    fmt_box.grid(row=2, column=1, columnspan=2, sticky="ew", pady=(0, 6))
    ttk.Label(frm, text="Stream format", style="Field.TLabel").grid(row=2, column=0, sticky="w", padx=(0, 14), pady=(0, 6))

    saved_preset = cli_args.preset or settings.get("preset", "none")
    if cli_args.preset:
        settings.pop("active_sound", None)
        settings.pop("sound_controls", None)
    if saved_preset not in dict(SOUND_CHOICES):
        saved_preset = "none"
    dither_var = tk.BooleanVar(value=settings.get("flac_dither", True))
    preset_state = {"preset": saved_preset, "seed": int(cli_args.seed), "flac_dither": dither_var.get()}
    preset_state["tuning"] = Tuning.load(settings.get("sound_controls"))
    ttk.Separator(frm).grid(row=5, column=0, columnspan=3, sticky="ew", pady=(7, 9))
    levels = ttk.Frame(frm)
    levels.grid(row=6, column=0, columnspan=3, sticky="ew")
    levels.columnconfigure(0, weight=1)
    ttk.Label(levels, text="Sonos group volume", style="Field.TLabel").grid(row=0, column=0, sticky="w")
    vol_var = tk.IntVar(value=20)
    vol_label = ttk.Label(levels, text="--", style="Accent.TLabel")
    vol_label.grid(row=0, column=1, sticky="e")
    vol_scale = ttk.Scale(levels, from_=0, to=100, orient="horizontal", variable=vol_var, length=160)
    vol_scale.grid(row=1, column=0, sticky="ew", padx=(0, 12), pady=(4, 0))
    vol_nudge = ttk.Frame(levels)
    vol_nudge.grid(row=1, column=1, sticky="e", pady=(4, 0))

    # --- Chrome video delay (saved per stream format)
    def active_room():
        return state["room_id"]

    def current_profile(fmt):
        return stream_settings.profile(settings, active_room(), fmt)

    def delay_for(fmt):
        item = current_profile(fmt)
        return (item["base_ms"] + item["offset_ms"]) / 1000

    def current_fmt():
        label = fmt_var.get()
        for k in fmt_keys:
            if FORMATS[k]["label"] == label:
                return k
        return DEFAULT_FORMAT

    delay_saved = delay_for(fmt_saved)
    shared = {
        "video_on": bool(settings.get("video_on", True)),
        "delay_ms": round(delay_saved * 1000),
        "format": fmt_saved,
        "base_ms": None, "offset_ms": 0, "room": "",
    }

    ttk.Separator(levels).grid(row=2, column=0, columnspan=2, sticky="ew", pady=9)
    video_on_var = tk.BooleanVar(value=shared["video_on"])
    ttk.Checkbutton(levels, text="Chrome video sync", variable=video_on_var).grid(row=3, column=0, sticky="w")
    delay_var = tk.DoubleVar(value=delay_saved)
    delay_label = ttk.Label(levels, text=f"{round(delay_saved * 1000)} ms", style="Accent.TLabel")
    delay_label.grid(row=3, column=1, sticky="e")
    advanced = ttk.Frame(levels)
    advanced.columnconfigure(0, weight=1)
    delay_scale = ttk.Scale(
        advanced, from_=0, to=VIDEO_DELAY_MAX, orient="horizontal", variable=delay_var, length=160
    )
    delay_scale.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(4, 0))
    nudge = ttk.Frame(levels)
    nudge.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(5, 0))
    levels.rowconfigure(5, minsize=round(39 * scale))
    ext_var = tk.StringVar(value="Original video · Start playback to sync.")
    ttk.Label(levels, textvariable=ext_var, style="Hint.TLabel", wraplength=int(370 * scale)).grid(
        row=5, column=0, columnspan=2, sticky="w", pady=(4, 0)
    )

    auto_resync_var = tk.BooleanVar(value=bool(settings.get("auto_resync", True)))
    ttk.Checkbutton(
        advanced, text="Auto-reconnect and reset during quiet gaps", variable=auto_resync_var
    ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))
    play_btn = FlatButton(footer, mode="play")
    play_btn.grid(row=1, column=0, sticky="ew", padx=(0, 4))
    resync_btn = FlatButton(footer, mode="neutral", text="Reset buffer")
    resync_btn.grid(row=1, column=1, sticky="ew", padx=(4, 4))
    resync_btn.state(["disabled"])

    pin_state = {"on": bool(settings.get("topmost", False))}

    def paint_pin():
        pin_btn.set_mode(
            "active" if pin_state["on"] else "neutral",
            "PIN ✓" if pin_state["on"] else "PIN",
        )

    def on_pin_toggle():
        pin_state["on"] = not pin_state["on"]
        root.attributes("-topmost", pin_state["on"])
        settings["topmost"] = pin_state["on"]
        schedule_save()
        paint_pin()
        set_status(
            "Pinned · window stays on top." if pin_state["on"] else "Unpinned.",
            "ok" if pin_state["on"] else "idle",
        )

    pin_btn = FlatButton(
        footer, mode="active" if pin_state["on"] else "neutral",
        text="PIN ✓" if pin_state["on"] else "PIN",
        command=on_pin_toggle, width=8,
    )
    pin_btn.grid(row=1, column=2, sticky="e", padx=(10, 0))
    root.attributes("-topmost", pin_state["on"])

    footer.rowconfigure(2, minsize=round(43 * scale))
    status_var = tk.StringVar(value="Searching for Sonos speakers...")
    status_row = ttk.Frame(footer)
    status_row.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 0))
    status_dot = tk.Canvas(
        status_row, width=10, height=10, highlightthickness=0,
        background=style.lookup("TFrame", "background"),
    )
    status_dot.pack(side="left", padx=(0, 6))
    dot_circle = status_dot.create_oval(1, 1, 9, 9, fill=accent, outline="")
    status_label = ttk.Label(
        status_row, textvariable=status_var, style="Status.TLabel", wraplength=int(352 * scale)
    )
    status_label.pack(side="left", fill="x", expand=True)

    STATUS_TONES = {
        "ok": UI_COLORS["ok"], "warn": UI_COLORS["warn"], "error": UI_COLORS["error"],
        "info": accent, "idle": UI_COLORS["idle"],
    }

    def set_status(text, tone="info"):
        status_var.set(text)
        color = STATUS_TONES.get(tone, accent)
        status_label.config(foreground=color)
        status_dot.itemconfigure(dot_circle, fill=color)

    def fmt_name():
        return current_fmt().upper()

    error_label = ttk.Label(footer, textvariable=save_error, foreground=ui.RED, wraplength=int(370 * scale))
    def display_save_error(*_):
        if save_error.get():
            error_label.grid(row=3, column=0, columnspan=3)
        else:
            error_label.grid_remove()
    save_error.trace_add("write", display_save_error)
    profile_label = tk.StringVar()
    ttk.Label(levels, textvariable=profile_label, style="Hint.TLabel").grid(
        row=6, column=0, columnspan=2, sticky="w")
    diagnostic = tk.StringVar()
    advanced_btn = ttk.Button(levels, text="Advanced & diagnostics")
    advanced_btn.grid(row=7, column=0, sticky="w", pady=(6, 0))
    undo_btn = ttk.Button(levels, text="Undo measurement", state="disabled")
    undo_btn.grid(row=7, column=1, sticky="e", pady=(6, 0))

    def toggle_advanced():
        if advanced.winfo_manager():
            advanced.grid_remove()
            advanced_btn.config(text="Advanced & diagnostics")
        else:
            advanced.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(6, 0))
            advanced_btn.config(text="Hide advanced settings")
            update_report()
        fit_window()

    advanced_btn.config(command=toggle_advanced)
    ttk.Label(advanced, textvariable=diagnostic, wraplength=int(364 * scale)).grid(
        row=2, column=0, columnspan=2, sticky="w")

    def copy_report():
        update_report()
        root.clipboard_clear()
        root.clipboard_append(diagnostic.get())
        set_status("Diagnostics copied.", "ok")

    ttk.Button(advanced, text="Copy report", command=copy_report).grid(row=3, column=0, sticky="w")
    ttk.Button(advanced, text="Show device names", command=lambda: messagebox.showinfo(
        APP_NAME, source_var.get() + "\n" + speaker_var.get(), parent=root)).grid(row=3, column=1, sticky="e")

    def api_state():
        job = streamer.calibration
        calibration = job.snapshot() if job else {"status": "idle"}
        if job:
            calibration.update(job_id=job.job_id, phase=job.phase, apply=job.apply)
            if calibration["status"] in ("measured", "applying"):
                calibration["status"] = "running"
        connected = bool(state["playing"] and not state["switch"] and not streamer.stop_event.is_set()
                         and not streamer.error and not streamer.broadcaster.error and streamer.broadcaster.receiving())
        phase = state["transition"] or "stopped"
        if state["playing"]:
            phase = "streaming" if connected else ("reconnecting" if state["last_client"] else "starting")
        if streamer.error or streamer.broadcaster.error:
            phase = "error"
        return {
            "app": "SonosStreamFixed160", "version": APP_VERSION, "phase": phase,
            "session": streamer._ctrl.get("session"), "generation": streamer.broadcaster.gen,
            "room": shared["room"], "format": shared["format"], "preset": preset_state["preset"],
            "calibration": calibration, "loopback": bool(streamer.fmt.get("loopback")),
            "can_calibrate": bool(connected and streamer.fmt.get("loopback") and not (job and job.busy)
                                  and not (streamer._calibration_worker and streamer._calibration_worker.is_alive())),
            "playing": connected, "video_delay_enabled": shared["video_on"] and connected,
            "video_delay_ms": shared["delay_ms"], "base_ms": shared["base_ms"], "offset_ms": shared["offset_ms"],
        }

    def chrome_status():
        server = streamer.video_server
        if not server:
            return "Chrome sync unavailable" if state["playing"] else "Original video"
        if not streamer.broadcaster.receiving() or not shared["video_on"] or not shared["delay_ms"]:
            return "Chrome · Original video"
        if time.monotonic() - server.last_api_hit >= 4:
            return "Chrome · No recent extension report"
        return {"rendering": "Chrome · Delayed video " + server.buffer_size,
                "buffering": "Chrome · Buffering", "unsupported": "Chrome · Capture unavailable",
                "idle": "Chrome · Original video"}[server.video_report]

    def update_report():
        stats = streamer.broadcaster.stats
        info = api_state()
        preset = preset_state["preset"]
        model = dict(SOUND_CHOICES)[preset]
        if preset in PRESET_CONFIGS and preset != "none":
            cfg = PRESET_CONFIGS[preset]
            tuning = preset_state["tuning"]
            wow = cfg.wow_pct * tuning.motion * tuning.intensity / 10000
            model += f" | HP {cfg.hpf_hz:g} Hz | LP {cfg.lpf_hz:g} Hz | Wow {wow:.3g}%"
            model += f" | Trim {tuning.trim:+d} dB"
        if shared["format"] == "flac":
            model += " | Dither " + ("on" if preset != PURE and dither_var.get() else "off")
        diagnostic.set(f"{model}\n{APP_NAME} | {info['phase']} | {fmt_name()} | {streamer.fmt.get('rate', '-')} Hz\n"
                       f"Trims {stats['dropped_items']} | Drops {stats['drift_drops']} | Clock {stats['clock_frames']:+d} frames\n"
                       f"Capture gaps {streamer.fmt.get('discontinuities', 0)} | Last reconnect {state.get('reconnected', '-')}\n{chrome_status()} | "
                       f"Measurement {info['calibration']['status']}")

    def show_delay(value):
        item = current_profile(shared["format"])
        ms = round(value * 1000)
        delay_var.set(value)
        measured = item.get("source") == "measured"
        shared.update(delay_ms=ms, base_ms=item["base_ms"] if measured else None, offset_ms=item["offset_ms"])
        delay_label.config(text=f"{ms} ms")
        label = "Measured" if measured else "Base"
        profile_label.set(f"{label} {item['base_ms']} ms   ·   Adjustment {item['offset_ms']:+d} ms")

    def clear_undo():
        state["undo"] = None
        undo_btn.state(["disabled"])

    def apply_delay(value):
        if state["switch"] or not video_on_var.get():
            show_delay(shared["delay_ms"] / 1000)
            return
        if not active_room():
            return
        if state["playing"] and streamer.calibration and streamer.calibration.busy:
            streamer.calibration.cancel("Manual delay selected.")
        fmt = shared["format"]
        ms = max(0, min(5000, round(value * 1000)))
        item = current_profile(fmt)
        item["offset_ms"] = ms - item["base_ms"]
        if item["source"] == "default":
            item["source"] = "manual"
        stream_settings.store(settings, active_room(), fmt, item)
        clear_undo()
        show_delay(ms / 1000)
        schedule_save()

    def undo_measurement():
        if state["undo"] and not (streamer.calibration and streamer.calibration.busy):
            item, enabled = state["undo"]
            stream_settings.store(settings, active_room(), shared["format"], item)
            show_delay(delay_for(shared["format"]))
            video_on_var.set(enabled)
            clear_undo()
            set_status("Previous delay restored.", "ok")

    undo_btn.config(command=undo_measurement)

    def apply_calibration():
        job = streamer.calibration
        if not job or job.snapshot()["status"] != "measured":
            return
        if not streamer.broadcaster.receiving() or state["switch"]:
            job.cancel("Speaker disconnected. Previous delay kept.")
            return
        ms = job.claim()
        if ms is None:
            return
        if job.apply:
            fmt = shared["format"]
            state["undo"] = (current_profile(fmt), video_on_var.get())
            undo_btn.state(["!disabled"])
            stream_settings.store(settings, active_room(), fmt, {
                "base_ms": ms, "offset_ms": 0, "source": "measured",
                "date": datetime.now().isoformat(timespec="seconds")})
            show_delay(ms / 1000)
            video_on_var.set(True)
            flush_settings()
        job.mark_applied()

    def measure():
        job = streamer.calibration
        if job and job.busy:
            job.cancel("Measurement cancelled.")
        elif messagebox.askokcancel("Measure delay", "Pause other audio. Place the Windows microphone near Sonos. "
                                    "Three tones will play over about 20 seconds.", parent=root):
            try:
                if api_state()["can_calibrate"]:
                    streamer.start_calibration(streamer.stop_event)
                else:
                    set_status("Wait for system audio to reach Sonos.", "warn")
            except RuntimeError as exc:
                set_status(str(exc), "error")
        update_controls()

    def update_controls():
        info = api_state()
        job = info["calibration"]
        busy = job["status"] == "running"
        measure_btn.configure(text="Cancel" if busy else "Measure delay")
        measure_btn.state(["!disabled"] if busy or info["can_calibrate"] else ["disabled"])
        hint = chrome_status()
        if busy:
            hint = job["phase"] + " · Windows microphone"
        elif job["status"] == "error":
            hint = job["message"]
        elif state["playing"] and not info["loopback"]:
            hint += " · Measure requires system audio"
        if ext_var.get() != hint:
            ext_var.set(hint)
            root.after_idle(fit_window)
        if advanced.winfo_manager():
            update_report()

    def on_delay_scale(*_):
        apply_delay(delay_var.get())

    def nudge_delay(step):
        apply_delay(delay_var.get() + step)

    def on_video_toggle(*_):
        if not video_on_var.get() and streamer.calibration and streamer.calibration.busy:
            streamer.calibration.cancel("Video sync disabled.")
        shared["video_on"] = bool(video_on_var.get())
        settings["video_on"] = shared["video_on"]
        schedule_save()
        enabled = shared["video_on"] and active_room()
        for widget in (delay_scale, *nudge.winfo_children(), *fine.winfo_children()):
            if widget is not measure_btn:
                widget.state(["!disabled"] if enabled else ["disabled"])

    fine = ttk.Frame(advanced)
    fine.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(8, 0))
    ttk.Label(fine, text="Fine sync").pack(side="left")
    for step in (-10, -5, 5, 10):
        ttk.Button(fine, text=f"{step:+d} ms", width=8, style="Nudge.TButton",
                   command=lambda ms=step: nudge_delay(ms / 1000)).pack(side="left", padx=(4, 0))

    def set_dither():
        settings["flac_dither"] = preset_state["flac_dither"] = dither_var.get()
        schedule_save()
        update_report()

    dither_btn = ttk.Checkbutton(advanced, text="FLAC silence protection (adds dither)",
                                variable=dither_var, command=set_dither)
    dither_btn.grid(row=5, column=0, columnspan=2, sticky="w", pady=(4, 0))

    def refresh_sound_mode():
        pid = preset_state["preset"]
        fmt = shared["format"]
        sound.description.config(text="Previewing Clean Protected. Select Return to mix to hear your settings."
                                 if sound.selection is not None else sound_description(pid, fmt))
        dither_btn.state(["!disabled"] if fmt == "flac" and pid != PURE else ["disabled"])
        if pid == PURE:
            dither_btn.grid_remove()
        else:
            dither_btn.grid()
        if advanced.winfo_manager():
            update_report()
        root.after_idle(fit_window)

    for text, step in (("−0.1 s", -0.1), ("−0.05 s", -0.05), ("+0.05 s", 0.05), ("+0.1 s", 0.1)):
        ttk.Button(nudge, text=text, width=8, style="Nudge.TButton", command=lambda s=step: nudge_delay(s)).pack(
            side="left", padx=(3, 0)
        )

    measure_btn = ttk.Button(nudge, text="Measure delay", command=measure, state="disabled")
    measure_btn.pack(side="right", padx=(8, 0))
    def save_format(fmt):
        clear_undo()
        shared["format"] = fmt
        settings["format"] = fmt
        refresh_sound_mode()
        schedule_save()
        show_delay(delay_for(fmt))

    def on_fmt_change(*_):
        fmt = current_fmt()
        if state["playing"]:
            request_resync(fmt)
        else:
            save_format(fmt)

    fmt_box.bind("<<ComboboxSelected>>", on_fmt_change)
    delay_scale.config(command=on_delay_scale)
    video_on_var.trace_add("write", on_video_toggle)
    on_video_toggle()

    def change_sound(pid, tuning, persist):
        if streamer.calibration and streamer.calibration.busy:
            streamer.calibration.cancel("Sound changed. Measure again.")
        previous = preset_state["preset"]
        preset_state.update(preset=pid, tuning=tuning)
        if persist:
            settings["preset"] = pid
            schedule_save()
        if previous != pid or not persist:
            refresh_sound_mode()
        elif advanced.winfo_manager():
            update_report()

    sound = ui.SoundPanel(desk, PRESET_CONFIGS, SOUND_CHOICES, settings, saved_preset, change_sound, scale)
    sound.grid(row=3 if compact else 2, column=0 if compact else 1, sticky="nsew",
               padx=(0 if compact else 6, 0), pady=(10 if compact else 0, 0))
    if not compact:
        sound.editor.grid()
        root.update_idletasks()
        sound.rowconfigure(3, minsize=sound.editor.winfo_reqheight())
        if saved_preset in (PURE, "none"):
            sound.editor.grid_remove()
    refresh_sound_mode()

    def on_auto_resync_toggle(*_):
        val = bool(auto_resync_var.get())
        streamer.auto_resync = val
        settings["auto_resync"] = val
        schedule_save()

    auto_resync_var.trace_add("write", on_auto_resync_toggle)

    def request_resync(fmt=None):
        if not state["playing"]:
            return
        session = streamer.stop_event
        state["switch"] = True
        if streamer.calibration is not None:
            streamer.calibration.cancel("Calibration interrupted by a playback reset. Try again.")
        resync_btn.state(["disabled"])
        fmt_box.state(["disabled"])
        reason = "format-switch" if fmt else "manual"
        status = f"Switching format to {fmt.upper()}" if fmt else f"Resetting {fmt_name()} buffer"
        set_status(f"{status}...")

        def finished(ok, error):
            if not state["playing"] or session is not streamer.stop_event:
                return
            state["switch"] = False
            state["confirmed"] = False
            resync_btn.state(["!disabled"])
            fmt_box.state(["!disabled", "readonly"])
            if not ok:
                fmt_var.set(FORMATS[streamer.out_fmt]["label"])
                set_status(f"Could not reset playback: {error or 'the session ended'}", "error")
                return
            if fmt:
                save_format(fmt)
            set_status("Buffer reset. Waiting for audio delivery...")

        def work():
            try:
                ok = streamer.resync(new_fmt=fmt, reason=reason, session=session)
            except Exception as e:
                root.after(0, finished, False, str(e))
            else:
                root.after(0, finished, ok, None)

        threading.Thread(target=work, daemon=True).start()

    resync_btn.config(command=request_resync)

    def on_streamer_resync(target_fmt, reason):
        if reason in ("auto-pause", "reconnect"):
            session = streamer.stop_event

            def update_status():
                if state["playing"] and session is streamer.stop_event:
                    state["confirmed"] = False
                    set_status("Automatic reset. Waiting for audio delivery...")

            root.after(0, update_status)

    # --- audio sources
    def load_sources():
        try:
            state["sources"] = list_sources()
        except Exception as e:
            set_status(f"Could not list audio sources: {e}", "error")
            return
        labels = [s[1] for s in state["sources"]]
        source_box["values"] = labels
        index = select_source_index(
            state["sources"], settings.get("source_id"), settings.get("source_label")
        )
        if index >= 0:
            source_box.current(index)
        else:
            source_var.set("")

    # --- Sonos discovery
    def discover():
        load_sources()
        state["discovering"] = True
        refresh_btn.state(["disabled"])
        play_btn.state(["disabled"])
        set_status("Searching for Sonos speakers…")

        def work():
            try:
                found = find_speakers()
                err = None
            except Exception as e:
                found, err = [], e
            root.after(0, lambda: discovered(found, err))

        threading.Thread(target=work, daemon=True).start()

    def discovered(found, err):
        state["discovering"] = False
        refresh_btn.state(["!disabled"])
        play_btn.state(["!disabled"])
        state["speakers"] = found
        stream_settings.migrate(settings, found)
        names = [name for name, _, _ in found]
        labels = [name if names.count(name) == 1 else f"{name} ({uid[-8:]})" for name, _, uid in found]
        speaker_box["values"] = labels
        if err or not found:
            speaker_var.set("")
            on_speaker_change()
            play_btn.state(["disabled"])
            set_status("No speakers found. Check Wi-Fi and select Refresh.", "warn")
            return
        selected = state["room_id"] or settings.get("speaker_id")
        index = select_room_index(found, selected, settings.get("speaker"))
        if index < 0:
            speaker_var.set("")
            on_speaker_change()
            set_status("Select a Sonos room before playback.", "warn")
            schedule_save()
            return
        speaker_box.current(index)
        set_status("Ready · Select Play to stream.", "ok")
        on_speaker_change()
        schedule_save()

    def current_speaker_ip():
        index = speaker_box.current()
        return state["speakers"][index][1] if 0 <= index < len(state["speakers"]) else None

    volume_lock = threading.Lock()
    def volume_result(seq, value, failed):
        if seq != state["volume_seq"]:
            return
        if value is not None:
            vol_var.set(value)
            vol_label.config(text=f"{value}%")
        if failed:
            set_status("Could not change volume. Check the speaker.", "error")

    def volume_request(ip, seq, value=None):
        failed = False
        with volume_lock:
            if seq != state["volume_seq"]:
                return
            try:
                if value is not None:
                    sonos_set_volume(ip, value)
                    return
            except Exception:
                failed = True
            try:
                actual = sonos_get_volume(ip)
            except Exception:
                actual = None
        root.after(0, volume_result, seq, actual, failed)

    def invalidate_volume():
        state["volume_seq"] += 1
        if state["vol_job"]:
            root.after_cancel(state["vol_job"])
            state["vol_job"] = None
        return state["volume_seq"]

    def on_speaker_change(*_):
        seq = invalidate_volume()
        ip = current_speaker_ip()
        state["room_id"] = state["speakers"][speaker_box.current()][2] if ip else ""
        shared["room"] = speaker_var.get()
        header.select(ip, state["room_id"])
        clear_undo()
        show_delay(delay_for(shared["format"]))
        on_video_toggle()
        vol_label.config(text="--")
        if ip:
            threading.Thread(target=volume_request, args=(ip, seq), daemon=True).start()

    def on_volume(*_):
        value = int(vol_var.get())
        vol_label.config(text=f"{value}%")
        seq = invalidate_volume()
        ip = current_speaker_ip()
        if ip:
            state["vol_job"] = root.after(150, lambda: threading.Thread(
                target=volume_request, args=(ip, seq, value), daemon=True).start())

    def nudge_volume(step):
        if vol_label.cget("text") == "--":
            set_status("Wait for the speaker volume or use the slider.", "warn")
            return
        v = min(max(int(round(vol_var.get())) + step, 0), 100)
        vol_var.set(v)
        on_volume()

    for text, step in (("−5", -5), ("−1", -1), ("+1", 1), ("+5", 5)):
        ttk.Button(vol_nudge, text=text, width=4, style="Nudge.TButton", command=lambda s=step: nudge_volume(s)).pack(
            side="left", padx=(3, 0)
        )

    # --- start / stop
    def toggle():
        if state["playing"]:
            stop_playback()
        else:
            start_playback()

    def start_playback():
        if state["discovering"]:
            return
        ip = current_speaker_ip()
        idx = source_box.current()
        if not ip or idx < 0:
            set_status("Select both an audio source and a speaker.", "warn")
            return
        source_id, source_label = state["sources"][idx]
        room = speaker_var.get()
        speaker_uid = active_room()
        fmt = current_fmt()
        auto_resync = bool(auto_resync_var.get())
        state["transition"] = "starting"
        for widget in (play_btn, resync_btn, source_box, speaker_box, refresh_btn, fmt_box):
            widget.state(["disabled"])
        set_status("Starting...")

        def work():
            try:
                streamer.start(
                    source_id,
                    state_fn=api_state,
                    preset_state=preset_state,
                    out_fmt=fmt,
                    auto_resync=auto_resync,
                    on_resync=on_streamer_resync,
                    speaker_ip=ip,
                    speaker_uid=speaker_uid,
                )
            except Exception as e:
                streamer.stop()
                root.after(0, failed, str(e))
            else:
                root.after(0, started, source_id, source_label, room)

        threading.Thread(target=work, daemon=True).start()

    def started(source_id, source_label, room):
        state.update(
            playing=True,
            room=room,
            transition=None,
            started_at=time.time(),
            last_client=0.0,
            warned=False,
            confirmed=False, reconnected="-",
        )
        if state["closing"]:
            stop_playback()
            return
        settings.update(source_id=source_id, source_label=source_label, speaker=room, speaker_id=active_room())
        show_delay(delay_for(shared["format"]))
        schedule_save()
        play_btn.set_mode("stop")
        play_btn.state(["!disabled"])
        resync_btn.state(["!disabled"])
        fmt_box.state(["!disabled", "readonly"])
        set_status(f'Playing on "{speaker_var.get()}" ({fmt_name()}).', "ok")
        watchdog(streamer.stop_event)

    def enable_start_controls():
        for widget in (source_box, speaker_box, fmt_box):
            widget.state(["!disabled", "readonly"])
        for widget in (play_btn, refresh_btn):
            widget.state(["!disabled"])

    def failed(error):
        state["transition"] = None
        if state["closing"]:
            root.destroy()
            return
        enable_start_controls()
        resync_btn.state(["disabled"])
        set_status(f"Failed to start: {error}", "error")

    def stop_playback(status="Stopped.", tone="idle"):
        state.update(playing=False, transition="stopping", switch=False)
        measure_btn.state(["disabled"])
        for widget in (play_btn, resync_btn, fmt_box):
            widget.state(["disabled"])
        ext_var.set("Original video · Start playback to sync.")
        set_status("Stopping...")

        def stopped():
            state["transition"] = None
            if state["closing"]:
                root.destroy()
                return
            play_btn.set_mode("play")
            fmt_var.set(FORMATS[shared["format"]]["label"])
            enable_start_controls()
            set_status(status, tone)

        def work():
            streamer.stop()
            root.after(0, stopped)

        threading.Thread(target=work, daemon=True).start()

    def watchdog(session):
        if not state["playing"] or session is not streamer.stop_event:
            return
        err = streamer.error or getattr(streamer.broadcaster, "error", None)
        if err:
            stop_playback(err, "error")
            return
        now = time.time()
        if streamer.broadcaster.receiving():
            if state["warned"]:
                state["reconnected"] = datetime.now().strftime("%H:%M:%S")
            state["last_client"] = now
            if (state["warned"] or not state.get("confirmed")) and not state["switch"]:
                set_status(f'Playing · {speaker_var.get()} · {fmt_name()}', "ok")
                state.update(warned=False, confirmed=True)
        elif not state["switch"]:
            if streamer.calibration and streamer.calibration.busy:
                streamer.calibration.cancel("Sonos disconnected. Previous delay kept.")
            state["warned"] = True
            if streamer.broadcaster.source_changed:
                set_status("Sonos changed source. Select Stop to end this session.", "warn")
            elif streamer.broadcaster.transport_state in ("PAUSED_PLAYBACK", "STOPPED") and not (
                    streamer.broadcaster.fault_stop and streamer.auto_resync
                    and streamer.broadcaster.reconnect_attempts < len(ReconnectPolicy.delays)):
                set_status("Sonos paused or stopped. Resume on Sonos or select Reset buffer.", "warn")
            elif not streamer.auto_resync:
                set_status("Waiting for Sonos. Select Reset buffer to reconnect.", "warn")
            elif streamer.broadcaster.reconnect_attempts == len(ReconnectPolicy.delays):
                set_status("Last reconnect attempt. If playback stays silent, select Reset buffer.", "warn")
            elif state["last_client"]:
                set_status("Reconnecting · Video sync suspended", "warn")
            elif now - state["started_at"] > 20:
                set_status("No audio request from Sonos. Check Wi-Fi and Windows Firewall.", "error")
            else:
                set_status("Waiting for Sonos to receive audio...")
        apply_calibration()
        update_controls()
        root.after(2000, watchdog, session)

    def on_close():
        flush_settings()
        state["closing"] = True
        if state["playing"]:
            stop_playback()
        elif state["transition"] is None:
            root.destroy()

    for key, step in (("<Left>", -0.005), ("<Right>", 0.005), ("<Shift-Left>", -0.010), ("<Shift-Right>", 0.010)):
        delay_scale.bind(key, lambda event, delta=step: (nudge_delay(delta), "break")[1])
    for key, step in (("<Left>", -1), ("<Right>", 1), ("<Shift-Left>", -5), ("<Shift-Right>", 5)):
        vol_scale.bind(key, lambda event, delta=step: (nudge_volume(delta), "break")[1])
    root.bind_class("TButton", "<Return>", lambda event: event.widget.invoke())
    play_btn.bind("<Return>", lambda event: play_btn.invoke())
    play_btn.config(command=toggle)
    refresh_btn.config(command=discover)
    speaker_box.bind("<<ComboboxSelected>>", on_speaker_change)
    vol_scale.config(command=on_volume)
    def select_all_text(event):
        event.widget.selection_range(0, "end")

    for control in (source_box, speaker_box):
        control.bind("<FocusIn>", select_all_text, add="+")
        control.bind("<F1>", lambda event: messagebox.showinfo(APP_NAME, event.widget.get(), parent=root))
    root.protocol("WM_DELETE_WINDOW", on_close)

    discover()
    root.after_idle(fit_window)
    root.mainloop()


if __name__ == "__main__":
    log_event(f"START {APP_NAME} pid={os.getpid()} exe={sys.executable}")
    try:
        main()
    except Exception as exc:
        log_event("FATAL\n" + traceback.format_exc())
        try:
            import tkinter as tk
            from tkinter import messagebox
            dialog_root = tk.Tk()
            dialog_root.withdraw()
            messagebox.showerror(
                APP_NAME,
                f"Startup failed: {exc}\n\nDetails were written to:\n{APP_LOG}",
                parent=dialog_root,
            )
            dialog_root.destroy()
        except Exception:
            pass
        raise
    log_event("EXIT")
