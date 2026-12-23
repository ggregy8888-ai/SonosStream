"""Comprehensive verification suite for Vinyl & Cassette analog presets and streaming DSP."""

from __future__ import annotations

import importlib.util
import sys
import time
from pathlib import Path

import numpy as np
import pytest
from scipy import signal

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from analog_artifacts import (  # noqa: E402
    apply_cassette_dropouts,
    generate_pink_noise,
    generate_tape_hiss,
    generate_vinyl_crackle,
)
from analog_presets import (  # noqa: E402
    PRESET_CONFIGS,
    AnalogPresetStreamProcessor,
    apply_analog_preset,
    apply_saturation,
    apply_wow_flutter,
    main as cli_main,
)

ALL_ACTIVE_PRESETS = [
    "vinyl_new",
    "vinyl_classic",
    "vinyl_old",
    "cassette_type2",
    "cassette_type1",
    "cassette_lofi",
]
ALL_PRESETS = ["none", *ALL_ACTIVE_PRESETS]


def _make_tone(freq_hz: float, duration_s: float, sr: int = 48000, amp: float = 0.25, stereo: bool = True):
    t = np.arange(int(round(duration_s * sr)), dtype=np.float64) / float(sr)
    x = amp * np.sin(2.0 * np.pi * freq_hz * t)
    if stereo:
        return np.column_stack((x, x)).astype(np.float32)
    return x.astype(np.float32)


def _band_rms(x: np.ndarray, sr: int, f_lo: float, f_hi: float) -> float:
    sos = signal.butter(4, [f_lo, f_hi], btype="bandpass", fs=sr, output="sos")
    y = signal.sosfilt(sos, x.astype(np.float64), axis=0)
    # skip initial transient
    skip = min(len(y) // 4, int(0.1 * sr))
    return float(np.sqrt(np.mean(y[skip:] ** 2)))


# ---------------------------------------------------------------- 1. Bypass, dtypes, shapes, determinism

@pytest.mark.parametrize("preset", ALL_PRESETS)
def test_output_dtype_shape_and_finite(preset: str):
    sr = 48000
    x_st = _make_tone(440.0, 0.5, sr=sr, stereo=True)
    y_st = apply_analog_preset(x_st, sr, preset=preset, seed=42)
    assert y_st.dtype == np.float32
    assert y_st.shape == x_st.shape
    assert np.all(np.isfinite(y_st))

    x_mono = _make_tone(440.0, 0.5, sr=sr, stereo=False)
    y_mono = apply_analog_preset(x_mono, sr, preset=preset, seed=42)
    assert y_mono.dtype == np.float32
    assert y_mono.shape == x_mono.shape
    assert np.all(np.isfinite(y_mono))

    zeros = np.zeros((1024, 2), dtype=np.float32)
    y_zero = apply_analog_preset(zeros, sr, preset=preset, seed=42)
    assert y_zero.dtype == np.float32
    assert y_zero.shape == zeros.shape
    assert np.all(np.isfinite(y_zero))

    empty = np.zeros((0, 2), dtype=np.float32)
    y_empty = apply_analog_preset(empty, sr, preset=preset, seed=42)
    assert y_empty.dtype == np.float32
    assert y_empty.shape == (0, 2)


def test_bypass_none_is_bit_exact():
    rng = np.random.default_rng(123)
    x = rng.standard_normal((2048, 2)).astype(np.float32) * 0.3
    y = apply_analog_preset(x, 44100, preset="none", seed=99)
    assert np.array_equal(x, y)
    assert y is not x


def test_unknown_preset_raises_value_error():
    x = _make_tone(440.0, 0.1, sr=48000)
    with pytest.raises(ValueError):
        apply_analog_preset(x, 48000, preset="unknown_tape")


@pytest.mark.parametrize("preset", ALL_ACTIVE_PRESETS)
def test_seed_determinism(preset: str):
    x = _make_tone(330.0, 1.0, sr=48000)
    y1 = apply_analog_preset(x, 48000, preset=preset, seed=777)
    y2 = apply_analog_preset(x, 48000, preset=preset, seed=777)
    y3 = apply_analog_preset(x, 48000, preset=preset, seed=778)
    assert np.array_equal(y1, y2)
    assert not np.array_equal(y1, y3)


# ---------------------------------------------------------------- 2. Saturation, 4x oversampling, DC-blocker, RMS matching

def test_4x_oversampling_reduces_aliasing_and_blocks_dc():
    sr = 48000
    n = sr
    t = np.arange(n, dtype=np.float64) / float(sr)
    # 15 kHz tone: 2nd harmonic = 30 kHz (aliases to 18 kHz), 3rd harmonic = 45 kHz (aliases to 3 kHz)
    x = 0.65 * np.sin(2.0 * np.pi * 15000.0 * t)
    x2 = np.column_stack((x, x))

    y_os = apply_saturation(x2, sr, mode="vinyl", drive=2.5, bias=0.10)
    # Compare against non-oversampled asymmetric waveshaper + 5 Hz DC blocker
    y_no_os = np.tanh(2.5 * (x2 + 0.10)) - np.tanh(2.5 * 0.10)
    dc_sos = signal.butter(1, 5.0, btype="highpass", fs=sr, output="sos")
    y_no_os = signal.sosfilt(dc_sos, y_no_os, axis=0)

    # Measure aliased 3 kHz component (3*15kHz = 45kHz -> 48k - 45k = 3kHz)
    alias_os = _band_rms(y_os, sr, 2500.0, 3500.0)
    alias_no_os = _band_rms(y_no_os, sr, 2500.0, 3500.0)
    assert alias_os < alias_no_os * 0.1

    # Verify 5 Hz DC blocker removes asymmetric bias offset
    assert abs(float(np.mean(y_os[sr // 2 :]))) < 1e-3


@pytest.mark.parametrize("mode", ["vinyl", "cassette"])
@pytest.mark.parametrize("amp_db", [-24.0, -14.0, -6.0])
def test_saturation_rms_matching_and_gain_cap(mode: str, amp_db: float):
    sr = 48000
    t = np.arange(sr, dtype=np.float64) / float(sr)
    amp = 10.0 ** (amp_db / 20.0)
    x = amp * np.sin(2.0 * np.pi * 500.0 * t)
    x2 = np.column_stack((x, x))

    y = apply_saturation(x2, sr, mode=mode, drive=2.3, bias=0.10, pre_emph_hz=4000.0, pre_emph_db=3.0)
    rms_in = float(np.sqrt(np.mean(x2 ** 2)))
    rms_out = float(np.sqrt(np.mean(y ** 2)))
    ratio_db = 20.0 * np.log10(rms_out / rms_in)
    assert abs(ratio_db) < 0.25

    # Ensure even with a pathological low-output case, compensation cannot exceed +6 dB
    quiet = x2 * 1e-3
    yq = apply_saturation(quiet, sr, mode=mode, drive=0.2, bias=0.0)
    gain_db = 20.0 * np.log10(np.sqrt(np.mean(yq ** 2)) / np.sqrt(np.mean(quiet ** 2)))
    assert gain_db <= 6.05


# ---------------------------------------------------------------- 3. Spectral & stereo EQ characteristics

def test_vinyl_elliptical_eq_monos_side_bass():
    sr = 48000
    n = sr * 2
    t = np.arange(n, dtype=np.float64) / float(sr)
    # 50 Hz pure out-of-phase Side tone vs 500 Hz Side tone
    low_side = 0.2 * np.sin(2.0 * np.pi * 50.0 * t)
    high_side = 0.2 * np.sin(2.0 * np.pi * 500.0 * t)
    sig_low = np.column_stack((low_side, -low_side)).astype(np.float32)
    sig_high = np.column_stack((high_side, -high_side)).astype(np.float32)

    y_low = apply_analog_preset(sig_low, sr, preset="vinyl_old", seed=42)
    y_high = apply_analog_preset(sig_high, sr, preset="vinyl_old", seed=42)

    side_low_rms = float(np.sqrt(np.mean((0.5 * (y_low[sr // 2 :, 0] - y_low[sr // 2 :, 1])) ** 2)))
    side_high_rms = float(np.sqrt(np.mean((0.5 * (y_high[sr // 2 :, 0] - y_high[sr // 2 :, 1])) ** 2)))
    # 50 Hz is >1.8 octaves below 180 Hz (12 dB/oct -> >20 dB attenuation relative to 500 Hz)
    assert 20.0 * np.log10(side_high_rms / max(side_low_rms, 1e-9)) > 16.0


def test_preset_lpf_and_head_bump_progression():
    sr = 48000
    rng = np.random.default_rng(10)
    white = (rng.standard_normal((sr * 2, 2)) * 0.08).astype(np.float32)

    # Check high-frequency rolloff ordering across vinyl and cassette presets
    hf_vinyl = [_band_rms(apply_analog_preset(white, sr, p, seed=42), sr, 10000.0, 18000.0)
                for p in ("vinyl_new", "vinyl_classic", "vinyl_old")]
    assert hf_vinyl[0] > hf_vinyl[1] > hf_vinyl[2]

    hf_cass = [_band_rms(apply_analog_preset(white, sr, p, seed=42), sr, 8000.0, 16000.0)
               for p in ("cassette_type2", "cassette_type1", "cassette_lofi")]
    assert hf_cass[0] > hf_cass[1] > hf_cass[2]

    # Check cassette_type1 head bump boost around 65 Hz vs 200 Hz
    y_t1 = apply_analog_preset(white, sr, "cassette_type1", seed=42)
    rms_bump = _band_rms(y_t1, sr, 55.0, 75.0) / np.sqrt(20.0)
    rms_ref = _band_rms(y_t1, sr, 190.0, 210.0) / np.sqrt(20.0)
    assert 20.0 * np.log10(rms_bump / rms_ref) > 1.5


# ---------------------------------------------------------------- 4. Procedural artifacts & wow/flutter

def test_vinyl_crackle_levels_crosstalk_and_scratch_period():
    sr = 48000
    dur_s = 6.0
    n = int(dur_s * sr)

    c_new = generate_vinyl_crackle(n, sr, dust_per_sec=5.0, pops_per_sec=0.1, level_dbfs=-58.0, scratch=False, seed=42)
    c_cls = generate_vinyl_crackle(n, sr, dust_per_sec=18.0, pops_per_sec=0.6, level_dbfs=-48.0, scratch=False, seed=42)
    c_old = generate_vinyl_crackle(n, sr, dust_per_sec=40.0, pops_per_sec=1.8, level_dbfs=-40.0, scratch=True, seed=42)

    rms = [float(np.sqrt(np.mean(c ** 2))) for c in (c_new, c_cls, c_old)]
    assert rms[0] < rms[1] < rms[2]
    assert abs(20.0 * np.log10(rms[1]) - (-48.0)) < 4.0

    # Verify 15% crosstalk correlation > 0.15 between L and R when scratch=False
    corr = float(np.corrcoef(c_cls[:, 0], c_cls[:, 1])[0, 1])
    assert 0.15 <= corr <= 0.45

    # Verify periodic scratch ticks ~1.800 s apart with scratch=True and isolated scratch
    c_scr = generate_vinyl_crackle(int(6.0 * sr), sr, dust_per_sec=0.0, pops_per_sec=0.0,
                                   level_dbfs=-40.0, scratch=True, seed=42)
    env = np.max(np.abs(c_scr), axis=1)
    peaks, _ = signal.find_peaks(env, height=0.3 * float(np.max(env)), distance=int(1.2 * sr))
    assert len(peaks) >= 3
    diffs_s = np.diff(peaks) / float(sr)
    assert np.all(np.abs(diffs_s - 1.800) < 0.01)


def test_vinyl_clicks_are_discrete_non_ringing_pulses():
    sr = 48000
    cfg = PRESET_CONFIGS["vinyl_classic"]
    clicks = generate_vinyl_crackle(
        sr * 8,
        sr,
        dust_per_sec=cfg.dust_per_sec,
        pops_per_sec=cfg.pops_per_sec,
        level_dbfs=cfg.crackle_dbfs,
        scratch=cfg.scratch,
        seed=42,
    )
    # Discrete clicks must leave >90% of samples completely quiet between events (not continuous crackle)
    quiet_ratio = float(np.mean(np.max(np.abs(clicks), axis=1) < 2e-4))
    assert quiet_ratio > 0.90

    # Warm woody/phono click & pop body (80-2500 Hz) must dominate over 4.5-12 kHz static fizz
    body_rms = _band_rms(clicks, sr, 80.0, 2500.0)
    fizz_rms = _band_rms(clicks, sr, 4500.0, 12000.0)
    assert body_rms > 3.0 * fizz_rms


def test_pink_noise_and_tape_hiss_calibration():
    sr = 48000
    n = sr * 4
    pink = generate_pink_noise(n, sr, level_dbfs=-60.0, rng=42)
    hiss = generate_tape_hiss(n, sr, level_dbfs=-54.0, rng=42)
    assert abs(20.0 * np.log10(np.sqrt(np.mean(pink ** 2))) - (-60.0)) < 1.5
    assert abs(20.0 * np.log10(np.sqrt(np.mean(hiss ** 2))) - (-54.0)) < 1.5
    # Tape hiss must have much more energy in 1-12 kHz than below 400 Hz
    assert _band_rms(hiss, sr, 1000.0, 12000.0) > 4.0 * _band_rms(hiss, sr, 40.0, 400.0)


def test_cassette_dropouts_bypass_and_wallace_loss():
    sr = 48000
    x = _make_tone(6000.0, 4.0, sr=sr, amp=0.3).astype(np.float64)
    y_off = apply_cassette_dropouts(x, sr, wear=0.0, seed=42)
    assert np.array_equal(x, y_off)

    y_worn = apply_cassette_dropouts(x, sr, wear=0.65, seed=42)
    # During dropouts, high-frequency amplitude dips well below baseline
    assert float(np.min(np.abs(y_worn[sr // 2 :]))) < 0.01 or float(np.sqrt(np.mean(y_worn ** 2))) < float(np.sqrt(np.mean(x ** 2))) * 0.96
    # Verify actual RMS drop occurred
    assert float(np.sqrt(np.mean(y_worn ** 2))) < float(np.sqrt(np.mean(x ** 2))) * 0.99


def test_wow_flutter_pitch_and_azimuth_modulation():
    sr = 48000
    x = _make_tone(2000.0, 2.5, sr=sr, amp=0.3).astype(np.float64)
    y = apply_wow_flutter(x, sr, media_type="cassette", wow_pct=0.45, flutter_pct=0.16, azimuth_ms=0.22, seed=42)
    # Instantaneous phase difference between L and R varies due to 0.25 Hz azimuth drift
    ana_l = signal.hilbert(y[sr // 4 :, 0])
    ana_r = signal.hilbert(y[sr // 4 :, 1])
    phase_diff = np.unwrap(np.angle(ana_l * np.conj(ana_r)))
    assert float(np.ptp(phase_diff)) > 0.5  # >0.5 rad L/R phase swing at 2 kHz for 0.22 ms azimuth


# ---------------------------------------------------------------- 5. Real-time streaming processor & sonos_stream.pyw integration

@pytest.mark.parametrize("preset", ALL_PRESETS)
def test_stream_processor_continuity_and_realtime_budget(preset: str):
    sr = 48000
    proc = AnalogPresetStreamProcessor(sr, preset=preset, seed=42)
    x = _make_tone(440.0, 100 * 1024 / sr, sr=sr, amp=0.25)

    blocks = []
    t0 = time.perf_counter()
    for i in range(100):
        blk = x[i * 1024 : (i + 1) * 1024]
        out = proc.process(blk)
        assert out.dtype == np.float32
        assert out.shape == (1024, 2)
        assert np.all(np.isfinite(out))
        blocks.append(out)
    elapsed_ms_per_block = (time.perf_counter() - t0) * 1000.0 / 100.0
    assert elapsed_ms_per_block < 5.0  # Real-time 1024-sample block at 48 kHz is 21.3 ms

    # Check no huge boundary clicks across blocks on clean 440 Hz tone
    y = np.vstack(blocks)
    if preset in ("none", "vinyl_new", "cassette_type2"):
        diffs = np.abs(np.diff(y[sr // 4 :], axis=0))
        assert float(np.max(diffs)) < 0.08


def test_stream_processor_live_preset_crossfade():
    sr = 48000
    proc = AnalogPresetStreamProcessor(sr, preset="none", seed=42)
    x = _make_tone(440.0, 0.2, sr=sr, amp=0.3)
    b1 = proc.process(x[:1024], preset="none")
    b2 = proc.process(x[1024:2048], preset="cassette_type1")
    b3 = proc.process(x[2048:3072], preset="vinyl_classic")
    assert b1.shape == b2.shape == b3.shape == (1024, 2)
    assert np.all(np.isfinite(np.vstack([b1, b2, b3])))


def test_sonos_stream_integration_and_cli(tmp_path: Path):
    from scipy.io import wavfile

    # Load sonos_stream.pyw as module and verify process_block works with AnalogPresetStreamProcessor
    spec = importlib.util.spec_from_file_location("sonos_stream_mod", str(ROOT / "sonos_stream.pyw"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    proc = mod.AnalogPresetStreamProcessor(44100, preset="cassette_type1", seed=42)
    blk = _make_tone(440.0, 1024 / 44100, sr=44100, amp=0.3)
    pcm = mod.process_block(blk, proc, {"preset": "cassette_type1"})
    assert isinstance(pcm, (bytes, bytearray))
    assert len(pcm) == 1024 * 2 * 2  # stereo PCM16

    # Verify parse_args accepts --preset, --format, and --seed
    parsed = mod.parse_args(["--preset", "vinyl_old", "--format", "flac", "--seed", "7"])
    assert parsed.preset == "vinyl_old"
    assert parsed.out_fmt == "flac"
    assert parsed.seed == 7

    # Verify standalone WAV CLI in analog_presets.py
    in_wav = tmp_path / "in.wav"
    out_wav = tmp_path / "out.wav"
    wavfile.write(str(in_wav), 44100, _make_tone(440.0, 0.25, sr=44100, amp=0.3))
    rc = cli_main([str(in_wav), str(out_wav), "--preset", "vinyl_classic", "--seed", "42"])
    assert rc == 0
    sr_out, data_out = wavfile.read(str(out_wav))
    assert sr_out == 44100
    assert data_out.shape == (int(0.25 * 44100), 2)


def _load_sonos_stream_module():
    spec = importlib.util.spec_from_file_location("sonos_stream_mod", str(ROOT / "sonos_stream.pyw"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_wav_flac_mp3_outputs_with_analog_presets():
    mod = _load_sonos_stream_module()
    sr = 48000
    x = _make_tone(440.0, 4096 / sr, sr=sr, amp=0.25)

    for fmt_key in ("wav", "flac", "mp3"):
        b = mod.Broadcaster()
        b.reset(need_preamble=(fmt_key != "mp3"))
        out = mod.OUTPUTS[fmt_key](b, sr)
        proc = mod.AnalogPresetStreamProcessor(sr, preset="vinyl_classic", seed=42)
        for i in range(4):
            blk = mod.process_float(x[i * 1024 : (i + 1) * 1024], proc, {"preset": "vinyl_classic"})
            out.write(blk)
        out.close()

        assert b.ready.is_set()
        q, _ = b.add()
        if fmt_key == "wav":
            assert b.preamble[:4] == b"RIFF"
            assert b.preamble[8:12] == b"WAVE"
        elif fmt_key == "flac":
            assert b.preamble[:4] == b"fLaC"
        assert b.stats["pushed_bytes"] > 0
        b.remove(q)


def test_broadcaster_overflow_keeps_tuples_and_flush_bumps_gen():
    mod = _load_sonos_stream_module()
    b = mod.Broadcaster()
    q, gen0 = b.add()
    for i in range(450):  # exceed maxsize=400
        b.push(f"chunk-{i}".encode())
    assert q.qsize() == 400
    while not q.empty():
        item = q.get_nowait()
        assert isinstance(item, tuple) and len(item) == 2
        ts, payload = item
        assert isinstance(ts, float) and isinstance(payload, bytes)

    b.push(b"stale")
    b.flush_and_bump_gen(need_preamble=True)
    assert b.gen == gen0 + 1
    assert q.qsize() == 0
    b.remove(q)


def test_audio_streamer_resync_and_drift_limiter():
    import http.client

    mod = _load_sonos_stream_module()

    def burst_capture(source_id, pcm_q, stop):
        # Push a fast 200ms burst of silence + tone at startup, then pace normally
        blk = np.zeros((1024, 2), dtype=np.float32)
        for _ in range(15):
            if stop.is_set():
                return
            pcm_q.put(blk)
        while not stop.wait(0.02):
            pcm_q.put(_make_tone(440.0, 1024 / 44100, sr=44100, amp=0.1))

    def fetch_head(port, path, nbytes):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            assert resp.status == 200
            return resp.read(nbytes)
        finally:
            conn.close()

    streamer = mod.AudioStreamer(capture_fn=burst_capture)
    try:
        streamer.start("dummy", preset_state={"preset": "none", "seed": 42}, out_fmt="wav", auto_resync=False)
        assert streamer.broadcaster.ready.wait(timeout=3.0)
        time.sleep(0.25)
        # Drift limiter should have dropped excess burst frames above +65ms lead
        assert streamer.broadcaster.stats["drift_drops"] > 0

        # Verify HTTP /stream.wav serves RIFF header
        hdr = fetch_head(streamer.port, "/stream.wav", 12)
        assert hdr[:4] == b"RIFF" and hdr[8:12] == b"WAVE"

        # Resync on the SAME format (wav -> wav) without stopping capture or server
        old_gen = streamer.broadcaster.gen
        assert streamer.resync(reason="test-same-fmt") is True
        assert streamer.broadcaster.gen > old_gen
        assert streamer.broadcaster.ready.wait(timeout=3.0)
        hdr2 = fetch_head(streamer.port, "/stream.wav?r=1", 12)
        assert hdr2[:4] == b"RIFF" and hdr2[8:12] == b"WAVE"

        # Resync switching format live (wav -> flac)
        assert streamer.resync(new_fmt="flac", reason="test-flac") is True
        assert streamer.broadcaster.ready.wait(timeout=3.0)
        hdr3 = fetch_head(streamer.port, "/stream.flac", 4)
        assert hdr3 == b"fLaC"
    finally:
        streamer.stop()



def test_video_api_is_separate_and_audio_survives_occupied_ports(monkeypatch):
    import http.client
    import json
    import threading

    mod = _load_sonos_stream_module()
    state = {"app": "SonosStreamFixed160", "playing": True}
    occupied = mod.SonosHTTPServer(("127.0.0.1", 0), mod.VideoStateHandler)
    monkeypatch.setattr(mod, "VIDEO_API_PORTS", (occupied.server_port, 0))

    def request(server, method, path):
        conn = http.client.HTTPConnection(*server.server_address, timeout=2.0)
        try:
            conn.request(method, path)
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    api = audio = None
    stop = threading.Event()
    try:
        api = mod.start_video_api(lambda: state)
        assert api.server_address[0] == "127.0.0.1"
        assert api.server_port != occupied.server_port
        status, body = request(api, "GET", "/api/state")
        assert status == 200 and json.loads(body) == state
        assert request(api, "GET", "/stream.wav")[0] == 404

        monkeypatch.setattr(mod, "VIDEO_API_PORTS", (occupied.server_port,))
        assert mod.start_video_api(lambda: state) is None
        audio = mod.start_http_server(mod.Broadcaster(), stop)
        assert audio.server_port != occupied.server_port
        assert request(audio, "HEAD", "/stream.wav")[0] == 200
        assert request(audio, "GET", "/api/state")[0] == 404
        audio.allowed_clients = frozenset()
        assert request(audio, "HEAD", "/stream.wav")[0] == 403
        assert request(audio, "GET", "/stream.wav")[0] == 403
    finally:
        stop.set()
        for server in (api, audio):
            if server is not None:
                server.shutdown()
                server.server_close()
        occupied.server_close()


def test_stop_finishes_after_pending_sonos_resync(monkeypatch):
    import threading
    from types import SimpleNamespace

    mod = _load_sonos_stream_module()
    started_resync = threading.Event()
    finish_resync = threading.Event()
    commands = []
    errors = []

    def play(uri, **kwargs):
        if "?r=" in uri:
            started_resync.set()
            assert finish_resync.wait(3.0)
        coordinator.uri = uri
        commands.append("play")

    coordinator = SimpleNamespace(
        ip_address="127.0.0.1", play_uri=play, stop=lambda: commands.append("stop"),
        get_current_media_info=lambda: {"uri": coordinator.uri},
    )
    monkeypatch.setattr(mod, "sonos_coordinator", lambda ip: coordinator)
    monkeypatch.setattr(mod, "local_ip_towards", lambda ip: "127.0.0.1")
    def capture(source_id, pcm_q, stop):
        pcm_q.put(np.zeros((1024, 2), dtype=np.float32))
        stop.wait()

    streamer = mod.AudioStreamer(capture_fn=capture)
    resync = stop_worker = None

    def reset():
        try:
            streamer.resync()
        except Exception as e:
            errors.append(e)

    try:
        streamer.start("dummy", speaker_ip="127.0.0.1", auto_resync=False)
        old_session = streamer.stop_event
        resync = threading.Thread(target=reset, daemon=True)
        resync.start()
        assert started_resync.wait(2.0)
        stop_worker = threading.Thread(target=streamer.stop, daemon=True)
        stop_worker.start()
        assert old_session.wait(1.0)
        assert commands == ["play"]
        finish_resync.set()
        resync.join(2.0)
        stop_worker.join(2.0)
        assert not resync.is_alive() and not stop_worker.is_alive()
        assert not errors
        assert commands == ["play", "play", "stop"]

        streamer.start("dummy", speaker_ip="127.0.0.1", auto_resync=False)
        assert streamer.resync(session=old_session) is False
        assert commands == ["play", "play", "stop", "play"]
        coordinator.uri = "x-rincon-queue:RINCON_TEST#0"
        assert streamer.resync(reason="auto-pause") is False
        streamer.stop()
        assert commands == ["play", "play", "stop", "play"]
    finally:
        finish_resync.set()
        streamer.stop()


def test_capture_stops_with_a_full_pcm_queue(monkeypatch):
    import queue
    import threading
    from types import SimpleNamespace

    mod = _load_sonos_stream_module()
    recorded = threading.Event()
    released = threading.Event()
    stop = threading.Event()
    pcm = queue.Queue(maxsize=1)
    pcm.put(np.zeros((1024, 2), dtype=np.float32))

    class Recorder:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            released.set()

        def record(self, numframes):
            recorded.set()
            return np.zeros((numframes, 2), dtype=np.float32)

    mic = SimpleNamespace(channels=2, recorder=lambda **opts: Recorder())
    monkeypatch.setitem(sys.modules, "soundcard", SimpleNamespace(get_microphone=lambda *a, **k: mic))
    monkeypatch.setattr(mod, "device_rate", lambda device: 48000)

    worker = threading.Thread(target=mod.capture_soundcard, args=("dummy", pcm, stop), daemon=True)
    worker.start()
    try:
        assert recorded.wait(1.0)
        stop.set()
        assert released.wait(1.0)
        assert pcm.full()
    finally:
        stop.set()
        pcm.get_nowait()
        worker.join(1.0)


def test_latency_detection_rejects_silence():
    from measure_latency import RATE, detect, sweep

    template = sweep()
    samples = np.zeros(2 * RATE, dtype=np.float32)
    assert detect(samples, template, [0.5]) == [(None, 0.0)]

    offset = int(0.9 * RATE)
    samples[offset:offset + len(template)] = template
    [(delay, _)] = detect(samples, template, [0.5])
    assert abs(delay - 0.4) < 1 / RATE


def test_wav_cli_centers_unsigned_pcm(tmp_path):
    from scipy.io import wavfile

    src = tmp_path / "input.wav"
    dst = tmp_path / "output.wav"
    wavfile.write(src, 48000, np.array([0, 128, 255], dtype=np.uint8))
    assert cli_main([str(src), str(dst), "--preset", "none"]) == 0
    _, audio = wavfile.read(dst)
    np.testing.assert_array_equal(audio, [-1.0, 0.0, 127.0 / 128.0])



def test_wav_cli_rejects_surround_instead_of_discarding_the_center(tmp_path):
    from analog_presets import main
    from scipy.io import wavfile

    source = tmp_path / "surround.wav"
    destination = tmp_path / "output.wav"
    surround = np.zeros((480, 6), dtype=np.int16)
    surround[:, 2] = 1000
    wavfile.write(source, 48000, surround)
    with pytest.raises(SystemExit):
        main([str(source), str(destination), "--preset", "vinyl_new"])
    assert not destination.exists()


def test_loopback_gap_silence_follows_the_audio_clock(monkeypatch):
    from queue import Empty
    from threading import Event
    from types import SimpleNamespace

    mod = _load_sonos_stream_module()
    rate = 48000
    elapsed = 0.0
    start = None
    samples = 0
    stop = Event()

    def get_block(timeout):
        nonlocal start, elapsed
        if start is None:
            elapsed += timeout
            start = elapsed
            raise Empty
        # Simulate Windows waking a few ms late after waiting on an empty queue.
        if timeout:
            elapsed += timeout + 0.007
        if elapsed - start > 10:
            stop.set()
        raise Empty

    class Output:
        def __init__(self, broadcaster, rate):
            pass

        def write(self, block):
            nonlocal samples
            samples += len(block)

        def close(self):
            pass

    monkeypatch.setitem(mod.OUTPUTS, "wav", Output)
    monkeypatch.setattr(mod, "time", SimpleNamespace(time=lambda: elapsed, monotonic=lambda: elapsed))
    mod._encode_loop(SimpleNamespace(get=get_block), mod.Broadcaster(), stop, fmt={"rate": rate})
    # Output trails the clock by the fixed late-block allowance, without drifting.
    lag = round((elapsed - start) * rate) - samples
    assert 0 <= lag < round(rate * mod.SILENCE_GRACE_S) + 2 * mod.BLOCK_FRAMES


def test_calibration_rejects_uncertain_or_out_of_range_delay():
    from latency_calibration import estimate_delay, probe_tones

    rate = 16000
    sent = [0.5, 6.5, 12.5]
    tones = probe_tones(rate)

    def simulate(delays):
        rng = np.random.default_rng(42)
        audio = rng.normal(0.0, 0.002, rate * 19).astype(np.float32)
        for t, delay, tone in zip(sent, delays, tones):
            if delay is not None:
                start = round((t + delay) * rate)
                if start + len(tone) <= len(audio):
                    audio[start:start + len(tone)] += 0.04 * tone
        return audio

    assert abs(estimate_delay(simulate([1.24, None, 1.26]), rate, sent, 5) - 1250) < 3
    with pytest.raises(RuntimeError):
        estimate_delay(simulate([None, 1.25, None]), rate, sent, 5)
    with pytest.raises(RuntimeError):
        estimate_delay(simulate([1.0, 2.0, 3.0]), rate, sent, 5)
    with pytest.raises(RuntimeError):
        estimate_delay(simulate([5.2, 5.2, 5.2]), rate, sent, 5)
    for late_delay in (6.0, 6.8, 7.0, 12.1):
        with pytest.raises(RuntimeError):
            estimate_delay(simulate([late_delay] * 3), rate, sent, 5)
    # Clean recordings must also reject the small cross-correlation between chirps.
    clean = np.zeros(19 * rate, dtype=np.float32)
    for t, tone in zip(sent[:2], tones):
        start = round((t + 7.0) * rate)
        clean[start:start + len(tone)] = tone
    with pytest.raises(RuntimeError):
        estimate_delay(clean, rate, sent, 5)


def test_calibration_recovers_a_synthetic_sonos_return(monkeypatch):
    from threading import Event
    from types import SimpleNamespace
    import latency_calibration as lc

    rate = 16000
    cursor = 0
    heard = np.zeros(20 * rate, dtype=np.float32)
    latency = round(1.24 * rate)
    calibration = lc.LatencyCalibration(rate, Event(), 5)
    closed = Event()

    class Recorder:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            closed.set()

        def record(self, numframes):
            nonlocal cursor
            block = np.zeros((numframes, 2), dtype=np.float32)
            mixed = calibration.mix(block)
            assert not block.any()
            heard[cursor + latency:cursor + latency + numframes] = mixed[:, 0]
            samples = heard[cursor:cursor + numframes].copy()
            cursor += numframes
            return samples[:, None]

    monkeypatch.setattr(lc, "time", SimpleNamespace(perf_counter=lambda: cursor / rate))
    mic = SimpleNamespace(recorder=lambda **options: Recorder())
    calibration.record(mic, rate)
    result = calibration.snapshot()
    assert closed.is_set()
    assert result["status"] == "measured"
    assert abs(result["delay_ms"] - 1240) < 3
    calibration.mark_applied()
    assert calibration.snapshot()["status"] == "done"


def test_video_api_requires_an_explicit_calibration_post(monkeypatch):
    import http.client

    mod = _load_sonos_stream_module()
    monkeypatch.setattr(mod, "VIDEO_API_PORTS", (0,))
    requests = []
    server = mod.start_video_api(
        lambda: {"app": "SonosStreamFixed160"}, lambda *, apply: requests.append(apply)
    )

    def send(method, headers=None, path="/api/calibrate"):
        conn = http.client.HTTPConnection(*server.server_address, timeout=2.0)
        try:
            conn.request(method, path, headers=headers or {})
            response = conn.getresponse()
            response.read()
            return response.status
        finally:
            conn.close()

    try:
        assert send("GET") == 404
        assert send("OPTIONS") == 501
        assert send("POST") == 403
        assert send("POST", {"X-Sonos-Calibration": "1", "Origin": "https://example.test"}) == 403
        assert send("POST", {"X-Sonos-Calibration": "1", "Host": "example.test"}) == 400
        assert requests == []
        assert send("POST", {"X-Sonos-Calibration": "1", "Origin": "chrome-extension://example"}) == 202
        assert send("POST", {"X-Sonos-Calibration": "1"}, "/api/calibrate?apply=0") == 202
        assert requests == [True, False]
    finally:
        server.shutdown()
        server.server_close()


def test_calibration_stop_prevents_additional_tones(monkeypatch):
    from threading import Event
    from types import SimpleNamespace
    import latency_calibration as lc

    monkeypatch.setattr(lc, "time", SimpleNamespace(perf_counter=lambda: 10.0))
    stop = Event()
    calibration = lc.LatencyCalibration(16000, stop, 5)
    calibration._next_probe = 0.0
    audio = np.zeros((1024, 2), dtype=np.float32)
    assert np.any(calibration.mix(audio))
    stop.set()
    assert calibration.mix(audio) is audio
    calibration.cancel("Playback stopped.")
    assert calibration.snapshot() == {"status": "error", "message": "Playback stopped."}


def test_no_cyrillic_in_project_files():
    import re

    cyrillic_re = re.compile(r"[\u0400-\u04FF]")
    exts = {".py", ".pyw", ".bat", ".js", ".json", ".txt", ".md"}
    offenders: list[str] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in exts:
            continue
        if any(part in {"__pycache__", ".pytest_cache"} for part in path.parts):
            continue
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if cyrillic_re.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{lineno}: {line.strip()}")
    assert not offenders, "Found non-English Cyrillic text:\n" + "\n".join(offenders[:20])
