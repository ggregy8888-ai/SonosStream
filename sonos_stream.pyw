"""
Sonos Stream — streams Windows laptop audio to Sonos speakers over Wi-Fi.

How it works:
  1. Captures audio from the chosen source (system loopback or microphone/input).
  2. Optionally applies procedural Vinyl or Cassette analog emulation.
  3. Encodes the stream as 16-bit WAV (default, lowest latency), 24-bit FLAC, or MP3 320 kbps.
  4. Serves the stream over the local network and instructs the Sonos speaker to play it.

Launch: double-click the "Sonos Stream" Desktop shortcut (created by install.bat).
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
import warnings
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

_APP_DIR = os.path.dirname(os.path.abspath(__file__))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import stream_settings
from analog_presets import PRESET_CHOICES, PRESET_CONFIGS, AnalogPresetStreamProcessor
from latency_calibration import LatencyCalibration, VIDEO_API_PORTS

APP_NAME = "Sonos Stream"
SAMPLE_RATE = 44100
CHANNELS = 2
BLOCK_FRAMES = 1024            # ~21-23 ms per capture block
BITRATE_KBPS = 320
SEND_BUFFER_BYTES = 8 * 1024   # small Windows socket buffer so lag cannot hide inside it
SILENCE_TIMEOUT = 0.025        # 25 ms instead of 250 ms prevents buffer jumps on pauses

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
API_PATH = "/api/state"
CALIBRATE_PATH = "/api/calibrate"
VIDEO_DELAY_MAX = 5.0          # seconds

# Thresholds for silent automatic latency resync (without switching formats)
AUTO_RESYNC_SILENCE_S = 1.5
AUTO_RESYNC_COOLDOWN_S = 30.0
AUTO_RESYNC_PERIOD_S = 1200.0  # 20 min — compensates crystal clock drift between PC and Sonos
DRY_SILENCE_PEAK = 3e-4        # ~ -70 dBFS before adding vinyl crackle or tape hiss

warnings.filterwarnings("ignore")   # soundcard occasionally warns about buffer discontinuities

SETTINGS_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "SonosStream")
SETTINGS_FILE = os.path.join(SETTINGS_DIR, "settings.json")
LOG_FILE = os.path.join(SETTINGS_DIR, "stream_log.txt")


class StreamLog:
    """Lightweight diagnostic log: lifecycle events plus a per-second stats line."""

    def __init__(self):
        self._lock = threading.Lock()
        self._f = None
        self._t0 = time.monotonic()
        self._lines = 0

    def open(self):
        with self._lock:
            try:
                os.makedirs(SETTINGS_DIR, exist_ok=True)
                if self._f:
                    self._f.close()
                self._f = open(LOG_FILE, "w", encoding="utf-8")
            except Exception:
                self._f = None
            self._t0 = time.monotonic()
            self._lines = 0

    def write(self, text):
        with self._lock:
            if not self._f:
                return
            if self._lines > 20000:
                try:
                    self._f.close()
                    self._f = open(LOG_FILE, "w", encoding="utf-8")
                except Exception:
                    self._f = None
                    return
                self._lines = 0
            try:
                self._f.write(f"{time.monotonic() - self._t0:8.2f}  {text}\n")
                self._f.flush()
                self._lines += 1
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


# ---------------------------------------------------------------- stream broadcaster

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

    def reset(self, need_preamble=False, fmt=DEFAULT_FORMAT):
        self.error = None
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
            if need_preamble:
                self.ready.clear()
            else:
                self.ready.set()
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

    def set_preamble(self, data):
        with self._lock:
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
                    q.get_nowait()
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
            gen, fmt, preamble, ready = b.stream_info()
            if path != fmt["path"]:
                self.send_error(404)
                return
            if gen != my_gen or not ready or b.error or server.stopping.is_set():
                self.send_error(503)
                return
            self._headers(fmt)
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SEND_BUFFER_BYTES)
            except OSError:
                pass
            if preamble:
                self.wfile.write(preamble)
            while not server.stopping.is_set() and b.gen == my_gen:
                try:
                    ts, data = q.get(timeout=0.25)
                except queue.Empty:
                    continue
                if b.gen != my_gen or server.stopping.is_set():
                    break
                if time.monotonic() - ts > MAX_BACKLOG_S:
                    ts_first = ts
                    while data is not None and time.monotonic() - ts > MAX_BACKLOG_S:
                        try:
                            ts, data = q.get_nowait()
                        except queue.Empty:
                            data = None
                    cut = ts - ts_first if data is not None else time.monotonic() - ts_first
                    b.note_dropped(cut)
                    b.stats["dropped_items"] += 1
                    LOG.write(f"TRIM lag {cut:.2f} s (client {self.client_address[1]})")
                    if data is None:
                        continue
                self.wfile.write(data)
                b.last_delivery = (my_gen, time.monotonic())
                b.stats["sent_bytes"] += len(data)
        except (ConnectionError, OSError) as e:
            code = getattr(e, "winerror", None) or e.errno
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


def capture_soundcard(source_id, pcm_q, stop, fmt=None):
    """Push float32 blocks of shape (frames, 2) at the device's native sample rate."""
    import soundcard as sc

    mic = sc.get_microphone(source_id, include_loopback=True)
    rate = device_rate(mic) or SAMPLE_RATE
    if fmt is not None:
        fmt.update(rate=rate, loopback=mic.isloopback)
    ch = 2 if mic.channels >= 2 else 1
    with mic.recorder(samplerate=rate, channels=ch, blocksize=BLOCK_FRAMES) as rec:
        while not stop.is_set():
            data = rec.record(numframes=BLOCK_FRAMES)
            if data.ndim == 1:
                data = data[:, None]
            if data.shape[1] == 1:
                data = np.repeat(data, 2, axis=1)
            elif data.shape[1] > 2:
                data = data[:, :2]
            block = np.ascontiguousarray(data, dtype=np.float32)
            while not stop.is_set():
                try:
                    pcm_q.put(block, timeout=0.1)
                    break
                except queue.Full:
                    continue


# ---------------------------------------------------------------- DSP & encoding

def to_float(block):
    """Captured block -> float32 (frames, 2). Accepts float arrays or PCM16 bytes."""
    if isinstance(block, (bytes, bytearray)):
        return np.frombuffer(block, dtype="<i2").reshape(-1, CHANNELS).astype(np.float32) / 32768.0
    return np.asarray(block, dtype=np.float32)


SOFT_KNEE = 0.891   # -1 dBFS: signal below this threshold passes untouched


def soft_clip(x):
    """Softly round peaks above -1 dBFS instead of hard digital clipping."""
    a = np.abs(x)
    over = a > SOFT_KNEE
    if not over.any():
        return x
    y = x.copy()
    k = 1.0 - SOFT_KNEE
    y[over] = np.sign(x[over]) * (SOFT_KNEE + k * np.tanh((a[over] - SOFT_KNEE) / k))
    return y


def to_pcm16(x):
    return np.rint(np.clip(x * 32768.0, -32768, 32767)).astype("<i2").tobytes()


def to_int24(x):
    """float32 -> 24-bit PCM packed in the top bits of int32 (as expected by libsndfile)."""
    return np.rint(np.clip(x, -1.0, 1.0 - 1.0 / 8388608) * 8388608).astype(np.int32) << 8


def process_float(block, analog_proc=None, preset_state=None):
    """Process a block in float32: analog preset (if enabled) -> soft-knee peak limiter."""
    x = to_float(block)
    if analog_proc is not None:
        preset = (preset_state or {}).get("preset", "none")
        try:
            x = analog_proc.process(x, preset=preset)
        except Exception:
            pass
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


class Mp3Out:
    def __init__(self, broadcaster, rate):
        import lameenc
        self.b = broadcaster
        self.enc = lameenc.Encoder()
        self.enc.set_bit_rate(BITRATE_KBPS)
        self.enc.set_in_sample_rate(rate)
        self.enc.set_channels(CHANNELS)
        self.enc.set_quality(2)
        broadcaster.set_preamble(b"")

    def write(self, x):
        mp3 = self.enc.encode(to_pcm16(x))
        if mp3:
            self.b.push(bytes(mp3))

    def close(self):
        pass


class WavOut:
    def __init__(self, broadcaster, rate):
        self.b = broadcaster
        broadcaster.set_preamble(wav_header(rate))

    def write(self, x):
        self.b.push(to_pcm16(x))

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

    def write(self, x):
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


def _crossfade_tail(prev_tail, nxt_block, xfade_frames=64):
    """Smoothly crossfade the previous block's tail into the next block after a drift-drop."""
    if prev_tail is None or len(prev_tail) == 0 or len(nxt_block) == 0:
        return nxt_block
    k = min(xfade_frames, len(prev_tail), len(nxt_block))
    w = np.linspace(0.0, 1.0, k, endpoint=False, dtype=np.float32)[:, None]
    out = nxt_block.copy()
    out[:k] = (1.0 - w) * prev_tail[-k:] + w * nxt_block[:k]
    return out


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
            req["done"].set()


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

    active_fmt = out_fmt if out_fmt in OUTPUTS else DEFAULT_FORMAT
    out = OUTPUTS[active_fmt](broadcaster, rate)
    try:
        silence_chunk = np.zeros((BLOCK_FRAMES, CHANNELS), dtype=np.float32)

        initial_preset = (preset_state or {}).get("preset", "none")
        seed = int((preset_state or {}).get("seed", 42))
        analog_proc = AnalogPresetStreamProcessor(rate, preset=initial_preset, seed=seed)

        clock_t0 = time.monotonic()
        emitted_frames = 0
        prev_tail = None
        skip_xfade_next = False
        dry_silence_s = 0.0

        while not stop.is_set():
            # Hot-reset encoder/buffer without restarting audio capture (manual, timer, or format change)
            if ctrl is not None:
                req = ctrl.get("reinit_req")
                if req is not None:
                    new_fmt = req.get("fmt") or active_fmt
                    if new_fmt not in OUTPUTS:
                        new_fmt = active_fmt
                    try:
                        out.close()
                    except Exception:
                        pass
                    _drain_queue(pcm_q)
                    active_fmt = new_fmt
                    broadcaster.flush_and_bump_gen(need_preamble=True, fmt=active_fmt)
                    out = OUTPUTS[active_fmt](broadcaster, rate)
                    clock_t0 = time.monotonic()
                    emitted_frames = 0
                    prev_tail = None
                    skip_xfade_next = False
                    dry_silence_s = 0.0
                    first = None
                    ctrl["reinit_req"] = None
                    req["done"].set()
                    continue

            if first is not None:
                block, first = first, None
                from_capture = True
            else:
                try:
                    # On a capture gap, wait only until the next block is due.
                    elapsed = time.monotonic() - clock_t0
                    until_due = (emitted_frames + BLOCK_FRAMES) / rate - elapsed
                    block = pcm_q.get(timeout=min(SILENCE_TIMEOUT, max(0.0, until_due)))
                    from_capture = True
                except queue.Empty:
                    from_capture = False
                    now = time.monotonic()
                    deficit = int((now - clock_t0) * rate) - emitted_frames
                    if deficit < BLOCK_FRAMES // 2:
                        continue
                    # Avoid a large catch-up burst after Windows resumes from sleep.
                    max_deficit = rate // 4
                    if deficit > max_deficit:
                        clock_t0 += (deficit - max_deficit) / rate
                        deficit = max_deficit
                    n_sil = min(BLOCK_FRAMES, deficit)
                    block = silence_chunk[:n_sil]

            if from_capture:
                broadcaster.stats["cap_blocks"] += 1
                broadcaster.stats["cap_frames"] += len(block)
                dry = to_float(block)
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
                if lead_s > 0.065 and in_peak < 5e-4:
                    broadcaster.stats["drift_drops"] += 1
                    skip_xfade_next = True
                    continue
                if lead_s > 0.120:
                    broadcaster.stats["drift_drops"] += 1
                    skip_xfade_next = True
                    continue
            else:
                broadcaster.stats["sil_blocks"] += 1
                dry_silence_s += len(block) / float(rate)
                if ctrl is not None:
                    ctrl["dry_silence_s"] = dry_silence_s

            x = process_float(block, analog_proc, preset_state)
            if skip_xfade_next:
                x = _crossfade_tail(prev_tail, x)
                skip_xfade_next = False
            if len(x) >= 64:
                prev_tail = x[-64:].copy()
            calibration = ctrl.get("calibration") if ctrl is not None else None
            if calibration is not None and calibration.busy:
                x = calibration.mix(x)
            out.write(x)
            emitted_frames += len(x)
    finally:
        out.close()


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
    ):
        with self._operation_lock:
            if self.server is not None:
                raise RuntimeError("Audio streaming is already running")
            stop = self.stop_event = threading.Event()
            broadcaster = self.broadcaster = Broadcaster()
            self.error = None
            self.speaker_ip = speaker_ip
            self.out_fmt = out_fmt if out_fmt in FORMATS else DEFAULT_FORMAT
            self.auto_resync = bool(auto_resync)
            self.on_resync_cb = on_resync
            pcm_q = queue.Queue(maxsize=200)
            fmt = self.fmt = {}
            self._ctrl = {"reinit_req": None, "dry_silence_s": 0.0, "session": uuid.uuid4().hex}
            self._last_sync_at = time.monotonic()
            self._needs_resync = False
            self._stream_uris = set()

            coordinator = sonos_coordinator(speaker_ip) if speaker_ip else None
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

    def _play_on_sonos(self, coordinator, *, refresh=False):
        self.server.allowed_clients = frozenset((self.speaker_ip, coordinator.ip_address))
        self._coordinator = coordinator
        host, port = self.server.server_address
        url = f"http://{host}:{port}{FORMATS[self.out_fmt]['path']}"
        if refresh:
            url += f"?r={int(time.monotonic() * 1000)}"
        self.broadcaster.source_changed = False
        self._stream_uris.add(url)
        LOG.write(f"Sonos play_uri {url}")
        sonos_play(self.speaker_ip, url, self.out_fmt, coordinator=coordinator)

    def resync(self, new_fmt=None, reason="manual", *, session=None):
        """Reopen the stream and restart Sonos playback within the current session."""
        session = self.stop_event if session is None else session
        with self._operation_lock:
            if session is not self.stop_event or session.is_set() or self.server is None:
                return False
            if self.calibration is not None and self.calibration.busy:
                if reason == "auto-pause":
                    return False
                self.calibration.cancel("Calibration interrupted by a playback reset. Try again.")
            target_fmt = new_fmt if new_fmt in FORMATS else self.out_fmt
            if self.broadcaster.error:
                raise RuntimeError(self.broadcaster.error)
            coordinator = sonos_coordinator(self.speaker_ip) if self.speaker_ip else None
            if reason == "auto-pause" and coordinator is not None:
                if not owns_sonos_stream(coordinator, self._stream_uris):
                    return False
            done = threading.Event()
            self._ctrl["reinit_req"] = {"fmt": target_fmt, "done": done}
            if session.is_set():
                return False
            ready = done.wait(3.0) and self.broadcaster.ready.wait(3.0)
            if session.is_set():
                return False
            if not ready:
                self.broadcaster.error = "Timed out resetting the audio encoder"
            if self.broadcaster.error:
                raise RuntimeError(self.broadcaster.error)
            self.out_fmt = target_fmt
            if coordinator is not None:
                if reason == "auto-pause" and not owns_sonos_stream(coordinator, self._stream_uris):
                    return False
                try:
                    self._play_on_sonos(coordinator, refresh=True)
                except Exception as e:
                    self.error = f"Could not restart Sonos playback: {e}"
                    raise RuntimeError(self.error) from e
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
        check_uri_at = 0.0
        while not stop.wait(1.0):
            st = dict(broadcaster.stats)
            d = {k: st[k] - prev.get(k, 0) for k in st}
            prev = st
            sonos_state = None
            sonos = ""
            if self.speaker_ip:
                try:
                    if coord is None:
                        coord = sonos_coordinator(self.speaker_ip)
                    if time.monotonic() >= check_uri_at:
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
                f"trims {d['dropped_items']} drift {d['drift_drops']} | clients {broadcaster.count()}{sonos}"
            )

            if (
                self.auto_resync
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
        choices=list(PRESET_CONFIGS.keys()),
        default=None,
        help="Initial analog emulation preset (vinyl / cassette)",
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
    root.title(f"{APP_NAME}  1.5")
    root.resizable(False, False)
    scale = root.winfo_fpixels("1i") / 96
    accent = "#10675F"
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

    style = ttk.Style(root)
    style.configure("Accent.TLabel", foreground=accent, font=("Segoe UI", 10, "bold"))
    style.configure("Field.TLabel", font=("Segoe UI", 10, "bold"))
    style.configure("Status.TLabel", foreground=accent, font=("Segoe UI", 10, "bold"))
    style.configure("Hint.TLabel", foreground="#536170")
    style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"), padding=(12, 4))
    style.configure("Nudge.TButton", padding=(4, 2))

    canvas = tk.Canvas(
        root, background=style.lookup("TFrame", "background"), highlightthickness=0, borderwidth=0
    )
    vbar = ttk.Scrollbar(root, orient="vertical", command=canvas.yview)
    canvas.configure(yscrollcommand=vbar.set)
    canvas.grid(row=0, column=0, sticky="nsew")
    root.rowconfigure(0, weight=1)
    root.columnconfigure(0, weight=1)
    frm = ttk.Frame(canvas, padding=tuple(round(n * scale) for n in (16, 12, 16, 6)))
    frm.columnconfigure(1, weight=1)
    content_window = canvas.create_window((0, 0), window=frm, anchor="nw")

    # Keep playback controls accessible when the settings need to scroll.
    footer = ttk.Frame(root, padding=(18, 10, 18, 14))
    footer.grid(row=1, column=0, columnspan=2, sticky="ew")
    footer.columnconfigure((0, 1), weight=1, uniform="playback")

    def fit_window():
        root.update_idletasks()
        w = max(round(430 * scale), frm.winfo_reqwidth(), footer.winfo_reqwidth())
        h = frm.winfo_reqheight()
        max_h = max(180, root.winfo_screenheight() - footer.winfo_reqheight() - 120)
        canvas.configure(width=w, height=min(h, max_h), scrollregion=(0, 0, w, h))
        canvas.itemconfigure(content_window, width=w)
        if h > max_h:
            vbar.grid(row=0, column=1, sticky="ns")
            root.resizable(False, True)
        else:
            vbar.grid_remove()

    def on_wheel(event):
        if frm.winfo_reqheight() > canvas.winfo_height():
            canvas.yview_scroll(int(-event.delta / 120) or (-1 if event.delta > 0 else 1), "units")

    root.bind_all("<MouseWheel>", on_wheel)

    def reveal_control(event):
        widget = event.widget
        if not str(widget).startswith(str(frm) + "."):
            return
        y = widget.winfo_rooty() - canvas.winfo_rooty()
        if y < 0 or y + widget.winfo_height() > canvas.winfo_height():
            canvas.yview_moveto((widget.winfo_rooty() - frm.winfo_rooty() - 12) / max(frm.winfo_height(), 1))
    root.bind("<FocusIn>", reveal_control, add="+")
    source_var = tk.StringVar()
    source_box = ttk.Combobox(frm, textvariable=source_var, state="readonly", width=39)
    source_box.grid(row=0, column=1, columnspan=2, sticky="ew", pady=(0, 6))
    ttk.Label(frm, text="Audio source", style="Field.TLabel").grid(row=0, column=0, sticky="w", padx=(0, 14), pady=(0, 6))

    speaker_var = tk.StringVar()
    speaker_box = ttk.Combobox(frm, textvariable=speaker_var, state="readonly", width=29)
    speaker_box.grid(row=1, column=1, sticky="ew", pady=(0, 6))
    ttk.Label(frm, text="Sonos speaker", style="Field.TLabel").grid(row=1, column=0, sticky="w", padx=(0, 14), pady=(0, 6))
    refresh_btn = ttk.Button(frm, text="Refresh")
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
    if saved_preset not in PRESET_CONFIGS:
        saved_preset = "none"
    preset_state = {"preset": saved_preset, "seed": int(cli_args.seed)}
    preset_var = tk.StringVar()
    preset_box = ttk.Combobox(frm, textvariable=preset_var, state="readonly", width=39)
    preset_box.grid(row=3, column=1, columnspan=2, sticky="ew")
    ttk.Label(frm, text="Analog preset", style="Field.TLabel").grid(row=3, column=0, sticky="w", padx=(0, 14))
    preset_desc_var = tk.StringVar(value=PRESET_CONFIGS[saved_preset].description)
    frm.rowconfigure(4, minsize=34)
    ttk.Label(frm, textvariable=preset_desc_var, style="Hint.TLabel", wraplength=int(265 * scale)).grid(
        row=4, column=1, columnspan=2, sticky="nw", pady=(3, 0)
    )

    ttk.Separator(frm).grid(row=5, column=0, columnspan=3, sticky="ew", pady=(7, 9))
    levels = ttk.Frame(frm)
    levels.grid(row=6, column=0, columnspan=3, sticky="ew")
    levels.columnconfigure(0, weight=1)
    ttk.Label(levels, text="Sonos volume", style="Field.TLabel").grid(row=0, column=0, sticky="w")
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
        advanced, text="Auto-reset buffer during pauses", variable=auto_resync_var
    ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))
    play_btn = ttk.Button(footer, text="Play", style="Primary.TButton")
    play_btn.grid(row=1, column=0, sticky="ew", padx=(0, 4))
    resync_btn = ttk.Button(footer, text="Reset buffer")
    resync_btn.grid(row=1, column=1, sticky="ew", padx=(4, 0))
    resync_btn.state(["disabled"])

    footer.rowconfigure(2, minsize=round(43 * scale))
    status_var = tk.StringVar(value="Searching for Sonos speakers...")
    ttk.Label(footer, textvariable=status_var, style="Status.TLabel", wraplength=int(370 * scale)).grid(
        row=2, column=0, columnspan=2, sticky="w", pady=(8, 0)
    )

    def set_status(text):
        status_var.set(text)

    def fmt_name():
        return current_fmt().upper()

    error_label = ttk.Label(footer, textvariable=save_error, foreground="#9F361D", wraplength=int(370 * scale))
    def display_save_error(*_):
        if save_error.get():
            error_label.grid(row=3, column=0, columnspan=2)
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
        set_status("Diagnostics copied.")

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
            "app": "SonosStream", "version": "1.5", "phase": phase,
            "session": streamer._ctrl.get("session"), "generation": streamer.broadcaster.gen,
            "room": shared["room"], "format": shared["format"],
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
        cfg = PRESET_CONFIGS[preset_state["preset"]]
        model = "Analog bypass" if cfg.media_type == "none" else (
            f"{cfg.label} | HP {cfg.hpf_hz:g} Hz | LP {cfg.lpf_hz:g} Hz | Wow {cfg.wow_pct:g}%")
        diagnostic.set(f"{model}\nSonos Stream 1.5 | {info['phase']} | {fmt_name()} | {streamer.fmt.get('rate', '-')} Hz\n"
                       f"Trims {stats['dropped_items']} | Drift drops {stats['drift_drops']} | "
                       f"Last reconnect {state.get('reconnected', '-')}\n{chrome_status()} | "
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
            set_status("Previous delay restored.")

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
                    set_status("Wait for system audio to reach Sonos.")
            except RuntimeError as exc:
                set_status(str(exc))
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
        for widget in (delay_scale, *nudge.winfo_children()):
            if widget is not measure_btn:
                widget.state(["!disabled"] if enabled else ["disabled"])

    for text, step in (("−0.1 s", -0.1), ("−0.05 s", -0.05), ("+0.05 s", 0.05), ("+0.1 s", 0.1)):
        ttk.Button(nudge, text=text, width=6, style="Nudge.TButton", command=lambda s=step: nudge_delay(s)).pack(
            side="left", padx=(3, 0)
        )

    measure_btn = ttk.Button(nudge, text="Measure delay", command=measure, state="disabled")
    measure_btn.pack(side="right", padx=(8, 0))
    def save_format(fmt):
        clear_undo()
        shared["format"] = fmt
        settings["format"] = fmt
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

    # --- analog preset selection
    preset_ids = [pid for pid, _ in PRESET_CHOICES]
    preset_labels = [label for _, label in PRESET_CHOICES]
    preset_box["values"] = preset_labels
    preset_box.current(preset_ids.index(saved_preset))

    def on_preset_change(*_):
        idx = preset_box.current()
        if idx < 0:
            return
        pid = preset_ids[idx]
        preset_state["preset"] = pid
        preset_desc_var.set(PRESET_CONFIGS[pid].description)
        if advanced.winfo_manager():
            update_report()
        settings["preset"] = pid
        schedule_save()

    preset_box.bind("<<ComboboxSelected>>", on_preset_change)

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
                set_status(f"Could not reset playback: {error or 'the session ended'}")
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
        if reason == "auto-pause":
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
            set_status(f"Could not list audio sources: {e}")
            return
        labels = [s[1] for s in state["sources"]]
        source_box["values"] = labels
        saved = settings.get("source_label")
        source_box.current(labels.index(saved) if saved in labels else 0) if labels else None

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
            set_status("No speakers found. Check Wi-Fi and select Refresh.")
            return
        selected = state["room_id"] or settings.get("speaker_id")
        index = next((i for i, room in enumerate(found) if room[2] == selected), None)
        if index is None:
            saved = settings.get("speaker")
            index = labels.index(saved) if saved in labels else 0
        speaker_box.current(index)
        set_status("Ready · Select Play to stream.")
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
            set_status("Could not change volume. Check the speaker.")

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
            set_status("Wait for the speaker volume or use the slider.")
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
            set_status("Select both an audio source and a speaker.")
            return
        source_id, source_label = state["sources"][idx]
        room = speaker_var.get()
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
                )
            except Exception as e:
                streamer.stop()
                root.after(0, failed, str(e))
            else:
                root.after(0, started, source_label, room)

        threading.Thread(target=work, daemon=True).start()

    def started(source_label, room):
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
        settings.update(source_label=source_label, speaker=room, speaker_id=active_room())
        show_delay(delay_for(shared["format"]))
        schedule_save()
        play_btn.config(text="Stop")
        play_btn.state(["!disabled"])
        resync_btn.state(["!disabled"])
        fmt_box.state(["!disabled", "readonly"])
        set_status(f'Playing on "{speaker_var.get()}" ({fmt_name()}).')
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
        set_status(f"Failed to start: {error}")

    def stop_playback(status="Stopped."):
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
            play_btn.config(text="Play")
            fmt_var.set(FORMATS[shared["format"]]["label"])
            enable_start_controls()
            set_status(status)

        def work():
            streamer.stop()
            root.after(0, stopped)

        threading.Thread(target=work, daemon=True).start()

    def watchdog(session):
        if not state["playing"] or session is not streamer.stop_event:
            return
        err = streamer.error or getattr(streamer.broadcaster, "error", None)
        if err:
            stop_playback(err)
            return
        now = time.time()
        if streamer.broadcaster.receiving():
            if state["warned"]:
                state["reconnected"] = datetime.now().strftime("%H:%M:%S")
            state["last_client"] = now
            if (state["warned"] or not state.get("confirmed")) and not state["switch"]:
                set_status(f'Playing · {speaker_var.get()} · {fmt_name()}')
                state.update(warned=False, confirmed=True)
        elif not state["switch"]:
            if streamer.calibration and streamer.calibration.busy:
                streamer.calibration.cancel("Sonos disconnected. Previous delay kept.")
            state["warned"] = True
            if streamer.broadcaster.source_changed:
                set_status("Sonos changed source. Select Stop to end this session.")
            elif state["last_client"]:
                set_status("Reconnecting · Video sync suspended")
            elif now - state["started_at"] > 20:
                set_status("No audio request from Sonos. Check Wi-Fi and Windows Firewall.")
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

    for key, step in (("<Left>", -0.05), ("<Right>", 0.05), ("<Shift-Left>", -0.10), ("<Shift-Right>", 0.10)):
        delay_scale.bind(key, lambda event, delta=step: (nudge_delay(delta), "break")[1])
    for key, step in (("<Left>", -1), ("<Right>", 1), ("<Shift-Left>", -5), ("<Shift-Right>", 5)):
        vol_scale.bind(key, lambda event, delta=step: (nudge_volume(delta), "break")[1])
    root.bind_class("TButton", "<Return>", lambda event: event.widget.invoke())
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
    main()
