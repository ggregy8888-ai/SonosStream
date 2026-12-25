"""Audio and lifecycle checks for the isolated 1.6.2 build."""
import http.client
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from io import BytesIO
from pathlib import Path
import queue
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import warnings
from types import SimpleNamespace

import numpy as np
import pytest
import soundfile as sf

from stream_clock import ClockCorrection, bridge_gap


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    path = Path(__file__).resolve().parents[1] / "sonos_stream.pyw"
    spec = spec_from_loader("release152", SourceFileLoader("release152", str(path)))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def encode_blocks(app, blocks, mode, fmt, rate=48000, ctrl=None):
    """Use the real live encoder with a deterministic capture clock."""
    stop = threading.Event()
    bus = app.Broadcaster()
    bus.reset(need_preamble=True, fmt=fmt)
    client, _ = bus.add()
    chunks = iter(blocks)
    clock = [0.0]

    def get(timeout):
        try:
            item = next(chunks)
        except StopIteration:
            stop.set()
            raise queue.Empty
        clock[0] += len(item) / rate
        return item

    app.time = SimpleNamespace(monotonic=lambda: clock[0], time=lambda: clock[0])
    app._encode_loop(SimpleNamespace(get=get), bus, stop, mode, {"rate": rate}, fmt, ctrl)
    return bus.preamble + b"".join(client.get_nowait()[1] for _ in range(client.qsize()))


def finite_flac(data, count):
    """Supply the 36-bit length to libsndfile's seekable-file reader only.

    Live STREAMINFO has an unknown total. Do not touch audio frames.
    """
    assert data[:4] == b"fLaC" and data[4] & 127 == 0
    assert int.from_bytes(data[21:26], "big") & ((1 << 36) - 1) == 0
    total = ((data[21] & 240) << 32) | count
    return BytesIO(data[:21] + total.to_bytes(5, "big") + data[26:])


def decode_stream(data, codec, output):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("Optional live decoder test requires FFmpeg")
    proc = subprocess.run([ffmpeg, "-v", "error", "-f", codec, "-i", "pipe:0",
                           "-f", output, "pipe:1"], input=data, capture_output=True, timeout=10)
    assert proc.returncode == 0 and not proc.stderr, proc.stderr
    return proc.stdout


@pytest.mark.parametrize("rate", [44100, 48000])
def test_unmodified_live_flac_decodes_to_original_pcm(app, rate):
    x = np.random.default_rng(42).integers(-8388608, 8388608, size=(12288, 2), dtype=np.int32)
    x[:4096] = 0
    result = encode_blocks(app, np.split(x.astype(np.float32) / 8388608, 12), {"preset": "pure"}, "flac", rate)
    decoded = decode_stream(result, "flac", "s32le")
    np.testing.assert_array_equal(np.frombuffer(decoded, dtype="<i4").reshape(-1, 2) >> 8, x)


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("fmt,bits", [("wav", 16), ("flac", 24)])
def test_pure_exact_quantized_stereo_and_silence(app, fmt, bits, rate):
    scale = 2 ** (bits - 1)
    rng = np.random.default_rng(42)
    pcm = rng.integers(-scale, scale, size=(1024 * 12, 2), dtype=np.int32)
    pcm[:4096] = 0
    pcm[-1] = -scale, scale - 1
    x = pcm.astype(np.float32) / scale
    app.soft_clip = lambda x: pytest.fail("Pure Digital entered the limiter")
    app.AnalogPresetStreamProcessor = lambda *a, **k: pytest.fail("Pure Digital initialized analog DSP")
    ctrl = {"reinit_req": None}
    result = encode_blocks(app, np.split(x, 12), {"preset": "pure", "flac_dither": True}, fmt, rate, ctrl)
    assert ctrl["meter"].latest.true_peak >= 0
    if fmt == "wav":
        assert int.from_bytes(result[24:28], "little") == rate
        y = np.frombuffer(result[44:], dtype="<i2").reshape(-1, 2)
    else:
        with sf.SoundFile(finite_flac(result, len(x))) as f:
            assert f.samplerate == rate and f.subtype == "PCM_24"
            y = f.read(len(x), dtype="int32") >> 8
    np.testing.assert_array_equal(y, pcm)


def test_pure_live_switch_keeps_protected_mode(app):
    x = np.ones((1024, 2), dtype=np.float32)
    mode = {"preset": "none"}

    def generate():
        for key in ["none", "pure", "none"]:
            mode["preset"] = key
            yield x

    wav = encode_blocks(app, generate(), mode, "wav")
    y = np.frombuffer(wav[44:], dtype="<i2").reshape(3, -1)
    assert np.all(y[1] == 32767) and np.all(y[0] < 32767)
    np.testing.assert_array_equal(y[0], y[2])
    assert app.parse_args(["--preset", "pure"]).preset == "pure"


def test_studio_trim_overload_and_protection_at_meter(app):
    from studio import Tuning
    rate = 48000
    x = np.repeat((0.99 * np.sin(2*np.pi*1000*np.arange(8192)/rate))[:, None], 2, axis=1).astype("f")
    for protected in (False, True):
        ctrl = {"reinit_req": None}
        mode = {"preset": "vinyl_warm", "tuning": Tuning(trim=3, intensity=0, protect=protected)}
        data = encode_blocks(app, np.split(x, 8), mode, "wav", rate, ctrl)
        level = ctrl["meter"].latest
        assert level.overload == (not protected)
        assert (level.peak[0] > 2.5) == (not protected)
        assert (np.max(np.frombuffer(data[44:], dtype="<i2")) == 32767) == (not protected)


def test_from_vinyl_to_pure_finishes_fade_then_exact_bypass(app):
    t = np.arange(4096) / 48000
    x = np.repeat((0.5 * np.sin(2 * np.pi * 440 * t))[:, None], 2, axis=1).astype("f")
    mode = {"preset": "vinyl_new"}

    def generate():
        yield x[:1024]
        yield x[1024:2048]
        mode["preset"] = "pure"
        yield x[2048:3072]
        yield x[3072:]

    pcm = encode_blocks(app, generate(), mode, "wav")[44:]
    decoded = np.frombuffer(pcm, dtype="<i2").reshape(-1, 2).astype(float) / 32768
    assert np.max(abs(np.diff(decoded[2046:2530, 0]))) < 0.045
    assert pcm[2528 * 4:] == app.to_pcm16(x[2528:])


@pytest.mark.parametrize("dither", [True, False])
def test_protected_flac_silence_option(app, dither):
    x = np.zeros((1024, 2), dtype=np.float32)
    packet = encode_blocks(app, [x] * 8, {"preset": "none", "flac_dither": dither}, "flac")
    with sf.SoundFile(finite_flac(packet, 8192)) as f:
        pcm = f.read(8192, dtype="int32") >> 8
    assert bool(np.any(pcm)) is dither
    assert np.max(abs(pcm)) <= 8


def test_gap_join_never_rewinds_a_sent_tail():
    t = np.arange(3072) / 48000
    tone = np.repeat((0.5 * np.sin(2 * np.pi * 1000 * t))[:, None], 2, axis=1)
    joined = bridge_gap(tone[1023], tone[2048:], tone[1024:1152])
    assert abs(joined[0, 0] - tone[1023, 0]) < 0.066
    assert np.max(abs(np.diff(joined[:, 0]))) < 0.07
    np.testing.assert_array_equal(joined[128:], tone[2176:])
    # No unsent continuation at a network gap.
    held = bridge_gap(tone[1023], tone[2048:])
    np.testing.assert_array_equal(held[0], tone[1023])


@pytest.mark.parametrize("lead,change", [(0.055, -1), (-0.012, 1), (0.0, 0)])
def test_clock_absorbs_sustained_drift_and_preserves_edges(lead, change):
    clock = ClockCorrection()
    x = np.sin(np.arange(1024, dtype=np.float32)[:, None] * (2 * np.pi * 997 / 48000))
    x = np.hstack([x, -x])
    assert clock.adjust(x, lead) is x
    for _ in range(60):
        y = clock.adjust(x, lead)
    assert len(y) == len(x) + change
    np.testing.assert_array_equal(y[:16], x[:16])
    np.testing.assert_array_equal(y[-16:], x[-16:])
    np.testing.assert_array_equal(y[:, 1], -y[:, 0])
    assert np.max(abs(np.diff(y[:, 0]))) < 0.14


def test_room_selection_does_not_replace_missing_uid(app):
    rooms = [("Den", "192.0.2.1", "a"), ("Den", "192.0.2.2", "b")]
    assert app.select_room_index(rooms[:1], "b", "Den") == -1
    assert app.select_room_index(rooms, None, "Den") == -1
    assert app.select_room_index(rooms, "b") == 1
    assert app.select_room_index(rooms, "unknown") == -1


def test_reconnect_backoff_breaks_after_three_until_stable(app):
    policy = app.ReconnectPolicy()
    attempts = [t for t in range(100) if policy.due(t, False, True)]
    assert attempts == [6, 18, 42]
    assert not policy.due(101, True, True)
    assert not policy.due(110, False, True)
    assert not policy.due(160, False, True)
    assert not policy.due(161, True, True)
    assert not policy.due(166, True, True)
    assert not policy.due(167, False, True)
    assert not policy.due(172, False, False)
    assert not policy.due(190, False, True)
    assert policy.due(196, False, True)


def mock_stream(app, monkeypatch):
    commands = []
    coord = SimpleNamespace(ip_address="127.0.0.1", uri="", state="PLAYING")

    def play(uri, **kwargs):
        coord.uri = uri
        commands.append(uri)

    coord.play_uri = play
    coord.stop = lambda: commands.append("stop")
    coord.get_current_media_info = lambda: {"uri": coord.uri}
    coord.get_current_transport_info = lambda: {"current_transport_state": coord.state}
    monkeypatch.setattr(app, "sonos_coordinator", lambda ip: coord)
    monkeypatch.setattr(app, "local_ip_towards", lambda ip: "127.0.0.1")

    def capture(source_id, pcm_q, stop):
        pcm_q.put(np.zeros((1024, 2), np.float32))
        stop.wait()

    streamer = app.AudioStreamer(capture_fn=capture)
    streamer.start("dummy", speaker_ip=coord.ip_address, auto_resync=False)
    return streamer, coord, commands


def test_resets_never_take_over_another_source(app, monkeypatch):
    streamer, coord, commands = mock_stream(app, monkeypatch)
    try:
        generation = streamer.broadcaster.gen
        coord.uri = "x-rincon-queue:RINCON_OTHER#0"
        for fmt in [None, "flac"]:
            with pytest.raises(RuntimeError, match="source"):
                streamer.resync(new_fmt=fmt)
        assert not streamer.resync(reason="reconnect")
        assert streamer.broadcaster.gen == generation
        assert streamer.out_fmt == "wav"
    finally:
        streamer.stop()
    assert len(commands) == 1


def test_recovery_checks_pause_and_real_format_switch(app, monkeypatch):
    streamer, coord, commands = mock_stream(app, monkeypatch)
    try:
        for coord.state in ["PAUSED_PLAYBACK", "STOPPED", "TRANSITIONING"]:
            assert not streamer.resync(reason="reconnect")
        coord.state = "PLAYING"
        assert streamer.resync(reason="reconnect")
        assert len(commands) == 2
        assert streamer.resync(new_fmt="mp3")
        coord.uri = coord.uri.replace("http:", "x-rincon-mp3radio:")
        conn = http.client.HTTPConnection("127.0.0.1", streamer.port, timeout=3)
        try:
            conn.request("GET", "/stream.mp3")
            reply = conn.getresponse()
            assert reply.getheader("Content-Type") == "audio/mpeg"
            assert reply.read(2) == b"\xff\xfb"
        finally:
            conn.close()
        assert streamer.resync(new_fmt="wav")
        assert streamer.broadcaster.mp3_rate is None
    finally:
        streamer.stop()
    assert commands[-1] == "stop"


def test_source_changed_during_preparation(app, monkeypatch):
    streamer, coord, commands = mock_stream(app, monkeypatch)
    original = coord.get_current_media_info
    calls = []

    def info():
        calls.append(True)
        if len(calls) == 2:
            coord.uri = "another-controller"
        return original()

    coord.get_current_media_info = info
    try:
        assert not streamer.resync(new_fmt="mp3")
        assert streamer.out_fmt == "wav"
    finally:
        streamer.stop()
    assert len(commands) == 1


@pytest.mark.parametrize("rate", [44100, 48000])
def test_mp3_late_join_and_stall_decode_without_peak_spike(app, rate):
    bus = app.Broadcaster()
    bus.reset(need_preamble=True, fmt="mp3")
    output = app.Mp3Out(bus, rate)
    t = np.arange(90 * 1024) / rate
    chirp = 0.5 * np.sin(2 * np.pi * (440 * t + 500 * t**2))
    blocks = np.split(np.column_stack([chirp, chirp]).astype("f"), 90)
    original_add = bus.add
    for block in blocks[:5]:
        output.write(block)

    def add_with_stall():
        q, generation = original_add()
        for i, block in enumerate(blocks):
            output.write(block)
            if 20 <= i < 30:
                # The writer stalled after sending the first 20 blocks.
                ts, payload = q.queue[-1]
                q.queue[-1] = (ts - 1.5, payload)
        get = q.get

        def finish_after_last(*args, **kwargs):
            if q.empty():
                raise ConnectionResetError()
            return get(*args, **kwargs)

        q.get = finish_after_last
        return q, generation

    bus.add = add_with_stall
    stop = threading.Event()
    server = app.start_http_server(bus, stop)
    try:
        for _ in range(2):
            conn = http.client.HTTPConnection(*server.server_address, timeout=4)
            try:
                conn.request("GET", "/stream.mp3")
                reply = conn.getresponse()
                assert reply.status == 200
                data = reply.read()
            finally:
                conn.close()
            assert data[:2] == b"\xff\xfb"
            decoded = np.frombuffer(decode_stream(data, "mp3", "f32le"), dtype="<f4").reshape(-1, 2)
            assert 76 * 1024 < len(decoded) <= 80 * 1024
            assert 0.49 < np.max(abs(decoded)) < 0.55
        assert bus.stats["dropped_items"] == 2
    finally:
        stop.set()
        server.shutdown()
        server.server_close()


def test_capture_discontinuities_reach_diagnostics(app, monkeypatch):
    stop = threading.Event()
    recorded = queue.Queue()
    fmt, log = {}, []
    monkeypatch.setattr(app.LOG, "write", log.append)

    class Recorder:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def record(self, numframes):
            if recorded.qsize():
                stop.set()
            else:
                warnings.warn("data discontinuity in recording", RuntimeWarning)
                warnings.warn("unrelated device warning", UserWarning)
            return np.zeros((numframes, 2), dtype="f")

    mic = SimpleNamespace(isloopback=True, channels=2, recorder=lambda **kw: Recorder())
    monkeypatch.setitem(sys.modules, "soundcard", SimpleNamespace(get_microphone=lambda *a, **k: mic))
    with pytest.warns(UserWarning, match="unrelated device warning"):
        previous = warnings.showwarning
        app.capture_soundcard("test", recorded, stop, fmt)
        assert warnings.showwarning is previous
    assert fmt["discontinuities"] == 1 and len(log) == 1
    assert isinstance(recorded.get_nowait(), app.CaptureGap)


def test_install_keeps_changed_shortcut_and_other_pair(tmp_path, monkeypatch):
    import setup_windows

    monkeypatch.setattr(setup_windows, "shell_folder", lambda code: tmp_path / str(code))
    for code in (16, 2):
        (tmp_path / str(code)).mkdir()
    link = tmp_path / "2" / "Sonos Stream Fixed 1.6.2.lnk"
    link.write_bytes(b"edited")
    (tmp_path / "start-menu.sha256").write_text("0" * 64)
    monkeypatch.setattr(setup_windows, "run_checked", lambda *a: pytest.fail("unexpected shortcut write"))
    with pytest.raises(RuntimeError, match="mismatch"):
        setup_windows.shortcut(tmp_path, "release")
    assert link.read_bytes() == b"edited"
    assert not list((tmp_path / "16").iterdir())


@pytest.mark.parametrize("preset", ["pure", "vinyl_classic", "cassette_type2"])
def test_calibration_includes_live_dsp_delay(app, preset):
    from latency_calibration import detect, probe_tones

    rate = 48000
    tone = probe_tones(rate)[0]
    samples = np.zeros((1024 * 12, 2), dtype="f")
    samples[1024:1024 + len(tone)] = 0.2 * tone[:, None]
    probe = iter(np.split(samples, 12))
    job = SimpleNamespace(busy=True, mix=lambda block: block + next(probe))
    live = encode_blocks(app, [np.zeros((1024, 2), dtype="f")] * 12, {"preset": preset},
                         "wav", ctrl={"calibration": job, "reinit_req": None})
    recording = np.frombuffer(live[44:], dtype="<i2")[::2].astype(float) / 32768
    delay, _ = detect(recording, tone, [1024 / rate], rate=rate)[0]
    assert delay is not None
    if preset == "pure":
        assert delay < 0.0001
    else:
        assert 0.003 < delay < 0.006


def stalled_session(app, stall_s, minutes=0.25, rate=48000):
    """Loud capture in virtual time; delivery freezes once, then the backlog arrives in a burst."""
    block = np.full((app.BLOCK_FRAMES, 2), 0.3, np.float32)
    stop, bus = threading.Event(), app.Broadcaster()
    now, index, written = [0.0], [0], []

    def due(i):
        at = (i + 1) * app.BLOCK_FRAMES / rate
        return 5.0 + stall_s if 5.0 <= at < 5.0 + stall_s else at

    def get(timeout):
        if now[0] > minutes * 60:
            stop.set()
            raise queue.Empty
        if due(index[0]) > now[0] + timeout:
            now[0] += max(timeout, 1e-4)
            raise queue.Empty
        now[0] = max(now[0], due(index[0]))
        index[0] += 1
        return block

    class Output:
        def __init__(self, broadcaster, rate):
            pass

        def write(self, x):
            written.append(x.copy())

        def close(self):
            pass

    app.OUTPUTS["wav"] = Output
    app.time = SimpleNamespace(monotonic=lambda: now[0], time=lambda: now[0])
    app._encode_loop(SimpleNamespace(get=get), bus, stop, {"preset": "pure"}, {"rate": rate}, "wav")
    return bus.stats, np.concatenate(written), now[0]


@pytest.mark.parametrize("stall_s", [0.015, 0.040, 0.090])
def test_short_stall_neither_inserts_silence_nor_drops_music(app, stall_s):
    stats, audio, _ = stalled_session(app, stall_s)
    assert stats["sil_blocks"] == 0 and stats["drift_drops"] == 0
    assert np.all(audio == np.float32(0.3))


def test_stall_within_capture_buffer_keeps_all_captured_music(app):
    stats, _, _ = stalled_session(app, 0.180)
    assert stats["sil_blocks"] > 0
    assert stats["drift_drops"] == 0


def test_long_stall_is_filled_and_latency_stays_bounded(app):
    stats, audio, elapsed = stalled_session(app, 1.0)
    assert stats["sil_blocks"] > 0
    assert abs(len(audio) / 48000 - elapsed) < 0.150


def test_capture_buffer_outlasts_a_stall_while_reads_stay_short(app, monkeypatch):
    opened, reads, stop, pcm = {}, [], threading.Event(), queue.Queue()

    class Recorder:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def record(self, numframes):
            reads.append(numframes)
            stop.set()
            return np.zeros((numframes, 2), np.float32)

    def recorder(**options):
        opened.update(options)
        return Recorder()

    mic = SimpleNamespace(isloopback=True, channels=2, recorder=recorder)
    monkeypatch.setitem(sys.modules, "soundcard", SimpleNamespace(get_microphone=lambda *a, **k: mic))
    monkeypatch.setattr(app, "device_rate", lambda mic: 48000)
    app.capture_soundcard("id", pcm, stop, {})
    assert opened["blocksize"] == 9600 and reads == [app.BLOCK_FRAMES]


@pytest.mark.parametrize("waiting", [0, 480])
def test_invented_silence_yields_to_waiting_audio(app, waiting):
    class Recorder:
        _idle_start_time = 123
        reads = 0

        def _capture_available_frames(self):
            return waiting

        def _record_chunk(self):
            self.reads += 1
            if self.reads == 1:
                return np.zeros(4800, np.float32)
            self._idle_start_time = None
            return np.full(960, 0.3, np.float32)

    recorder = Recorder()
    app.reject_false_idle(recorder)
    chunk = recorder._record_chunk()
    # Genuine idle time must still produce silence to keep the stream alive.
    assert (len(chunk), float(chunk.max())) == ((960, pytest.approx(0.3)) if waiting else (4800, 0.0))
    app.reject_false_idle(SimpleNamespace())


@pytest.mark.parametrize("previous, state, stall_age, expected", [
    ("PLAYING", "STOPPED", 12.7, True),
    ("TRANSITIONING", "STOPPED", 12.7, True),
    ("PLAYING", "STOPPED", None, False),
    ("PLAYING", "STOPPED", 60, False),
    ("PAUSED_PLAYBACK", "STOPPED", 5, False),
    ("PLAYING", "PAUSED_PLAYBACK", 5, False),
])
def test_only_a_stop_after_a_stall_counts_as_a_fault(app, previous, state, stall_age, expected):
    bus = app.Broadcaster()
    bus.last_stall_at = None if stall_age is None else 100 - stall_age
    bus.note_transport(previous, state, 100)
    assert bus.fault_stop is expected


def test_one_stall_excuses_only_one_stop(app):
    bus = app.Broadcaster()
    bus.last_stall_at = 90
    bus.note_transport("PLAYING", "STOPPED", 100)
    bus.note_transport("STOPPED", "PLAYING", 101)
    assert bus.fault_stop  # Not delivering yet, so later attempts stay allowed.
    bus.receiving = lambda: True
    bus.note_transport("PLAYING", "PLAYING", 102)
    bus.note_transport("PLAYING", "STOPPED", 103)
    assert not bus.fault_stop


def test_fault_retries_start_sooner_and_stay_bounded(app):
    policy = app.ReconnectPolicy()
    assert [t for t in range(200) if policy.due(t, False, True, fault=True)] == [2, 14, 38]


@pytest.mark.parametrize("stalled, auto, restarts", [(True, True, 1), (False, True, 0), (True, False, 0)])
def test_stopped_speaker_restarts_only_after_a_stall(app, monkeypatch, stalled, auto, restarts):
    streamer, coord, commands = mock_stream(app, monkeypatch)
    play = coord.play_uri

    def restart(uri, **kwargs):
        play(uri, **kwargs)
        coord.state = "PLAYING"

    coord.play_uri = restart
    streamer.auto_resync = auto
    bus = streamer.broadcaster
    try:
        time.sleep(2.5)  # Let the monitor see PLAYING first.
        if stalled:
            bus.last_stall_at = time.monotonic()
        coord.state = "STOPPED"
        deadline = time.monotonic() + 6
        while time.monotonic() < deadline and len(commands) < 1 + restarts:
            time.sleep(0.05)
        if not restarts:
            assert len(commands) == 1
        else:
            assert len(commands) == 2
            assert coord.state == "PLAYING"
    finally:
        streamer.stop()


def test_blocked_send_that_ends_in_a_disconnect_is_a_stall(app, monkeypatch):
    monkeypatch.setattr(app, "MAX_BACKLOG_S", 0.2)
    streamer, coord, _ = mock_stream(app, monkeypatch)
    bus = streamer.broadcaster
    try:
        sock = socket.create_connection(("127.0.0.1", streamer.port))
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.sendall(b"GET /stream.wav HTTP/1.1\r\nHost: x\r\n\r\n")
        deadline = time.monotonic() + 5
        while not bus.count() and time.monotonic() < deadline:
            time.sleep(0.01)
        for _ in range(100):  # Never read: the server's send blocks.
            bus.push(b"\0" * 400_000)
        time.sleep(0.6)
        assert bus.last_stall_at is None
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
        sock.close()
        deadline = time.monotonic() + 5
        while bus.last_stall_at is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert bus.last_stall_at is not None
    finally:
        streamer.stop()
