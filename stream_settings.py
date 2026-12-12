"""Versioned user preferences and per-room latency profiles."""

import json
import math
import os
from pathlib import Path
import tempfile


def load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    for key in ("format", "preset", "source_label", "speaker", "speaker_id"):
        if not isinstance(data.get(key), str):
            data.pop(key, None)
    for key in ("video_on", "auto_resync"):
        if type(data.get(key)) is not bool:
            data.pop(key, None)
    for key in ("profiles", "video_calibrations_ms"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


def save(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and data.get("schema") != 2:
        backup = path.with_suffix(".before-v2.json")
        if not backup.exists():
            backup.write_bytes(path.read_bytes())
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, encoding="utf-8", delete=False) as f:
            temp = Path(f.name)
            json.dump(dict(data, schema=2), f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, path)
        data["schema"] = 2
    finally:
        if temp:
            temp.unlink(missing_ok=True)


def profile(data, uid, fmt):
    room = data.get("profiles", {}).get(uid)
    item = room.get(fmt) if isinstance(room, dict) else None
    if isinstance(item, dict):
        base, offset = item.get("base_ms"), item.get("offset_ms")
        if type(base) is int and type(offset) is int and 0 <= base <= 5000 and 0 <= base + offset <= 5000:
            return dict(item, source=item.get("source", "legacy"))
    seconds = data.get("video_delay_" + fmt, data.get("video_delay", 2))
    if type(seconds) not in (int, float) or not 0 <= seconds <= 5 or not math.isfinite(seconds):
        seconds = 2
    return {"base_ms": round(seconds * 1000), "offset_ms": 0, "source": "default"}


def store(data, uid, fmt, item):
    rooms = data.setdefault("profiles", {})
    if not isinstance(rooms.get(uid), dict):
        rooms[uid] = {}
    rooms[uid][fmt] = item.copy()


def migrate(data, rooms):
    legacy = data.get("video_calibrations_ms", {})
    names = [name for name, _, _ in rooms]
    for name, _, uid in rooms:
        old = legacy.get(name)
        if names.count(name) != 1 or not isinstance(old, dict):
            continue
        for fmt, ms in old.items():
            if fmt in ("wav", "flac", "mp3") and type(ms) is int and 0 <= ms <= 5000:
                if profile(data, uid, fmt)["source"] == "default":
                    store(data, uid, fmt, {"base_ms": ms, "offset_ms": 0, "source": "legacy"})
        legacy.pop(name, None)
