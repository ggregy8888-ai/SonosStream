"""Preset loudness against clean sound, and the noise gate used in silence."""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache
import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest
from scipy import signal

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import analog_presets  # noqa: E402
from analog_presets import (  # noqa: E402
    PRESET_CONFIGS,
    AnalogPresetStreamProcessor,
    apply_analog_preset,
)
import stream_settings  # noqa: E402
from studio import Tuning, load_library  # noqa: E402

ANALOG = [key for key in PRESET_CONFIGS if key != "none"]


def _k_weighting(rate):
    """The two BS.1770 filters for any sample rate."""
    k = np.tan(np.pi * 1681.974450955533 / rate)
    q, vh = 0.7071752369554196, 10 ** (3.999843853973347 / 20)
    vb, a0 = vh ** 0.4996667741545416, 1 + k / q + k * k
    shelf = [(vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0,
             1, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0]
    k, q = np.tan(np.pi * 38.13547087602444 / rate), 0.5003270373238773
    a0 = 1 + k / q + k * k
    return np.array([shelf, [1, -2, 1, 1, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0]])


def _lufs(x, rate):
    """Gated integrated loudness, skipping the processor's first 250 ms."""
    y = signal.sosfilt(_k_weighting(rate), np.asarray(x, np.float64), axis=0)[rate // 4:]
    size, hop = round(0.4 * rate), round(0.1 * rate)
    power = np.array([np.mean(y[i:i + size] ** 2, axis=0).sum()
                      for i in range(0, len(y) - size + 1, hop)])
    power = power[power > 10 ** ((-70 + 0.691) / 10)]
    power = power[power > power.mean() / 10]
    return -0.691 + 10 * np.log10(power.mean())


@lru_cache(maxsize=None)
def _music(kind, rate, level):
    """Deterministic stereo material with a music-like spectrum and dynamics."""
    rng = np.random.default_rng(sum(map(ord, kind)))
    n = 4 * rate
    t = np.arange(n) / rate
    x = np.zeros((n, 2))

    def noise(low, high):
        sos = signal.butter(2, (low, high), btype="bandpass", fs=rate, output="sos")
        return signal.sosfilt(sos, rng.standard_normal((n, 2)), axis=0)

    def note(freq, harmonics, rolloff):
        return sum(np.sin(2 * np.pi * freq * h * t + rng.uniform(0, 6.28)) / h ** rolloff
                   for h in range(1, harmonics + 1) if freq * h < 0.45 * rate)

    if kind == "groove":  # kick, bass, chords and hats
        beat = t % 0.5
        x += (0.8 * np.sin(2 * np.pi * (50 * beat - 2 * np.exp(-beat / 0.03)))
              * np.exp(-beat / 0.1))[:, None]
        x += (0.25 * note(55, 12, 1.4))[:, None]
        for f, pan in ((220, 0.3), (277.18, 0.5), (329.63, 0.7)):
            x += 0.3 * note(f, 14, 1.1)[:, None] * [1 - pan, pan]
        x += 0.25 * noise(700, 6000) * np.exp(-((t + 0.5) % 1.0) / 0.08)[:, None]  # snare
        x += 0.25 * noise(4000, 14000) * np.exp(-(t % 0.25) / 0.03)[:, None]  # hats
    elif kind == "plucks":  # decaying notes with accents
        notes = [110, 164.81, 220, 261.63, 329.63, 440, 329.63, 196]
        for i in range(16):
            start = int(i * 0.25 * rate)
            tail = t[:n - start]
            tone = note(notes[i % 8], 16, 1.1)[:len(tail)]
            env = np.minimum(tail / 0.005, 1) * np.exp(-tail / 0.35)
            level_i = rng.uniform(0.2, 1)
            x[start:] += (level_i * tone * env)[:, None] * [0.6, 0.4 + 0.2 * (i % 2)]
            pick = noise(1500, 12000)[:len(tail)] * np.exp(-tail / 0.012)[:, None]
            x[start:] += 0.3 * level_i * pick
    else:  # broadband, tilted like a full mix, with phrase dynamics
        raw = noise(30, 16000)
        raw = signal.lfilter([0.049922035, -0.095993537, 0.050612699, -0.004408786],
                             [1.0, -2.494956002, 2.017265875, -0.522189400], raw, axis=0)  # pink
        sos = signal.butter(1, 900, fs=rate, output="sos")
        x = 0.8 * signal.sosfilt(sos, raw, axis=0) + 0.2 * raw
        x *= 10 ** (np.interp(t, np.arange(13) / 3, rng.uniform(-14, 0, 13)) / 20)[:, None]

    for _ in range(3):  # reach the target while keeping real-world sample peaks
        x = np.clip(x * 10 ** ((level - _lufs(x, rate)) / 20), -0.96, 0.96)
    return x.astype(np.float32)


def _render(preset, x, rate=48000, block=1024, **controls):
    processor = AnalogPresetStreamProcessor(rate, preset)
    processor.tuning = Tuning(**controls)
    return np.vstack([processor.process(x[i:i + block]) for i in range(0, len(x), block)])


@lru_cache(maxsize=None)
def _app():
    spec = importlib.util.spec_from_file_location("sonos_level", ROOT / "sonos_stream.pyw")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- loudness

@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("preset", ANALOG)
def test_preset_is_as_loud_as_clean(preset, rate):
    app = _app()
    live, offline = [], []
    for kind, level in (("groove", -12), ("plucks", -23), ("noise", -18)):
        x = _music(kind, rate, level)
        clean = _lufs(app.process_float(x, None, {"preset": "none"}), rate)
        state = {"preset": preset, "tuning": Tuning()}
        processor = AnalogPresetStreamProcessor(rate, preset)
        out = np.vstack([app.process_float(x[i:i + 1024], processor, state)
                         for i in range(0, len(x), 1024)])
        live.append(_lufs(out, rate) - clean)
        offline.append(_lufs(apply_analog_preset(x, rate, preset), rate) - clean)
    assert abs(np.mean(live)) <= 0.3, live
    assert abs(np.mean(offline)) <= 0.3, offline


@pytest.mark.parametrize("preset", ANALOG)
def test_level_match_is_one_constant_gain(preset, monkeypatch):
    x = _music("groove", 48000, -12)[:48000]
    matched = _render(preset, x), apply_analog_preset(x, 48000, preset)
    gain = 10 ** (PRESET_CONFIGS[preset].makeup_db / 20)
    assert PRESET_CONFIGS[preset].makeup_db != 0  # every preset needs its own entry
    monkeypatch.setitem(analog_presets.PRESET_CONFIGS, preset,
                        replace(PRESET_CONFIGS[preset], makeup_db=0.0))
    unmatched = _render(preset, x), apply_analog_preset(x, 48000, preset)
    for actual, reference in zip(matched, unmatched):
        np.testing.assert_allclose(actual, reference * gain, atol=2e-6)


def test_clean_and_pure_stay_bit_identical():
    x = _music("groove", 48000, -12)[:8192]
    for actual in (_render("none", x), apply_analog_preset(x, 48000, "none")):
        np.testing.assert_array_equal(actual, x)
    np.testing.assert_array_equal(_app().process_float(x, None, {"preset": "pure"}), x)


@pytest.mark.parametrize("preset", ANALOG)
def test_zero_mix_is_the_dry_signal_at_the_dry_level(preset):
    x = _music("groove", 48000, -12)[:24000]
    out = _render(preset, x, intensity=0)
    delay = 32 + 192  # oversampler alignment and the 4 ms transport delay
    np.testing.assert_allclose(out[delay:], x[:-delay], atol=1e-6)


@pytest.mark.parametrize("preset", ANALOG)
def test_intermediate_mix_is_a_straight_crossfade(preset):
    # With steady transport, a gain outside the processed branch would bend this.
    x = _music("groove", 48000, -12)[:48000]
    dry, half, wet = (_render(preset, x, intensity=mix, motion=0) for mix in (0, 50, 100))
    np.testing.assert_allclose(half, (dry.astype(float) + wet) / 2, atol=1e-6)


# ---------------------------------------------------------------- noise in silence

def test_only_the_focus_preset_mutes_pauses_and_saved_choice_is_kept(tmp_path):
    assert not Tuning().mute
    assert [key for key in PRESET_CONFIGS if PRESET_CONFIGS[key].quiet_pauses] == ["lofi_focus"]
    assert Tuning.load(Tuning(mute=True).dump()).mute
    path = tmp_path / "settings.json"
    controls = Tuning(mute=False).dump()
    stream_settings.save(path, {"sound_controls": controls,
                                "sound_library": {"Mine": {"preset": "vinyl_warm", "controls": controls}}})
    saved = stream_settings.load(path)
    assert Tuning.load(saved["sound_controls"]).mute is False
    library = load_library(saved["sound_library"], PRESET_CONFIGS)
    assert library["Mine"]["controls"]["mute"] is False


def _tone(seconds, amp, rate=48000):
    t = np.arange(int(seconds * rate)) / rate
    return np.repeat((amp * np.sin(2 * np.pi * 440 * t))[:, None], 2, axis=1).astype(np.float32)


def _zeros(seconds, rate=48000):
    return np.zeros((int(seconds * rate), 2), dtype=np.float32)


@pytest.mark.parametrize("preset", ANALOG)
def test_mute_is_silent_without_input(preset):
    assert not np.any(_render(preset, _zeros(1), mute=True))
    stopped = _render(preset, np.vstack((_tone(0.5, 0.2), _zeros(2))), mute=True)
    assert np.max(np.abs(stopped[-24000:])) < 1e-6
    # The factory sound of real media keeps running, without fading away.
    pause = _render(preset, np.vstack((_tone(0.5, 0.2), _zeros(6))))
    early, late = np.std(pause[2 * 48000:4 * 48000]), np.std(pause[4 * 48000:6 * 48000])
    assert min(early, late) > 1e-4


@pytest.mark.parametrize("block", [256, 1024])
def test_gate_fades_without_clicks_and_reopens_at_once(block):
    # Cassette hiss is added after the music, so (output - no hiss) / hiss is the gate.
    x = np.vstack((_zeros(0.5), _tone(0.5, 0.2), _zeros(1.5), _tone(0.5, 0.2)))
    gated = _render("cassette_walkman", x, block=block, mute=True).astype(float)
    always = _render("cassette_walkman", x, block=block, mute=False).astype(float)
    without = _render("cassette_walkman", x, block=block, mute=False, noise=0).astype(float)
    hiss = always[:, 0] - without[:, 0]
    index = np.flatnonzero(np.abs(hiss) > 3e-4)
    gate = (gated[index, 0] - without[index, 0]) / hiss[index]
    assert gate.min() > -0.01 and gate.max() < 1.01
    assert gate.min() < 0.01 and gate.max() > 0.99
    # No step may be steeper than the 8 ms attack ramp.
    assert np.all(np.abs(np.diff(gate)) <= np.diff(index) / 384 + 0.005)
    onset = 120000  # the music returns at 2.5 s
    reopened = onset + max(block, 384) + block
    np.testing.assert_array_equal(gated[reopened:], always[reopened:])


@pytest.mark.parametrize("preset", ["cassette_walkman", "vinyl_classic"])
def test_noise_bed_holds_through_short_rests_and_quiet_music(preset):
    rests = np.vstack([np.vstack((_tone(0.3, 0.02), _zeros(0.3))) for _ in range(4)])
    for x in (rests, _tone(2, 10 ** (-60 / 20))):
        np.testing.assert_array_equal(_render(preset, x, mute=True)[2048:], _render(preset, x, mute=False)[2048:])


def test_choosing_a_preset_applies_its_own_pause_setting():
    tk = pytest.importorskip("tkinter")
    import studio_ui
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("no display")
    root.withdraw()
    try:
        chosen = []
        choices = [("pure", "Pure"), ("none", "Clean")] + [(k, PRESET_CONFIGS[k].label) for k in ANALOG]
        settings = {"sound_controls": Tuning(mute=True).dump()}
        panel = studio_ui.SoundPanel(root, PRESET_CONFIGS, choices, settings, "pure",
                                     lambda key, tuning, save: chosen.append((key, tuning.mute)), 1.0)
        for key in ("cassette_walkman", "lofi_focus", "vinyl_warm", "reel_to_reel"):
            panel.select(key)
        assert chosen == [("cassette_walkman", False), ("lofi_focus", True),
                          ("vinyl_warm", False), ("reel_to_reel", False)]
        assert panel.flags["mute"].get() is False
    finally:
        root.destroy()
