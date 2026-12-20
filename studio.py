"""Validated, immutable live settings. No Tk or DSP dependencies here."""
from dataclasses import asdict, dataclass, fields
import math


@dataclass(frozen=True)
class Tuning:
    intensity: int = 100
    warmth: int = 0
    saturation: int = 100
    noise: int = 100
    wear: int = 100
    motion: int = 100
    width: int = 100
    trim: int = 0
    match: bool = True
    protect: bool = True
    mute: bool = False

    @classmethod
    def load(cls, data):
        if not isinstance(data, dict):
            return cls()
        values = {}
        for field in fields(cls):
            key = field.name
            v = data.get(key)
            if type(field.default) is bool:
                if type(v) is bool:
                    values[key] = v
            elif type(v) in (int, float) and (type(v) is int or math.isfinite(v)):
                low, high = LIMITS[key]
                values[key] = max(low, min(high, round(v)))
        return cls(**values)

    def dump(self):
        return asdict(self)


LIMITS = {"intensity": (0, 100), "warmth": (-6, 6), "saturation": (0, 150),
          "noise": (0, 150), "wear": (0, 100), "motion": (0, 150),
          "width": (0, 150), "trim": (-12, 3)}
DEFAULT = Tuning()


def valid_name(value):
    return (isinstance(value, str) and 1 <= len(value.strip()) <= 36
            and value.isprintable())


def load_library(raw, presets):
    library = {}
    if isinstance(raw, dict):
        for name, entry in raw.items():
            if not valid_name(name) or not isinstance(entry, dict):
                continue
            preset = entry.get("preset")
            if isinstance(preset, str) and preset in presets and preset != "none":
                library[name.strip()] = {"preset": preset, "controls": Tuning.load(entry.get("controls")).dump()}
    return library
