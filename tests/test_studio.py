"""Studio regression checks: audio invariants, meters and speaker reporting."""
from dataclasses import replace
from types import SimpleNamespace
import time

import numpy as np
import pytest

from analog_presets import AnalogPresetStreamProcessor, apply_analog_preset, PRESET_CONFIGS
from level_meter import Meter
from speaker_status import battery, read_status, SpeakerStatus, StatusPoller
from studio import Tuning, load_library, valid_name
import stream_settings


def render(preset, tuning, x, rate=48000):
    proc = AnalogPresetStreamProcessor(rate, preset)
    proc.tuning = tuning
    return np.vstack([proc.process(x[i:i+1024]) for i in range(0, len(x), 1024)])


@pytest.mark.parametrize("rate", [44100, 48000])
@pytest.mark.parametrize("key", [
    "vinyl_audiophile", "vinyl_warm", "vinyl_vintage", "cassette_metal",
    "cassette_studio", "cassette_walkman", "reel_to_reel", "lofi_focus"
])
def test_new_profiles_and_silent_gate(rate, key):
    t = np.arange(6000) / rate
    x = np.column_stack((0.3*np.sin(t*3800), 0.1*np.cos(t*4600))).astype("f")
    for result in (render(key, Tuning(), x, rate), apply_analog_preset(x, rate, key)):
        assert result.shape == x.shape and result.dtype == np.float32
        assert np.isfinite(result).all() and 0.05 < np.std(result) < 0.5
    silence = np.zeros_like(x)
    assert np.any(render(key, Tuning(mute=False), silence, rate))
    assert not np.any(render(key, Tuning(mute=True), silence, rate))
    assert not np.any(render(key, Tuning(noise=0, wear=0), silence, rate))


def test_live_controls_change_audio_without_reloading():
    t = np.arange(1024*12) / 48000
    tone = np.column_stack((0.25*np.sin(t*2*np.pi*90), 0.1*np.sin(t*2*np.pi*200))).astype("f")
    flat = Tuning(noise=0, motion=0, wear=0)
    reference = render("vinyl_warm", flat, tone)
    warm = render("vinyl_warm", replace(flat, warmth=6), tone)
    assert np.std(warm[2048:, 0]) > np.std(reference[2048:, 0]) * 1.65
    quiet = render("vinyl_warm", replace(flat, trim=-6), tone)
    assert np.std(quiet) / np.std(reference) == pytest.approx(0.5012, abs=1e-3)
    p = AnalogPresetStreamProcessor(48000, "vinyl_warm")
    p.tuning = flat
    p.process(tone)
    chain = p._chain
    p.tuning = replace(flat, width=0)
    p.process(tone[:1024])
    mono = p.process(tone[1024:2048])
    assert p._chain is chain
    np.testing.assert_array_equal(mono[:, 0], mono[:, 1])


def test_saturation_motion_and_crackle_are_independent():
    t = np.arange(48000) / 48000
    x = np.repeat((0.8 * np.sin(2*np.pi*230*t))[:, None], 2, axis=1).astype("f")
    ref = Tuning(noise=0, wear=0, motion=0)
    vinyl = render("vinyl_old", ref, x)
    for option in (dict(motion=120), dict(saturation=0), dict(match=False), dict(intensity=0)):
        alt = render("vinyl_old", replace(ref, **option), x)
        assert np.max(abs(vinyl - alt)) > 0.01
    scratch = render("vinyl_old", replace(ref, wear=100, mute=False), x*0)
    assert np.max(abs(scratch)) > 0.001


def test_true_peak_crosses_zero_between_samples_and_is_block_invariant():
    t = np.arange(16000)
    tone = 1.15 * np.sin(np.pi*t/2 + np.pi/4)
    x = np.column_stack((tone, tone/2)).astype("f")
    original = x.copy()
    whole, split = Meter(48000), Meter(48000)
    whole.feed(x)
    for chunk in np.split(x, [1, 2, 10, 300, 2047, 8192]):
        split.feed(chunk)
    np.testing.assert_array_equal(x, original)
    assert max(split.latest.peak) < 0
    assert 0.7 < split.latest.true_peak < 1.7 and not split.latest.overload
    assert split.latest.true_peak == pytest.approx(whole.latest.true_peak, abs=1e-8)
    split.feed(x * 2)
    assert split.latest.overload
    split.feed(x*0)
    assert split.latest.overload
    split.reset.set()
    split.feed(x*0)
    assert split.latest.true_peak < -100 and not split.latest.overload


def test_stereo_meter_reference_level():
    t = np.arange(48000*2)
    l = 0.5*np.sin(t*np.pi/24)
    meter = Meter(48000)
    for chunk in np.array_split(np.column_stack((l, l/4)), 94):
        meter.feed(chunk)
    assert meter.latest.rms == pytest.approx((-9.03, -21.07), abs=0.03)
    assert meter.latest.peak == pytest.approx((-6.02, -18.06), abs=0.01)
    assert abs(meter.latest.true_peak+6.02) < 0.25


def test_custom_snapshots_and_invalid_settings(tmp_path):
    path = tmp_path / "settings.json"
    tuning = Tuning(warmth=2, noise=0, motion=37, protect=False, mute=True)
    sounds = {"Evening": {"preset": "vinyl_warm", "controls": tuning.dump()},
              "Invalid": {"preset": []}, "Bad": {"preset": "pure"},
              "Odd": {"preset": "reel_to_reel", "controls": {"noise": -999, "width": "hi", "match": 2}}}
    stream_settings.save(path, {"sound_library": sounds})
    clean = load_library(stream_settings.load(path)["sound_library"], PRESET_CONFIGS)
    assert set(clean) == {"Evening", "Odd"}
    assert Tuning.load(clean["Evening"]["controls"]) == tuning
    assert Tuning.load(clean["Odd"]["controls"]) == Tuning(noise=0)
    assert not valid_name("  ") and not valid_name("A"*37)


@pytest.mark.parametrize("raw,expected", [
    ({"Level": 0, "PowerSource": "BATTERY"}, (0, "Battery")),
    ({"Level": "64", "PowerSource": "SONOS_CHARGING_RING"}, (64, "Dock")),
    ({"Level": "100%", "PowerSource": "USB_POWER"}, (100, "Full / USB")),
    ({"Level": "72", "Charging": "1"}, (72, "Charging")),
    ({"Level": 150}, (None, "")), ({"Level": "unknown"}, (None, "")),
])
def test_power_status_never_guesses_charging(raw, expected):
    assert battery(raw) == expected


def test_speaker_info_uses_selected_uid_and_status_is_independent():
    device = SimpleNamespace(uid="move", get_speaker_info=lambda **kw: {"model_name": "Sonos Move 2"},
        get_battery_info=lambda **kw: {"Level": 41},
        renderingControl=SimpleNamespace(GetRoomCalibrationStatus=lambda *a, **k:
            {"RoomCalibrationEnabled": "1", "RoomCalibrationAvailable": "0"}))
    assert read_status("test", "move", lambda ip: device) == SpeakerStatus("Sonos Move 2", 41)
    mismatch = read_status("test", "other", lambda ip: device)
    assert mismatch.level is None and mismatch.error
    device.get_battery_info = lambda **kw: (_ for _ in ()).throw(TimeoutError())
    device.renderingControl.GetRoomCalibrationStatus = lambda *a, **k: {
        "RoomCalibrationEnabled": "0", "RoomCalibrationAvailable": "1"}
    result = read_status("test", "move", lambda ip: device)
    assert result.trueplay is False and result.level is None


def test_stale_battery_result_is_never_used_for_new_selection():
    p = StatusPoller()
    p.select("a", "uid-a")
    old = p.ticket
    p.select("b", "uid-b")
    p.select("a", "uid-a")
    p.due = time.monotonic() + 30
    p.responses.put((old, SpeakerStatus(level=80), time.monotonic()))
    assert p.poll() is None
    p.responses.put((p.ticket, SpeakerStatus(level=35), time.monotonic()))
    assert p.poll().level == 35
    p.expires = time.monotonic() - 1
    assert p.poll().level is None


def test_auto_trueplay_is_never_inferred_from_legacy_flags():
    from speaker_status import calibration_label
    for flag in (None, True, False):
        assert calibration_label(SpeakerStatus(model="Sonos Move 2", trueplay=flag)) == "Auto Trueplay  ·  Check Sonos app"
    assert calibration_label(SpeakerStatus(model="Sonos One", trueplay=True)) == "Trueplay  ·  on"
    assert calibration_label(SpeakerStatus(model="Sonos One", trueplay=False)) == "Trueplay  ·  off"
    assert calibration_label(SpeakerStatus()).endswith("status unknown")
    assert calibration_label(None) == "Trueplay  --"
