"""Versioned user preferences and per-room latency profiles."""

import json
import math
import os
from pathlib import Path
import tempfile


AMBIGUOUS_NAMES_KEY = "legacy_ambiguous_names"
UID_MAP_KEY = "legacy_uid_map"


def load(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    for key in ("format", "preset", "source_id", "source_label", "speaker", "speaker_id"):
        if not isinstance(data.get(key), str):
            data.pop(key, None)
    for key in ("video_on", "auto_resync", "flac_dither"):
        if type(data.get(key)) is not bool:
            data.pop(key, None)
    for key in ("profiles", "video_calibrations_ms"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    ambiguous = data.get(AMBIGUOUS_NAMES_KEY)
    if not isinstance(ambiguous, dict):
        data[AMBIGUOUS_NAMES_KEY] = {}
    else:
        data[AMBIGUOUS_NAMES_KEY] = {
            name: True for name, marked in ambiguous.items()
            if isinstance(name, str) and marked is True
        }
    uid_map = data.get(UID_MAP_KEY)
    if not isinstance(uid_map, dict):
        data[UID_MAP_KEY] = {}
    else:
        data[UID_MAP_KEY] = {
            name: uid for name, uid in uid_map.items()
            if isinstance(name, str) and isinstance(uid, str) and name and uid
        }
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
    """Migrate only unambiguous legacy names or an explicit persistent UID mapping.

    Once duplicate names are observed, their marker survives offline rooms, restarts,
    and later discovery results. Legacy values are removed only after actually being
    copied to a profile, never merely because the other duplicate is offline.
    """
    legacy = data.get("video_calibrations_ms", {})
    if not isinstance(legacy, dict):
        return
    ambiguous = data.get(AMBIGUOUS_NAMES_KEY)
    if not isinstance(ambiguous, dict):
        ambiguous = data[AMBIGUOUS_NAMES_KEY] = {}
    uid_map = data.get(UID_MAP_KEY)
    if not isinstance(uid_map, dict):
        uid_map = data[UID_MAP_KEY] = {}

    names = [name for name, _, _ in rooms]
    for name in set(names):
        if names.count(name) > 1:
            ambiguous[name] = True

    for name, old in list(legacy.items()):
        if not isinstance(old, dict):
            continue
        matches = [uid for room_name, _, uid in rooms if room_name == name]
        mapped = uid_map.get(name)
        if len(matches) > 1:
            ambiguous[name] = True
            if mapped not in matches:
                continue
            uid = mapped
        elif len(matches) == 1:
            uid = matches[0]
            if mapped is not None and mapped != uid:
                continue
            if ambiguous.get(name) is True and mapped != uid:
                continue
        else:
            continue

        for fmt in list(old):
            ms = old[fmt]
            if fmt in ("wav", "flac", "mp3") and type(ms) is int and 0 <= ms <= 5000:
                if profile(data, uid, fmt)["source"] == "default":
                    store(data, uid, fmt, {"base_ms": ms, "offset_ms": 0, "source": "legacy"})
                    old.pop(fmt, None)
        if not old:
            legacy.pop(name, None)
