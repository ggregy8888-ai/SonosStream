"""Release, settings and playback lifecycle regressions."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
from pathlib import Path
import threading
import time
import urllib.request

import pytest

import setup_windows
import stream_settings
from latency_calibration import LatencyCalibration


def desktop():
    path = Path(__file__).resolve().parents[1] / "sonos_stream.pyw"
    spec = spec_from_loader("desktop", SourceFileLoader("desktop", str(path)))
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_delivery_expires_and_cannot_cross_generations():
    bus = desktop().Broadcaster()
    client, _ = bus.add()
    assert not bus.receiving()
    bus.last_delivery = (bus.gen, time.monotonic())
    assert bus.receiving()
    bus.source_changed = True
    assert not bus.receiving()
    bus.source_changed = False
    bus.last_delivery = (bus.gen, time.monotonic() - 3.1)
    assert not bus.receiving()
    bus.last_delivery = (bus.gen, time.monotonic())
    bus.flush_and_bump_gen()
    assert not bus.receiving()
    bus.last_delivery = (bus.gen, time.monotonic())
    bus.remove(client)
    assert not bus.receiving()


def test_room_migration_preserves_ambiguous_names_and_separates_formats():
    data = {"video_delay_wav": 2.5, "video_calibrations_ms": {"Room": {"wav": 1240}}}
    rooms = [("Room", "192.0.2.1", "a"), ("Room", "192.0.2.2", "b")]
    stream_settings.migrate(data, rooms)
    assert stream_settings.profile(data, "b", "wav")["base_ms"] == 2500
    assert "Room" in data["video_calibrations_ms"]
    stream_settings.migrate(data, rooms[:1])
    assert stream_settings.profile(data, "a", "wav")["base_ms"] == 2500
    assert "Room" in data["video_calibrations_ms"]
    data[stream_settings.UID_MAP_KEY] = {"Room": "a"}
    stream_settings.migrate(data, rooms[:1])
    item = stream_settings.profile(data, "a", "wav")
    assert item["base_ms"] == 1240
    item["offset_ms"] += 50
    stream_settings.store(data, "a", "wav", item)
    assert stream_settings.profile(data, "a", "wav")["offset_ms"] == 50
    assert stream_settings.profile(data, "b", "wav")["offset_ms"] == 0
    assert stream_settings.profile(data, "a", "flac")["base_ms"] == 2000


def test_atomic_write_and_malformed_settings(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    path.write_text("invalid")
    assert stream_settings.load(path) == {}
    path.write_text('{"preset": [], "video_delay": "bad", "profiles": 1}')
    settings = stream_settings.load(path)
    assert "preset" not in settings
    assert stream_settings.profile(settings, "uid", "wav")["base_ms"] == 2000
    original = path.read_bytes()
    stream_settings.save(path, settings)
    assert path.with_suffix(".before-v2.json").read_bytes() == original
    good = path.read_bytes()
    def fail(*args):
        raise PermissionError
    monkeypatch.setattr(stream_settings.os, "replace", fail)
    with pytest.raises(PermissionError):
        stream_settings.save(path, {"schema": 2, "format": "flac"})
    assert path.read_bytes() == good


def test_calibration_job_claim_and_cancel():
    job = LatencyCalibration(48000, threading.Event(), 5)
    job._status = {"status": "measured", "delay_ms": 1240}
    job.cancel("Cancelled")
    assert job.claim() is None
    other = LatencyCalibration(48000, threading.Event(), 5)
    assert other.job_id != job.job_id
    other._status = {"status": "measured", "delay_ms": 1240}
    assert other.claim() == 1240
    assert other.claim() is None
    other.mark_applied()
    assert other.snapshot()["status"] == "done"


def test_api_distinguishes_extension_from_diagnostics(monkeypatch):
    app = desktop()
    monkeypatch.setattr(app, "VIDEO_API_PORTS", (0,))
    server = app.start_video_api(lambda: {"app": "SonosStreamFixed160"})
    try:
        url = f"http://127.0.0.1:{server.server_port}/api/state"
        with urllib.request.urlopen(url, timeout=2) as reply:
            assert json.load(reply)["app"] == "SonosStreamFixed160"
        assert server.last_api_hit == 0
        request = urllib.request.Request(url, headers={"X-Sonos-Video": "rendering", "X-Sonos-Size": "640x360"})
        with urllib.request.urlopen(request, timeout=2) as reply:
            assert reply.status == 200
        assert server.last_api_hit > 0 and server.buffer_size == "640x360"
    finally:
        server.shutdown()
        server.server_close()


def test_setup_rollback_after_shortcut_error(tmp_path, monkeypatch):
    old, new = "release-" + "a" * 32, "release-" + "b" * 32
    for name in (old, new):
        folder = tmp_path / name / "chrome-extension"
        folder.mkdir(parents=True)
        (folder / "version").write_text(name)
    calls = []
    def shortcut(root, name):
        calls.append(name)
        if name == new:
            raise OSError("shortcut unavailable")
    monkeypatch.setattr(setup_windows, "shortcut", shortcut)
    setup_windows.activate(tmp_path, old, None)
    with pytest.raises(OSError):
        setup_windows.activate(tmp_path, new, old)
    assert calls == [old, new, old]
    assert (tmp_path / "chrome-extension/version").read_text() == old
    assert json.loads((tmp_path / "versions.json").read_text())["current"] == old

def test_repeat_setup_preserves_rollback(tmp_path, monkeypatch):
    import shutil
    current, previous = "release-" + "c" * 32, "release-" + "b" * 32
    folder = tmp_path / current
    (folder / "env/Scripts").mkdir(parents=True)
    (folder / "env/Scripts/pythonw.exe").touch()
    for filename in setup_windows.FILES:
        shutil.copy2(setup_windows.SOURCE / filename, folder / filename)
    for base in (folder, tmp_path):
        shutil.copytree(setup_windows.SOURCE / "chrome-extension", base / "chrome-extension")
    manifest = tmp_path / "versions.json"
    original = json.dumps(dict(current=current, previous=previous))
    manifest.write_text(original)
    calls = []
    monkeypatch.setattr(setup_windows, "verify", lambda path: calls.append(path))
    monkeypatch.setattr(setup_windows, "shortcut", lambda root, name: calls.append(name))
    monkeypatch.setattr(setup_windows, "shell_folder", lambda code: tmp_path)
    monkeypatch.setattr(setup_windows, "prepare", lambda path: pytest.fail("unexpected rebuild"))
    setup_windows.install(tmp_path, "install")
    assert calls == [folder, current]
    assert manifest.read_text() == original
    (tmp_path / "chrome-extension/manifest.json").unlink()
    assert not setup_windows.matches_download(tmp_path, folder)


def test_shortcuts_and_launch(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(setup_windows, "shell_folder", lambda code: tmp_path / str(code))
    monkeypatch.setattr(setup_windows, "update_link", lambda root, name, path, stamp: calls.append(path))
    setup_windows.shortcut(tmp_path, "release")
    assert calls == [tmp_path / str(code) / "Sonos Stream Fixed 1.6.2.lnk" for code in (16, 2)]
    answers = iter(["2", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(setup_windows.subprocess, "Popen", lambda cmd, **kwargs: calls.append(cmd))
    setup_windows.finish(tmp_path, "release", True)
    assert calls[2] == ["explorer.exe", "/select," + str(calls[0])]
    assert calls[3] == [tmp_path / "release/env/Scripts/pythonw.exe", tmp_path / "release/sonos_stream.pyw"]


@pytest.mark.parametrize("fmt", ["wav", "flac", "mp3"])
@pytest.mark.parametrize("age", [0.35, 0.75, 1.5])
def test_http_backlog_preserves_short_stalls_and_limits_stale_audio(fmt, age):
    app = desktop()
    broadcaster = app.Broadcaster()
    broadcaster.reset(fmt=fmt)
    stopping = threading.Event()
    add_client = broadcaster.add

    def add_with_backlog():
        chunks, generation = add_client()
        now = time.monotonic()
        chunks.put((now - age, b"first"))
        chunks.put((now, b"second"))
        return chunks, generation

    broadcaster.add = add_with_backlog
    server = app.start_http_server(broadcaster, stopping)
    try:
        url = f"http://127.0.0.1:{server.server_port}" + app.FORMATS[fmt]["path"]
        with urllib.request.urlopen(url, timeout=2) as reply:
            expected = b"firstsecond" if age < 1 else b"second"
            assert reply.read(len(expected)) == expected
            assert broadcaster.stats["dropped_items"] == int(age > 1)
    finally:
        stopping.set()
        server.shutdown()
        server.server_close()


def test_update_renames_only_its_own_160_shortcut(tmp_path):
    old, new, stamp = tmp_path / "old.lnk", tmp_path / "new.lnk", tmp_path / "link.sha256"
    old.write_bytes(b"made by 1.6.0")
    stamp.write_text(setup_windows.hashlib.sha256(b"made by 1.6.0").hexdigest(), encoding="utf-8")
    setup_windows.adopt_old_link(old, new, stamp)
    assert not old.exists() and new.read_bytes() == b"made by 1.6.0"
    setup_windows.verify_link_owner(new, stamp)
    new.unlink()
    old.write_bytes(b"changed by the user")
    with pytest.raises(RuntimeError, match="mismatch"):
        setup_windows.adopt_old_link(old, new, stamp)
    assert old.read_bytes() == b"changed by the user" and not new.exists()


@pytest.mark.parametrize("version", ["1.6.0", "1.6.1"])
def test_setup_adopts_shortcuts_from_older_16x(tmp_path, monkeypatch, version):
    monkeypatch.setattr(setup_windows, "shell_folder", lambda code: tmp_path / str(code))
    monkeypatch.setattr(setup_windows, "update_link", lambda *args: None)
    for code, stamp in ((16, "shortcut.sha256"), (2, "start-menu.sha256")):
        (tmp_path / str(code)).mkdir()
        (tmp_path / str(code) / f"Sonos Stream Fixed {version}.lnk").write_bytes(b"ours")
        (tmp_path / stamp).write_text(setup_windows.hashlib.sha256(b"ours").hexdigest(), encoding="utf-8")
    setup_windows.shortcut(tmp_path, "release")
    for code in (16, 2):
        assert [p.name for p in (tmp_path / str(code)).iterdir()] == ["Sonos Stream Fixed 1.6.2.lnk"]
