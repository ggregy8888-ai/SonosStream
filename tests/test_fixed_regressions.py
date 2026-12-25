"""Focused regressions for the Sonos Stream Fixed 1.6.2 copy."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import hashlib
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import warnings

import numpy as np
import pytest

from analog_presets import AnalogPresetStreamProcessor, PRESET_CONFIGS, _PresetChain
import setup_windows
import stream_settings


ROOT = Path(__file__).resolve().parents[1]


def desktop():
    path = ROOT / "sonos_stream.pyw"
    spec = spec_from_loader("desktop_fixed_regressions", SourceFileLoader("desktop_fixed_regressions", str(path)))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fixed_identity_version_and_managed_paths():
    app = desktop()
    manifest = json.loads((ROOT / "chrome-extension/manifest.json").read_text(encoding="utf-8"))
    assert app.APP_NAME == "Sonos Stream Fixed 1.6.2"
    assert app.APP_VERSION == "1.6.2"
    assert Path(app.SETTINGS_DIR).name == "SonosStreamFixed160"
    assert Path(app.LOG_FILE).parent == Path(app.SETTINGS_DIR)
    assert manifest["name"] == "Sonos Stream Fixed 1.6.2 — Video Sync"
    assert manifest["version"] == "1.6.2"
    assert "README-FIXED.md" in setup_windows.FILES
    setup_source = (ROOT / "setup_windows.py").read_text(encoding="utf-8")
    assert '"Programs" / "SonosStreamFixed160"' in setup_source
    assert '"Sonos Stream Fixed 1.6.2.lnk"' in setup_source


def test_source_id_precedes_labels_and_survives_settings_roundtrip(tmp_path):
    app = desktop()
    duplicate = [("id-a", "Input: Same"), ("id-b", "Input: Same")]
    assert app.select_source_index(duplicate, "id-b", "Input: Same") == 1
    assert app.select_source_index([("id-a", "Renamed")], "id-a", "Old label") == 0
    assert app.select_source_index([("id-a", "Current")], "missing", "Current") == 0
    assert app.select_source_index(duplicate, "missing", "Input: Same") == -1

    path = tmp_path / "settings.json"
    stream_settings.save(path, {"source_id": "id-b", "source_label": "Input: Same"})
    loaded = stream_settings.load(path)
    assert loaded["source_id"] == "id-b"
    path.write_text('{"source_id": 42, "source_label": "Input: Same"}', encoding="utf-8")
    assert "source_id" not in stream_settings.load(path)


def test_ambiguous_legacy_marker_survives_offline_restart_and_duplicate_return(tmp_path):
    data = {"video_delay_wav": 2.5, "video_calibrations_ms": {"Room": {"wav": 1240}}}
    both = [("Room", "192.0.2.1", "a"), ("Room", "192.0.2.2", "b")]
    only_b = [("Room", "192.0.2.2", "b")]
    stream_settings.migrate(data, both)
    assert data[stream_settings.AMBIGUOUS_NAMES_KEY] == {"Room": True}
    stream_settings.migrate(data, only_b)
    assert stream_settings.profile(data, "b", "wav")["base_ms"] == 2500
    assert data["video_calibrations_ms"]["Room"]["wav"] == 1240

    path = tmp_path / "settings.json"
    stream_settings.save(path, data)
    loaded = stream_settings.load(path)
    assert loaded[stream_settings.AMBIGUOUS_NAMES_KEY] == {"Room": True}
    stream_settings.migrate(loaded, both)
    assert stream_settings.profile(loaded, "a", "wav")["base_ms"] == 2500
    assert stream_settings.profile(loaded, "b", "wav")["base_ms"] == 2500
    assert loaded["video_calibrations_ms"]["Room"]["wav"] == 1240

    loaded[stream_settings.UID_MAP_KEY] = {"Room": "b"}
    stream_settings.migrate(loaded, both)
    assert stream_settings.profile(loaded, "b", "wav")["base_ms"] == 1240
    assert stream_settings.profile(loaded, "a", "wav")["base_ms"] == 2500
    assert "Room" not in loaded["video_calibrations_ms"]
    assert loaded[stream_settings.AMBIGUOUS_NAMES_KEY] == {"Room": True}


def test_settings_validation_discards_malformed_migration_markers(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({
        "legacy_ambiguous_names": ["Room"],
        "legacy_uid_map": {"Room": 42},
    }), encoding="utf-8")
    loaded = stream_settings.load(path)
    assert loaded[stream_settings.AMBIGUOUS_NAMES_KEY] == {}
    assert loaded[stream_settings.UID_MAP_KEY] == {}


def _tone(blocks, block_size, sample_rate=48000):
    t = np.arange(blocks * block_size, dtype=np.float64) / sample_rate
    mono = 0.25 * np.sin(2 * np.pi * 440 * t)
    return np.column_stack((mono, mono * 0.8)).astype(np.float32)


def test_short_block_second_switch_matches_serialized_reference():
    sample_rate = 48000
    block_size = 100
    block_count = 40
    audio = _tone(block_count, block_size, sample_rate)
    actual = AnalogPresetStreamProcessor(sample_rate, preset="none", seed=42)
    reference = AnalogPresetStreamProcessor(sample_rate, preset="none", seed=42)

    for index in range(block_count):
        block = audio[index * block_size:(index + 1) * block_size]
        # The second request arrives during the first 480-sample fade. The
        # reference delays it until block 5, immediately after that fade ends.
        actual_preset = "cassette_lofi" if index == 0 else "vinyl_old"
        reference_preset = "cassette_lofi" if index == 0 else ("vinyl_old" if index >= 5 else None)
        actual_out = actual.process(block, preset=actual_preset)
        reference_out = reference.process(block, preset=reference_preset)
        np.testing.assert_array_equal(actual_out, reference_out)


def test_normal_1024_sample_single_switch_keeps_original_crossfade_math():
    sample_rate = 48000
    block = _tone(1, 1024, sample_rate)
    processor = AnalogPresetStreamProcessor(sample_rate, preset="none", seed=42)
    old_chain = _PresetChain(sample_rate, PRESET_CONFIGS["none"], 42)
    new_chain = _PresetChain(sample_rate, PRESET_CONFIGS["cassette_lofi"], 42)
    y_new = new_chain.process(block)
    y_old = old_chain.process(block)
    fade_len = round(0.010 * sample_rate)
    weight = (np.arange(fade_len, dtype=np.float32) / float(fade_len))[:, None]
    expected = y_new.copy()
    expected[:fade_len] = (1.0 - weight) * y_old[:fade_len] + weight * y_new[:fade_len]

    actual = processor.process(block, preset="cassette_lofi")
    np.testing.assert_array_equal(actual, expected)
    assert processor._prev_chain is None


def _capture_one_block(source_id, pcm_q, stop):
    pcm_q.put(np.zeros((1024, 2), dtype=np.float32))
    stop.wait()


def _controlled_output(app, monkeypatch, *, block_close=False, block_constructor=False):
    entered = threading.Event()
    release = threading.Event()

    class NullLog:
        def open(self):
            pass

        def write(self, text):
            pass

        def close(self):
            pass

    class ControlledOutput:
        constructions = 0
        closes = 0

        def __init__(self, broadcaster, rate):
            self.b = broadcaster
            broadcaster.set_preamble(b"")
            ControlledOutput.constructions += 1
            if block_constructor and ControlledOutput.constructions == 2:
                entered.set()
                assert release.wait(5.0)

        def write(self, block):
            pass

        def close(self):
            ControlledOutput.closes += 1
            if block_close and ControlledOutput.closes == 1:
                entered.set()
                assert release.wait(5.0)

    monkeypatch.setitem(app.OUTPUTS, "wav", ControlledOutput)
    monkeypatch.setattr(app, "LOG", NullLog())
    monkeypatch.setattr(app, "RESYNC_TIMEOUT_S", 0.1)
    return entered, release


def _start_controlled_stream(app):
    streamer = app.AudioStreamer(capture_fn=_capture_one_block)
    streamer.start("dummy", preset_state={"preset": "none", "seed": 42}, out_fmt="wav", auto_resync=False)
    assert streamer.broadcaster.ready.wait(1.0)
    return streamer


@pytest.mark.parametrize("blocking_point", ["close", "constructor"])
def test_resync_timeout_cannot_commit_after_blocking_close_or_constructor(monkeypatch, blocking_point):
    app = desktop()
    entered, release = _controlled_output(
        app, monkeypatch, block_close=blocking_point == "close", block_constructor=blocking_point == "constructor"
    )
    streamer = _start_controlled_stream(app)
    old_state = (streamer.broadcaster.gen, streamer.broadcaster.fmt, streamer.out_fmt)
    errors = []
    worker = None

    def reset():
        try:
            streamer.resync(reason="blocking-test")
        except Exception as exc:
            errors.append(exc)

    try:
        worker = threading.Thread(target=reset, daemon=True)
        worker.start()
        assert entered.wait(1.0)
        request = streamer._ctrl["reinit_req"]
        worker.join(2.0)
        assert not worker.is_alive()
        assert len(errors) == 1 and "Timed out" in str(errors[0])
        assert (streamer.broadcaster.gen, streamer.broadcaster.fmt, streamer.out_fmt) == old_state

        release.set()
        assert request["ack"].wait(1.0)
        assert not request["committed"]
        assert (streamer.broadcaster.gen, streamer.broadcaster.fmt, streamer.out_fmt) == old_state
    finally:
        release.set()
        if worker is not None:
            worker.join(1.0)
        streamer.stop()


def test_stop_start_does_not_deadlock_and_old_request_cannot_touch_new_session(monkeypatch):
    app = desktop()
    entered, release = _controlled_output(app, monkeypatch, block_constructor=True)
    streamer = _start_controlled_stream(app)
    old_broadcaster = streamer.broadcaster
    old_state = (old_broadcaster.gen, old_broadcaster.fmt, streamer.out_fmt)
    errors = []

    def reset():
        try:
            streamer.resync(reason="stop-start-test")
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(target=reset, daemon=True)
    worker.start()
    try:
        assert entered.wait(1.0)
        old_request = streamer._ctrl["reinit_req"]
        started = time.monotonic()
        streamer.stop()
        assert time.monotonic() - started < 3.0
        worker.join(1.0)
        assert not worker.is_alive() and not errors
        assert (old_broadcaster.gen, old_broadcaster.fmt) == old_state[:2]

        streamer.start("dummy", preset_state={"preset": "none", "seed": 42}, out_fmt="wav", auto_resync=False)
        assert streamer.broadcaster.ready.wait(1.0)
        new_broadcaster = streamer.broadcaster
        new_state = (new_broadcaster.gen, new_broadcaster.fmt, streamer.out_fmt)
        release.set()
        assert old_request["ack"].wait(1.0)
        time.sleep(0.05)
        assert streamer.broadcaster is new_broadcaster
        assert (new_broadcaster.gen, new_broadcaster.fmt, streamer.out_fmt) == new_state
    finally:
        release.set()
        worker.join(1.0)
        streamer.stop()


def _shortcut_pair(tmp_path):
    root = tmp_path
    path = tmp_path / "Sonos Stream Fixed 1.6.2.lnk"
    stamp = tmp_path / "shortcut.sha256"
    path.write_bytes(b"old-link")
    stamp.write_text(hashlib.sha256(b"old-link").hexdigest(), encoding="utf-8")
    return root, path, stamp


@pytest.mark.parametrize("failure", ["stamp-write", "link-replace", "stamp-replace"])
def test_shortcut_stamp_transaction_rolls_back_then_cleanup(tmp_path, monkeypatch, failure):
    root, path, stamp = _shortcut_pair(tmp_path)
    old_stamp = stamp.read_bytes()

    def fake_run(command, folder):
        Path(command[-1]).write_bytes(b"new-link")

    original_write_text = Path.write_text
    original_replace = Path.replace

    def controlled_write_text(self, *args, **kwargs):
        if failure == "stamp-write" and self.name.startswith(stamp.name + ".") and self.suffix == ".tmp":
            raise OSError("injected stamp write failure")
        return original_write_text(self, *args, **kwargs)

    def controlled_replace(self, target):
        if failure == "link-replace" and self.name.startswith("SonosStreamFixed160-") and Path(target) == path:
            raise OSError("injected link replace failure")
        if failure == "stamp-replace" and self.name.startswith(stamp.name + ".") and Path(target) == stamp:
            raise OSError("injected stamp replace failure")
        return original_replace(self, target)

    monkeypatch.setattr(setup_windows, "run_checked", fake_run)
    monkeypatch.setattr(Path, "write_text", controlled_write_text)
    monkeypatch.setattr(Path, "replace", controlled_replace)
    with pytest.raises(OSError, match="injected"):
        setup_windows.update_link(root, "release", path, stamp)
    assert path.read_bytes() == b"old-link"
    assert stamp.read_bytes() == old_stamp

    setup_windows.update_link(root, "", path, stamp)
    assert not path.exists() and not stamp.exists()
    assert not list(tmp_path.glob("*.bak"))
    assert not list(tmp_path.glob("*.tmp"))


def test_shortcut_cleanup_mismatch_preserves_link_and_stamp(tmp_path):
    root, path, stamp = _shortcut_pair(tmp_path)
    stamp.write_text("0" * 64, encoding="utf-8")
    with pytest.raises(RuntimeError, match="mismatch"):
        setup_windows.update_link(root, "", path, stamp)
    assert path.read_bytes() == b"old-link"
    assert stamp.read_text(encoding="utf-8") == "0" * 64


def test_stream_log_rotates_once_per_open_with_one_backup(tmp_path, monkeypatch):
    app = desktop()
    monkeypatch.setattr(app, "SETTINGS_DIR", str(tmp_path))
    monkeypatch.setattr(app, "LOG_FILE", str(tmp_path / "stream_log.txt"))
    log = app.StreamLog()
    log.open()
    log.write("first")
    log.close()
    log.open()
    log.write("second")
    log.close()
    assert "first" in (tmp_path / "stream_log.txt.prev").read_text(encoding="utf-8")
    assert "second" in (tmp_path / "stream_log.txt").read_text(encoding="utf-8")

    log.open()
    log.write("third")
    log.close()
    backup = (tmp_path / "stream_log.txt.prev").read_text(encoding="utf-8")
    current = (tmp_path / "stream_log.txt").read_text(encoding="utf-8")
    assert "second" in backup and "first" not in backup
    assert "third" in current and "second" not in current
    assert sorted(path.name for path in tmp_path.iterdir()) == ["stream_log.txt", "stream_log.txt.prev"]


def test_stream_log_also_rotates_at_line_limit(tmp_path, monkeypatch):
    app = desktop()
    monkeypatch.setattr(app, "SETTINGS_DIR", str(tmp_path))
    monkeypatch.setattr(app, "LOG_FILE", str(tmp_path / "stream_log.txt"))
    monkeypatch.setattr(app, "LOG_MAX_LINES", 2)
    log = app.StreamLog()
    log.open()
    log.write("one")
    log.write("two")
    log.write("three")
    log.write("four")
    log.close()
    backup = (tmp_path / "stream_log.txt.prev").read_text(encoding="utf-8")
    current = (tmp_path / "stream_log.txt").read_text(encoding="utf-8")
    assert all(text in backup for text in ("one", "two", "three"))
    assert "four" in current and "three" not in current


def test_dsp_exception_logs_with_rate_limit_and_uses_clean_fallback(monkeypatch):
    app = desktop()

    class FaultyProcessor:
        def process(self, block, preset=None):
            block[:] = 0.99
            raise ValueError("boom")

    class Log:
        def __init__(self):
            self.lines = []

        def write(self, text):
            self.lines.append(text)

    log = Log()
    now = [100.0]
    app._DSP_LAST_LOG.clear()
    monkeypatch.setattr(app, "LOG", log)
    monkeypatch.setattr(app, "time", SimpleNamespace(monotonic=lambda: now[0]))
    block = np.full((8, 2), 0.25, dtype=np.float32)
    expected = app.soft_clip(block.copy())
    first = app.process_float(block, FaultyProcessor(), {"preset": "vinyl_old"})
    second = app.process_float(block, FaultyProcessor(), {"preset": "vinyl_old"})
    np.testing.assert_array_equal(first, expected)
    np.testing.assert_array_equal(second, expected)
    np.testing.assert_array_equal(block, np.full((8, 2), 0.25, dtype=np.float32))
    assert len(log.lines) == 1
    assert "preset=vinyl_old" in log.lines[0]
    assert "ValueError" in log.lines[0] and "boom" in log.lines[0]
    assert "clean audio" in log.lines[0]

    now[0] = 106.0
    app.process_float(block, FaultyProcessor(), {"preset": "vinyl_old"})
    assert len(log.lines) == 2


def test_application_import_does_not_ignore_warnings_globally():
    desktop()
    with warnings.catch_warnings(record=True) as caught:
        warnings.warn("fixed-visible-warning", UserWarning)
    assert any("fixed-visible-warning" in str(item.message) for item in caught)
    for filename in ("sonos_stream.pyw", "check_rates.py"):
        assert 'warnings.filterwarnings("ignore")' not in (ROOT / filename).read_text(encoding="utf-8")
