"""Analog media emulation presets (Vinyl & Cassette) in pure numpy/scipy.

All internal DSP (Butterworth/biquad SOS filters, 4x oversampled saturation,
Catmull-Rom fractional delay wow/flutter, RMS matching) executes in ``float64``
and returns ``float32``.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
import math
from typing import Literal

import numpy as np
from scipy import signal
from studio import DEFAULT, Tuning

from analog_artifacts import (
    StreamingCassetteDropouts,
    StreamingPinkNoise,
    StreamingTapeHiss,
    StreamingVinylCrackle,
    apply_cassette_dropouts,
    generate_pink_noise,
    generate_tape_hiss,
    generate_vinyl_crackle,
)


@dataclass(frozen=True)
class AnalogPresetConfig:
    name: str
    label: str
    description: str
    media_type: Literal["none", "vinyl", "cassette", "reel"]
    # Input HPF
    hpf_hz: float = 20.0
    hpf_order: int = 4
    # Vinyl elliptical EQ (HPF on Side channel)
    elliptical_hz: float = 0.0
    # Cassette head bump peaking EQ
    head_bump_hz: float = 0.0
    head_bump_db: float = 0.0
    head_bump_q: float = 1.4
    # Output LPF + optional high-shelf rolloff
    lpf_hz: float = 20000.0
    lpf_order: int = 2
    high_shelf_hz: float = 0.0
    high_shelf_db: float = 0.0
    # Saturation
    sat_drive: float = 1.0
    sat_bias: float = 0.0
    inner_groove: bool = False
    pre_emph_hz: float = 4000.0
    pre_emph_db: float = 0.0
    # Wow / Flutter / Azimuth
    wow_pct: float = 0.0
    flutter_pct: float = 0.0
    azimuth_ms: float = 0.0
    # Noise & artifacts
    noise_dbfs: float = -120.0
    dust_per_sec: float = 0.0
    pops_per_sec: float = 0.0
    crackle_dbfs: float = -120.0
    scratch: bool = False
    dropout_wear: float = 0.0
    # Softening of hits above the music's own average level: 0 off, 1 flat
    soften: float = 0.0
    # Factory setting of "Mute noise and crackle in silence". Real media keep
    # hissing between songs, so only non-emulation presets turn it on.
    quiet_pauses: bool = False
    # Constant level match against clean sound, applied to the processed branch
    makeup_db: float = 0.0


PRESET_CONFIGS: dict[str, AnalogPresetConfig] = {
    "none": AnalogPresetConfig(
        name="none",
        label="Off (No analog emulation)",
        description="No vinyl or tape effects. Live streaming still limits loud peaks.",
        media_type="none",
    ),
    "vinyl_new": AnalogPresetConfig(
        name="vinyl_new",
        label="Vinyl: Mint LP",
        description="Clean new record: open highs, quiet surface noise and rare clicks.",
        media_type="vinyl",
        hpf_hz=22.0,
        hpf_order=4,
        elliptical_hz=120.0,
        lpf_hz=17500.0,
        lpf_order=2,
        sat_drive=1.25,
        sat_bias=0.03,
        inner_groove=False,
        wow_pct=0.08,
        noise_dbfs=-68.0,
        dust_per_sec=0.65,
        pops_per_sec=0.12,
        crackle_dbfs=-59.0,
        scratch=False,
    ),
    "vinyl_classic": AnalogPresetConfig(
        name="vinyl_classic",
        label="Vinyl: Classic (Lightly Used LP)",
        description="Well-kept older record: softer highs, light crackle and gentle pitch drift.",
        media_type="vinyl",
        hpf_hz=28.0,
        hpf_order=4,
        elliptical_hz=140.0,
        lpf_hz=14500.0,
        lpf_order=2,
        high_shelf_hz=9000.0,
        high_shelf_db=-1.5,
        sat_drive=1.75,
        sat_bias=0.06,
        inner_groove=False,
        wow_pct=0.18,
        noise_dbfs=-60.0,
        dust_per_sec=1.90,
        pops_per_sec=0.45,
        crackle_dbfs=-50.5,
        scratch=False,
    ),
    "vinyl_old": AnalogPresetConfig(
        name="vinyl_old",
        label="Vinyl: Worn & Warped LP",
        description="Heavily played record: dark highs, stronger pitch wobble and a scratch every 1.8 s.",
        media_type="vinyl",
        hpf_hz=45.0,
        hpf_order=4,
        elliptical_hz=180.0,
        lpf_hz=11000.0,
        lpf_order=3,
        high_shelf_hz=6000.0,
        high_shelf_db=-2.5,
        sat_drive=2.30,
        sat_bias=0.10,
        inner_groove=True,
        wow_pct=0.38,
        noise_dbfs=-52.0,
        dust_per_sec=4.20,
        pops_per_sec=1.10,
        crackle_dbfs=-43.5,
        scratch=True,
    ),
    "cassette_type2": AnalogPresetConfig(
        name="cassette_type2",
        label="Cassette: Fresh Type II",
        description="Good-condition Type II tape: low hiss, light pitch drift and no dropouts.",
        media_type="cassette",
        hpf_hz=30.0,
        hpf_order=3,
        head_bump_hz=55.0,
        head_bump_db=2.0,
        head_bump_q=1.5,
        lpf_hz=15500.0,
        lpf_order=2,
        sat_drive=1.45,
        pre_emph_hz=4500.0,
        pre_emph_db=2.0,
        wow_pct=0.10,
        flutter_pct=0.03,
        azimuth_ms=0.05,
        noise_dbfs=-62.0,
        dropout_wear=0.0,
    ),
    "cassette_type1": AnalogPresetConfig(
        name="cassette_type1",
        label="Cassette: Lightly Worn Type I",
        description="Lightly worn ferric tape: fuller lows near 65 Hz, more hiss and occasional dropouts.",
        media_type="cassette",
        hpf_hz=40.0,
        hpf_order=3,
        head_bump_hz=65.0,
        head_bump_db=3.5,
        head_bump_q=1.4,
        lpf_hz=13000.0,
        lpf_order=3,
        sat_drive=2.0,
        pre_emph_hz=4000.0,
        pre_emph_db=3.0,
        wow_pct=0.24,
        flutter_pct=0.08,
        azimuth_ms=0.12,
        noise_dbfs=-54.0,
        dropout_wear=0.15,
    ),
    "cassette_lofi": AnalogPresetConfig(
        name="cassette_lofi",
        label="Cassette: Worn Lo-Fi Tape",
        description="Heavily worn tape: dark highs, strong pitch wobble and frequent dropouts.",
        media_type="cassette",
        hpf_hz=75.0,
        hpf_order=3,
        head_bump_hz=95.0,
        head_bump_db=3.0,
        head_bump_q=2.2,
        lpf_hz=8500.0,
        lpf_order=4,
        sat_drive=2.7,
        pre_emph_hz=3200.0,
        pre_emph_db=4.0,
        wow_pct=0.45,
        flutter_pct=0.16,
        azimuth_ms=0.22,
        noise_dbfs=-46.0,
        dropout_wear=0.65,
    ),
}

def _profile(base, key, label, description, **updates):
    PRESET_CONFIGS[key] = replace(PRESET_CONFIGS[base], name=key, label=label,
                                  description=description, **updates)


_profile("vinyl_new", "vinyl_audiophile", "Vinyl: Audiophile",
         "Open top end, low surface noise and barely audible drift.",
         hpf_hz=18, elliptical_hz=85, lpf_hz=19300, sat_drive=1.08, sat_bias=0.01,
         wow_pct=0.035, noise_dbfs=-77, crackle_dbfs=-71, dust_per_sec=0.25, pops_per_sec=0.04)
_profile("vinyl_classic", "vinyl_warm", "Vinyl: Warm",
         "Rounded treble and soft saturation, with a quiet groove.",
         hpf_hz=21, elliptical_hz=110, lpf_hz=16000, high_shelf_hz=5400, high_shelf_db=-2.3,
         sat_drive=1.9, wow_pct=0.11, noise_dbfs=-66, crackle_dbfs=-59)
_profile("vinyl_classic", "vinyl_vintage", "Vinyl: Vintage",
         "Darker groove, audible dust and wandering pitch without a repeating scratch.",
         hpf_hz=35, elliptical_hz=155, lpf_hz=12500, high_shelf_hz=6800, high_shelf_db=-2.1,
         sat_bias=0.09, sat_drive=2.1, wow_pct=0.30, dust_per_sec=3.0, pops_per_sec=0.9,
         noise_dbfs=-55, crackle_dbfs=-46)
_profile("cassette_type2", "cassette_metal", "Cassette: Metal Type IV",
         "Extended highs, tight bass and a very light hiss.",
         hpf_hz=23, lpf_hz=18400, head_bump_db=0.9, sat_drive=1.17, pre_emph_db=1.1,
         wow_pct=0.065, flutter_pct=0.02, azimuth_ms=0.025, noise_dbfs=-69)
_profile("cassette_type2", "cassette_studio", "Cassette: Studio",
         "Gentle compression and a steady transport with no dropouts.",
         hpf_hz=24, head_bump_hz=60, head_bump_db=1.35, lpf_hz=16800, sat_drive=1.65,
         wow_pct=0.045, flutter_pct=0.015, azimuth_ms=0.018, noise_dbfs=-66)
_profile("cassette_type1", "cassette_walkman", "Cassette: Walkman",
         "Portable tape sound with softer highs and uneven motion.",
         hpf_hz=55, head_bump_hz=82, lpf_hz=11500, sat_drive=2.1, wow_pct=0.33,
         flutter_pct=0.125, azimuth_ms=0.17, noise_dbfs=-51, dropout_wear=0.30)
_profile("cassette_studio", "reel_to_reel", "Reel-to-Reel",
         "Open reel transport, broad bass lift and smooth tape compression.",
         media_type="reel", hpf_hz=19, hpf_order=2, head_bump_hz=48, head_bump_db=1.6,
         head_bump_q=0.8, lpf_hz=19500, pre_emph_db=0, sat_drive=1.35,
         wow_pct=0.027, flutter_pct=0.012, azimuth_ms=0.009, noise_dbfs=-72)
_profile("vinyl_classic", "lofi_focus", "Lo-Fi: Focus (muffled)",
         "Background sound for work: muffled highs, softened drum hits and a quiet crackle.",
         hpf_hz=60, hpf_order=2, elliptical_hz=150, lpf_hz=2000, lpf_order=3,
         high_shelf_hz=0, high_shelf_db=0, sat_drive=1.6, sat_bias=0.05, wow_pct=0.24,
         dust_per_sec=5, pops_per_sec=0, noise_dbfs=-66, crackle_dbfs=-64, soften=0.85, quiet_pauses=True)

# Fixed gains that bring each preset to the K-weighted (BS.1770) loudness of clean
# sound at default controls, averaged over music-like signals at -23 to -12 LUFS.
# Walkman and Lo-Fi depend most on the material, so they use the middle of two
# independent signal sets.
# Every analog preset needs its own entry: _profile copies the base preset's value.
# Measure again after changing anything that affects a preset's level.
_MAKEUP_DB = {
    "vinyl_new": 0.11, "vinyl_classic": 0.19, "vinyl_old": 0.45,
    "cassette_type2": -0.22, "cassette_type1": -0.42, "cassette_lofi": 0.25,
    "vinyl_audiophile": 0.07, "vinyl_warm": 0.23, "vinyl_vintage": 0.27,
    "cassette_metal": -0.08, "cassette_studio": -0.13, "cassette_walkman": -0.48,
    "reel_to_reel": -0.26, "lofi_focus": 6.9,
}
for _key, _db in _MAKEUP_DB.items():
    PRESET_CONFIGS[_key] = replace(PRESET_CONFIGS[_key], makeup_db=_db)

PRESET_CHOICES: list[tuple[str, str]] = [
    (cfg.name, cfg.label) for cfg in PRESET_CONFIGS.values()
]

_MAX_COMPENSATION_GAIN = 10.0 ** (6.0 / 20.0)  # +6.0 dB limit
_OVERSAMPLE_PAD = 64  # exact boundary padding for scipy.signal.resample_poly 4x <-> 1x
_GATE_HOLD_S = 0.5  # "Mute in silence" keeps noise through rests shorter than this


# ---------------------------------------------------------------- SOS filter design helpers

def _clamp_freq(freq_hz: float, sample_rate: int) -> float:
    return float(min(max(freq_hz, 1.0), 0.48 * float(sample_rate)))


def _design_butter_sos(
    order: int,
    freq_hz: float | tuple[float, float],
    btype: Literal["lowpass", "highpass", "bandpass"],
    sample_rate: int,
) -> np.ndarray:
    if isinstance(freq_hz, tuple):
        f_lo = _clamp_freq(freq_hz[0], sample_rate)
        f_hi = max(f_lo + 1.0, _clamp_freq(freq_hz[1], sample_rate))
        wn: float | list[float] = [f_lo, f_hi]
    else:
        wn = _clamp_freq(freq_hz, sample_rate)
    return signal.butter(order, wn, btype=btype, fs=float(sample_rate), output="sos").astype(np.float64)


def design_high_shelf_sos(
    freq_hz: float,
    gain_db: float,
    sample_rate: int,
    q: float = 0.7071067811865476,
) -> np.ndarray:
    """RBJ Audio EQ Cookbook high-shelf biquad in ``float64`` SOS shape ``(1, 6)``."""
    fc = _clamp_freq(freq_hz, sample_rate)
    a_lin = 10.0 ** (float(gain_db) / 40.0)
    w0 = 2.0 * np.pi * fc / float(sample_rate)
    cos_w0 = np.cos(w0)
    sin_w0 = np.sin(w0)
    alpha = sin_w0 / (2.0 * float(q))
    two_sqrt_a_alpha = 2.0 * np.sqrt(a_lin) * alpha

    b0 = a_lin * ((a_lin + 1.0) + (a_lin - 1.0) * cos_w0 + two_sqrt_a_alpha)
    b1 = -2.0 * a_lin * ((a_lin - 1.0) + (a_lin + 1.0) * cos_w0)
    b2 = a_lin * ((a_lin + 1.0) + (a_lin - 1.0) * cos_w0 - two_sqrt_a_alpha)
    a0 = (a_lin + 1.0) - (a_lin - 1.0) * cos_w0 + two_sqrt_a_alpha
    a1 = 2.0 * ((a_lin - 1.0) - (a_lin + 1.0) * cos_w0)
    a2 = (a_lin + 1.0) - (a_lin - 1.0) * cos_w0 - two_sqrt_a_alpha

    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def design_peaking_sos(
    freq_hz: float,
    gain_db: float,
    q: float,
    sample_rate: int,
) -> np.ndarray:
    """RBJ Audio EQ Cookbook peaking EQ biquad in ``float64`` SOS shape ``(1, 6)``."""
    fc = _clamp_freq(freq_hz, sample_rate)
    a_lin = 10.0 ** (float(gain_db) / 40.0)
    w0 = 2.0 * np.pi * fc / float(sample_rate)
    cos_w0 = np.cos(w0)
    sin_w0 = np.sin(w0)
    alpha = sin_w0 / (2.0 * float(q))

    b0 = 1.0 + alpha * a_lin
    b1 = -2.0 * cos_w0
    b2 = 1.0 - alpha * a_lin
    a0 = 1.0 + alpha / a_lin
    a1 = -2.0 * cos_w0
    a2 = 1.0 - alpha / a_lin

    return np.array([[b0 / a0, b1 / a0, b2 / a0, 1.0, a1 / a0, a2 / a0]], dtype=np.float64)


def _ensure_stereo(audio: np.ndarray) -> tuple[np.ndarray, bool]:
    arr = np.asarray(audio, dtype=np.float64)
    if arr.ndim == 1:
        return np.repeat(arr[:, None], 2, axis=1), True
    if arr.ndim == 2:
        if arr.shape[1] == 1:
            return np.repeat(arr, 2, axis=1), False
        if arr.shape[1] == 2:
            return arr.copy(), False
        raise ValueError(f"Analog processing requires mono or stereo audio, got {arr.shape[1]} channels")
    raise ValueError(f"Expected 1D or 2D audio array, got shape {arr.shape}")


# ---------------------------------------------------------------- Block A: Saturation

def _waveshape_vinyl(x_up: np.ndarray, drive: float, bias: float) -> np.ndarray:
    return np.tanh(drive * (x_up + bias)) - np.tanh(drive * bias)


def _waveshape_cassette(x_up: np.ndarray, drive: float) -> np.ndarray:
    denom = float(np.tanh(drive)) if abs(drive) > 1e-6 else 1.0
    xc = np.clip(x_up, -1.0, 1.0)
    return 0.80 * (np.tanh(drive * x_up) / denom) + 0.20 * (xc - 0.15 * (xc ** 3))


def _oversample_4x_waveshape(x: np.ndarray, fn) -> np.ndarray:
    if x.shape[0] == 0:
        return x.copy()
    x_up = signal.resample_poly(x, 4, 1, axis=0)
    y_up = fn(x_up)
    y_dn = signal.resample_poly(y_up, 1, 4, axis=0)
    return y_dn[: x.shape[0]]


def apply_saturation(
    audio: np.ndarray,
    sample_rate: int,
    mode: Literal["vinyl", "cassette"] = "vinyl",
    drive: float = 1.5,
    bias: float = 0.05,
    inner_groove: bool = False,
    pre_emph_hz: float = 4000.0,
    pre_emph_db: float = 3.0,
) -> np.ndarray:
    """4x oversampled analog saturation with 5 Hz DC-blocker and <= +6 dB RMS matching."""
    x = np.asarray(audio, dtype=np.float64)
    was_1d = x.ndim == 1
    if was_1d:
        x = x[:, None]
    if x.shape[0] == 0:
        return x[:, 0].copy() if was_1d else x.copy()

    rms_pre = float(np.sqrt(np.mean(x * x)))

    if mode == "vinyl":
        dc_sos = _design_butter_sos(1, 5.0, "highpass", sample_rate)
        y = _oversample_4x_waveshape(x, lambda u: _waveshape_vinyl(u, drive, bias))
        y = signal.sosfilt(dc_sos, y, axis=0)

        if inner_groove:
            hf_sos = _design_butter_sos(2, 4000.0, "highpass", sample_rate)
            hf = signal.sosfilt(hf_sos, x, axis=0)
            hf_sat = _oversample_4x_waveshape(hf, lambda u: _waveshape_vinyl(u, 1.6, 0.08))
            hf_sat = signal.sosfilt(dc_sos, hf_sat, axis=0)
            y = y + 0.35 * hf_sat
    elif mode == "cassette":
        pre_sos = design_high_shelf_sos(pre_emph_hz, pre_emph_db, sample_rate) if pre_emph_db != 0.0 else None
        de_sos = design_high_shelf_sos(pre_emph_hz, -pre_emph_db, sample_rate) if pre_emph_db != 0.0 else None
        x_in = signal.sosfilt(pre_sos, x, axis=0) if pre_sos is not None else x
        y = _oversample_4x_waveshape(x_in, lambda u: _waveshape_cassette(u, drive))
        if de_sos is not None:
            y = signal.sosfilt(de_sos, y, axis=0)
    else:
        raise ValueError(f"Unknown saturation mode: {mode}")

    rms_post = float(np.sqrt(np.mean(y * y)))
    if rms_pre > 1e-7 and rms_post > 1e-9:
        gain = min(rms_pre / rms_post, _MAX_COMPENSATION_GAIN)
    else:
        gain = 1.0
    out = y * gain
    return out[:, 0] if was_1d else out


class _StreamingOversampler:
    """Block-exact 4x resample_poly waveshaper using a 64-sample overlap history."""

    def __init__(self, channels: int = 2):
        self.pad = _OVERSAMPLE_PAD
        self.half = self.pad // 2
        self.hist = np.zeros((self.pad, channels), dtype=np.float64)

    def process(self, block: np.ndarray, fn) -> np.ndarray:
        n = block.shape[0]
        if n == 0:
            return block.copy()
        seg = np.vstack([self.hist, block])
        up = signal.resample_poly(seg, 4, 1, axis=0)
        sh = fn(up)
        dn = signal.resample_poly(sh, 1, 4, axis=0)
        out = dn[self.half : self.half + n]
        self.hist = seg[n : n + self.pad].copy()
        return out


class StreamingSaturator:
    """Stateful streaming analog saturator matching ``apply_saturation`` behaviour."""

    def __init__(self, sample_rate: int, cfg: AnalogPresetConfig, channels: int = 2):
        self.sample_rate = int(sample_rate)
        self.cfg = cfg
        self.channels = channels
        self.os_main = _StreamingOversampler(channels)
        self.os_hf = _StreamingOversampler(channels) if cfg.inner_groove else None

        self.dc_sos = _design_butter_sos(1, 5.0, "highpass", self.sample_rate)
        self.dc_zi = np.zeros((self.dc_sos.shape[0], 2, channels), dtype=np.float64)

        self.hf_sos = _design_butter_sos(2, 4000.0, "highpass", self.sample_rate) if cfg.inner_groove else None
        self.hf_zi = np.zeros((self.hf_sos.shape[0], 2, channels), dtype=np.float64) if self.hf_sos is not None else None
        self.hf_dc_zi = np.zeros((self.dc_sos.shape[0], 2, channels), dtype=np.float64) if cfg.inner_groove else None

        self.pre_sos = (
            design_high_shelf_sos(cfg.pre_emph_hz, cfg.pre_emph_db, self.sample_rate)
            if (cfg.media_type == "cassette" and cfg.pre_emph_db != 0.0)
            else None
        )
        self.pre_zi = np.zeros((self.pre_sos.shape[0], 2, channels), dtype=np.float64) if self.pre_sos is not None else None
        self.de_sos = (
            design_high_shelf_sos(cfg.pre_emph_hz, -cfg.pre_emph_db, self.sample_rate)
            if (cfg.media_type == "cassette" and cfg.pre_emph_db != 0.0)
            else None
        )
        self.de_zi = np.zeros((self.de_sos.shape[0], 2, channels), dtype=np.float64) if self.de_sos is not None else None

        # Analytical small-signal inverse gain as idle baseline (capped at +6 dB)
        if cfg.media_type == "vinyl":
            sech2 = 1.0 / (np.cosh(cfg.sat_drive * cfg.sat_bias) ** 2)
            small_sig = max(cfg.sat_drive * sech2, 1e-6)
        elif cfg.media_type == "reel":
            small_sig = cfg.sat_drive / np.arctan(cfg.sat_drive)
        else:
            denom = float(np.tanh(cfg.sat_drive)) if abs(cfg.sat_drive) > 1e-6 else 1.0
            small_sig = max(0.80 * (cfg.sat_drive / denom) + 0.20, 1e-6)
        self.nominal_gain = float(min(1.0 / small_sig, _MAX_COMPENSATION_GAIN))
        self.gain = self.nominal_gain

    def process(self, block: np.ndarray, match=1.0) -> np.ndarray:
        n = block.shape[0]
        if n == 0:
            return block.copy()
        rms_pre = float(np.sqrt(np.mean(block * block)))

        if self.cfg.media_type == "vinyl":
            y = self.os_main.process(block, lambda u: _waveshape_vinyl(u, self.cfg.sat_drive, self.cfg.sat_bias))
            y, self.dc_zi = signal.sosfilt(self.dc_sos, y, axis=0, zi=self.dc_zi)
            if self.cfg.inner_groove and self.hf_sos is not None and self.os_hf is not None:
                hf, self.hf_zi = signal.sosfilt(self.hf_sos, block, axis=0, zi=self.hf_zi)
                hf_sat = self.os_hf.process(hf, lambda u: _waveshape_vinyl(u, 1.6, 0.08))
                hf_sat, self.hf_dc_zi = signal.sosfilt(self.dc_sos, hf_sat, axis=0, zi=self.hf_dc_zi)
                y = y + 0.35 * hf_sat
        elif self.cfg.media_type == "reel":
            drive = self.cfg.sat_drive
            y = self.os_main.process(block, lambda u: np.arctan(drive * u) / np.arctan(drive))
        else:
            x_in = block
            if self.pre_sos is not None and self.pre_zi is not None:
                x_in, self.pre_zi = signal.sosfilt(self.pre_sos, x_in, axis=0, zi=self.pre_zi)
            y = self.os_main.process(x_in, lambda u: _waveshape_cassette(u, self.cfg.sat_drive))
            if self.de_sos is not None and self.de_zi is not None:
                y, self.de_zi = signal.sosfilt(self.de_sos, y, axis=0, zi=self.de_zi)

        rms_post = float(np.sqrt(np.mean(y * y)))
        if rms_pre > 3e-3 and rms_post > 1e-9:
            target = min(rms_pre / rms_post, _MAX_COMPENSATION_GAIN)
        else:
            target = self.nominal_gain
        alpha = 1.0 - float(np.exp(-float(n) / (0.050 * float(self.sample_rate))))
        previous = self.gain
        self.gain += alpha * (target - self.gain)
        matched = np.linspace(previous, self.gain, n)[:, None]
        return y * (self.nominal_gain + match * (matched - self.nominal_gain))


# ---------------------------------------------------------------- Block B: Wow / Flutter / Azimuth

def _sos_unit_rms_gain(sos: np.ndarray, num_samples: int = 32768) -> float:
    imp = np.zeros(num_samples, dtype=np.float64)
    imp[0] = 1.0
    h = signal.sosfilt(sos, imp)
    rms = float(np.sqrt(np.sum(h * h)))
    return rms if rms > 1e-12 else 1.0


def _catmull_rom_sample(buf: np.ndarray, read_pos: np.ndarray) -> np.ndarray:
    """Vectorized 4-point Catmull-Rom cubic fractional delay interpolation in ``float64``."""
    max_idx = buf.shape[0] - 3
    pos = np.clip(read_pos, 1.0, float(max_idx))
    idx = np.floor(pos).astype(np.int64)
    mu = pos - idx
    mu2 = mu * mu
    mu3 = mu2 * mu

    c0 = -0.5 * mu + mu2 - 0.5 * mu3
    c1 = 1.0 - 2.5 * mu2 + 1.5 * mu3
    c2 = 0.5 * mu + 2.0 * mu2 - 1.5 * mu3
    c3 = -0.5 * mu2 + 0.5 * mu3

    ch = np.arange(buf.shape[1])[None, :]
    p0 = buf[idx - 1, ch]
    p1 = buf[idx, ch]
    p2 = buf[idx + 1, ch]
    p3 = buf[idx + 2, ch]
    return c0 * p0 + c1 * p1 + c2 * p2 + c3 * p3


class StreamingWowFlutter:
    """Stateful fractional delay line with periodic LFO, random drift, flutter, and azimuth drift."""

    def __init__(
        self,
        sample_rate: int,
        media_type: Literal["vinyl", "cassette", "reel"],
        wow_pct: float,
        flutter_pct: float,
        azimuth_ms: float,
        rng: np.random.Generator,
    ):
        self.sample_rate = int(sample_rate)
        self.media_type = media_type
        self.wow_pct = float(wow_pct)
        self.flutter_pct = float(flutter_pct)
        self.azimuth_ms = float(azimuth_ms)
        self.rng = rng

        self.f_wow = 0.555 if media_type == "vinyl" else 1.25
        self.f_flutter = 7.2
        self.f_azimuth = 0.25
        if media_type == "reel":
            self.f_wow, self.f_flutter, self.f_azimuth = 0.76, 8.2, 0.14

        self.wow_phase = float(self.rng.uniform(0.0, 2.0 * np.pi))
        self.flutter_phase = float(self.rng.uniform(0.0, 2.0 * np.pi))
        self.azimuth_phase = float(self.rng.uniform(0.0, 2.0 * np.pi))
        self.sample_pos = 0

        self.drift_sos = _design_butter_sos(2, 0.5, "lowpass", self.sample_rate)
        self.drift_norm = _sos_unit_rms_gain(self.drift_sos, max(32768, self.sample_rate * 4))
        self.drift_zi = np.zeros((self.drift_sos.shape[0], 2), dtype=np.float64)

        self.fl_sos = _design_butter_sos(2, (6.0, 8.5), "bandpass", self.sample_rate)
        self.fl_norm = _sos_unit_rms_gain(self.fl_sos, max(16384, self.sample_rate * 2))
        self.fl_zi = np.zeros((self.fl_sos.shape[0], 2), dtype=np.float64)

        self.base_delay_samples = 0.004 * float(self.sample_rate)
        self.hist_len = int(np.ceil(0.012 * float(self.sample_rate))) + 4
        self.hist = np.zeros((self.hist_len, 2), dtype=np.float64)

    def _compute_delay_samples(self, n: int) -> np.ndarray:
        t = (self.sample_pos + np.arange(n, dtype=np.float64)) / float(self.sample_rate)
        self.sample_pos += n

        delay_sec = np.full((n, 2), 0.004, dtype=np.float64)

        if self.wow_pct > 0.0:
            amp_wow = (self.wow_pct / 100.0) / (2.0 * np.pi * self.f_wow)
            lfo_wow = np.sin(2.0 * np.pi * self.f_wow * t + self.wow_phase)
            white_d = self.rng.standard_normal(n, dtype=np.float64)
            drift, self.drift_zi = signal.sosfilt(self.drift_sos, white_d, zi=self.drift_zi)
            drift_normed = np.clip(drift / self.drift_norm, -2.5, 2.5)
            wow_mod = amp_wow * (0.70 * lfo_wow + 0.30 * drift_normed)
            delay_sec += wow_mod[:, None]

        if self.media_type in ("cassette", "reel") and self.flutter_pct > 0.0:
            amp_fl = (self.flutter_pct / 100.0) / (2.0 * np.pi * self.f_flutter)
            lfo_fl = np.sin(2.0 * np.pi * self.f_flutter * t + self.flutter_phase)
            white_f = self.rng.standard_normal(n, dtype=np.float64)
            fl_noise, self.fl_zi = signal.sosfilt(self.fl_sos, white_f, zi=self.fl_zi)
            fl_normed = np.clip(fl_noise / self.fl_norm, -2.5, 2.5)
            fl_mod = amp_fl * (0.65 * lfo_fl + 0.35 * fl_normed)
            delay_sec += fl_mod[:, None]

        if self.media_type in ("cassette", "reel") and self.azimuth_ms > 0.0:
            az_half_sec = 0.5 * (self.azimuth_ms * 1e-3) * np.sin(
                2.0 * np.pi * self.f_azimuth * t + self.azimuth_phase
            )
            delay_sec[:, 0] += az_half_sec
            delay_sec[:, 1] -= az_half_sec

        delay_samples = np.clip(delay_sec * float(self.sample_rate), 1.5, float(self.hist_len - 3))
        return delay_samples

    def process(self, block: np.ndarray, motion=1.0) -> np.ndarray:
        n = block.shape[0]
        if n == 0:
            return block.copy()
        buf = np.vstack([self.hist, block])
        delay_samples = self._compute_delay_samples(n)
        delay_samples = self.base_delay_samples + motion * (delay_samples - self.base_delay_samples)
        write_pos = self.hist_len + np.arange(n, dtype=np.float64)[:, None]
        read_pos = write_pos - delay_samples
        out = _catmull_rom_sample(buf, read_pos)
        self.hist = buf[n : n + self.hist_len].copy()
        return out


def apply_wow_flutter(
    audio: np.ndarray,
    sample_rate: int,
    media_type: Literal["vinyl", "cassette"] = "vinyl",
    wow_pct: float = 0.18,
    flutter_pct: float = 0.0,
    azimuth_ms: float = 0.0,
    seed: int | np.random.Generator = 42,
) -> np.ndarray:
    """Apply fractional-delay pitch modulation (wow, random drift, flutter, azimuth drift)."""
    x, was_1d = _ensure_stereo(audio)
    if x.shape[0] == 0:
        return x[:, 0].copy() if was_1d else x.copy()
    gen = seed if isinstance(seed, np.random.Generator) else np.random.default_rng(seed)
    proc = StreamingWowFlutter(sample_rate, media_type, wow_pct, flutter_pct, azimuth_ms, gen)
    out = proc.process(x)
    return out[:, 0] if was_1d else out


# ---------------------------------------------------------------- Stateful Stream Processor

class StreamingHitSoftener:
    """Hold drum hits closer to the music's own recent level.

    The reference is a slow average of the programme, not a fixed threshold, so
    the effect is the same at any source volume. It only ever turns down.
    """

    HOP = 64
    FLOOR_DB = -55.0  # do not learn the reference from noise or silence
    MAX_CUT_DB = 14.0
    RELEASE_S = 0.060
    BELOW_DB = 6.0  # start cutting this far below the reference

    def __init__(self, sample_rate: int, amount: float):
        self.amount = float(amount)
        self.sample_rate = sample_rate
        self.fast = 0.0
        self.reference = 0.0
        self.heard = 0.0  # seconds of audible programme so far
        self.gain_db = 0.0

    def process(self, y: np.ndarray) -> np.ndarray:
        n = len(y)
        edges = np.append(np.arange(0, n, self.HOP), n)
        power = np.add.reduceat(np.mean(y * y, axis=1), edges[:-1]) / np.diff(edges)
        gains = [self.gain_db]
        for level, size in zip(power.tolist(), np.diff(edges).tolist()):
            seconds = size / self.sample_rate
            tau = 0.002 if level > self.fast else self.RELEASE_S
            self.fast += (level - self.fast) * (1 - math.exp(-seconds / tau))
            db = 10 * math.log10(self.fast + 1e-12)
            if db > self.FLOOR_DB:
                # A plain average at first, so the opening bars are not squashed.
                self.heard += seconds
                weight = max(seconds / self.heard, 1 - math.exp(-seconds / 2.5))
                self.reference += (db - self.reference) * weight
                over = max(0.0, db - self.reference + self.BELOW_DB)
                self.gain_db = -min(self.MAX_CUT_DB, self.amount * over)
            else:
                self.gain_db *= math.exp(-seconds / 0.090)
            gains.append(self.gain_db)
        curve = np.interp(np.arange(1, n + 1), edges, gains)
        return y * 10 ** (curve / 20)[:, None]


class _PresetChain:
    """Stateful DSP chain for a single active preset."""

    def __init__(self, sample_rate: int, cfg: AnalogPresetConfig, seed: int):
        self.sample_rate = int(sample_rate)
        self.cfg = cfg
        self.rng = np.random.default_rng(int(seed))
        self.controls = None

        if cfg.media_type == "none":
            return

        self.gate = 0.0
        # Samples since the input was last audible. A new chain counts as idle,
        # so switching presets during silence stays silent.
        self.idle = float("inf")
        self.makeup = 10.0 ** (cfg.makeup_db / 20.0)
        self.warm_state = np.zeros((1, 2))
        self.warm_coeff = np.exp(-2 * np.pi * 250 / self.sample_rate)
        self.input_memory = np.zeros((_OVERSAMPLE_PAD // 2, 2))
        self.sat_memory = self.input_memory.copy()
        self.hpf_sos = _design_butter_sos(cfg.hpf_order, cfg.hpf_hz, "highpass", self.sample_rate)
        self.hpf_zi = np.zeros((self.hpf_sos.shape[0], 2, 2), dtype=np.float64)

        self.lpf_sos = _design_butter_sos(cfg.lpf_order, cfg.lpf_hz, "lowpass", self.sample_rate)
        self.lpf_zi = np.zeros((self.lpf_sos.shape[0], 2, 2), dtype=np.float64)

        self.shelf_sos = (
            design_high_shelf_sos(cfg.high_shelf_hz, cfg.high_shelf_db, self.sample_rate)
            if cfg.high_shelf_hz > 0.0 and cfg.high_shelf_db != 0.0
            else None
        )
        self.shelf_zi = np.zeros((self.shelf_sos.shape[0], 2, 2), dtype=np.float64) if self.shelf_sos is not None else None

        self.saturator = StreamingSaturator(self.sample_rate, cfg, channels=2)
        self.softener = StreamingHitSoftener(self.sample_rate, cfg.soften) if cfg.soften else None
        self.wow_flutter = StreamingWowFlutter(
            self.sample_rate,
            cfg.media_type,
            cfg.wow_pct,
            cfg.flutter_pct,
            cfg.azimuth_ms,
            self.rng,
        )

        if cfg.media_type == "vinyl":
            self.ellip_sos = _design_butter_sos(2, cfg.elliptical_hz, "highpass", self.sample_rate)
            self.ellip_zi = np.zeros((self.ellip_sos.shape[0], 2, 1), dtype=np.float64)
            self.crackle = StreamingVinylCrackle(
                self.sample_rate,
                cfg.dust_per_sec,
                cfg.pops_per_sec,
                cfg.crackle_dbfs,
                cfg.scratch,
                self.rng,
            )
            self.noise_gen = StreamingPinkNoise(self.sample_rate, cfg.noise_dbfs, self.rng, channels=2)
        else:
            self.bump_sos = (
                design_peaking_sos(cfg.head_bump_hz, cfg.head_bump_db, cfg.head_bump_q, self.sample_rate)
                if cfg.head_bump_hz > 0.0 and cfg.head_bump_db != 0.0
                else None
            )
            self.bump_zi = np.zeros((self.bump_sos.shape[0], 2, 2), dtype=np.float64) if self.bump_sos is not None else None
            self.dropouts = StreamingCassetteDropouts(self.sample_rate, cfg.dropout_wear, self.rng, channels=2)
            self.noise_gen = StreamingTapeHiss(self.sample_rate, cfg.noise_dbfs, self.rng, channels=2)

    def _knobs(self, tuning, n):
        # A new chain starts at its saved values. Live changes ramp without
        # rebuilding filters, reseeding noises or resetting tape position.
        old = self.controls or tuning
        self.controls = tuning

        def knob(key, scale=100):
            start, end = getattr(old, key) / scale, getattr(tuning, key) / scale
            if start == end:
                return end
            return np.linspace(start, end, n)[:, None]
        return knob

    def _saturate(self, block, knob):
        history = np.vstack((self.sat_memory, block))
        self.sat_memory = history[len(block):].copy()
        linear = history[:len(block)]
        shaped = self.saturator.process(block, knob("match", 1))
        return linear + knob("saturation") * (shaped - linear)

    def process(self, x: np.ndarray, tuning: Tuning = DEFAULT) -> np.ndarray:
        if self.cfg.media_type == "none":
            return x.astype(np.float32, copy=True)

        y = np.asarray(x, dtype=np.float64)
        n = y.shape[0]
        if n == 0:
            return y.astype(np.float32)

        knob = self._knobs(tuning, n)
        amount = knob("intensity")
        # Align the dry branch with the oversampling filter. Both paths
        # traverse the same transport delay, avoiding a 4 ms comb filter.
        memory = np.vstack((self.input_memory, y))
        self.input_memory = memory[n:].copy()
        dry = memory[:n]
        self.idle = 0 if np.max(np.abs(y)) > 1e-5 else self.idle + n
        # Opening is immediate. The hold stops the noise bed from dropping out
        # and returning between notes.
        goal = 1.0 if not tuning.mute or self.idle <= _GATE_HOLD_S * self.sample_rate else 0.0
        if goal == self.gate:
            gate = goal
        else:
            step = n / (self.sample_rate * (0.008 if goal else 0.060))
            end = self.gate + np.clip(goal - self.gate, -step, step)
            gate = np.linspace(self.gate, end, n)[:, None]
            self.gate = end
        noise = gate * knob("noise")
        y, self.hpf_zi = signal.sosfilt(self.hpf_sos, y, axis=0, zi=self.hpf_zi)

        if self.cfg.media_type == "vinyl":
            mid = 0.5 * (y[:, 0] + y[:, 1])
            side = 0.5 * (y[:, 0] - y[:, 1])[:, None]
            side, self.ellip_zi = signal.sosfilt(self.ellip_sos, side, axis=0, zi=self.ellip_zi)
            s_flat = side[:, 0]
            y = np.column_stack((mid + s_flat, mid - s_flat))
            y = y + gate * knob("wear") * self.crackle.next_block(n)
            y = self._saturate(y, knob)
            y = y + noise * self.noise_gen.next_block(n)
            y, self.lpf_zi = signal.sosfilt(self.lpf_sos, y, axis=0, zi=self.lpf_zi)
            if self.shelf_sos is not None and self.shelf_zi is not None:
                y, self.shelf_zi = signal.sosfilt(self.shelf_sos, y, axis=0, zi=self.shelf_zi)
        else:
            if self.bump_sos is not None and self.bump_zi is not None:
                y, self.bump_zi = signal.sosfilt(self.bump_sos, y, axis=0, zi=self.bump_zi)
            y = self._saturate(y, knob)
            y = y + knob("wear") * (self.dropouts.process(y) - y)
            y, self.lpf_zi = signal.sosfilt(self.lpf_sos, y, axis=0, zi=self.lpf_zi)

        if self.softener is not None:
            y = self.softener.process(y)

        a = self.warm_coeff
        low, self.warm_state = signal.lfilter([1 - a], [1, -a], y, axis=0, zi=self.warm_state)
        y += (10 ** knob("warmth", 20) - 1) * low
        # Level match only the processed branch, so 0% mix stays the dry signal.
        y = dry + amount * (self.makeup * y - dry)
        y = self.wow_flutter.process(y, motion=amount * knob("motion"))
        if self.cfg.media_type != "vinyl":
            y += amount * noise * self.makeup * self.noise_gen.next_block(n)
        mid = np.mean(y, axis=1, keepdims=True)
        y = mid + knob("width") * (y - mid)
        return (y * 10 ** knob("trim", 20)).astype(np.float32)


class AnalogPresetStreamProcessor:
    """Real-time block processor with click-free crossfade on live preset switches."""

    def __init__(self, sample_rate: int, preset: str = "none", seed: int = 42):
        if preset not in PRESET_CONFIGS:
            raise ValueError(f"Unknown preset '{preset}'. Available: {list(PRESET_CONFIGS)}")
        self.sample_rate = int(sample_rate)
        self.seed = int(seed)
        self.preset = preset
        self.tuning = DEFAULT
        self._chain = _PresetChain(self.sample_rate, PRESET_CONFIGS[preset], self.seed)
        self._prev_chain: _PresetChain | None = None
        self._pending_preset: str | None = None
        self._fade_pos = 0
        self._fade_len = max(1, int(round(0.010 * self.sample_rate)))  # 10 ms crossfade

    def _begin_fade(self, preset: str) -> None:
        self._prev_chain = self._chain
        self._chain = _PresetChain(self.sample_rate, PRESET_CONFIGS[preset], self.seed)
        self._fade_pos = 0
        self.preset = preset

    def set_preset(self, preset: str) -> None:
        if preset not in PRESET_CONFIGS:
            raise ValueError(f"Unknown preset '{preset}'. Available: {list(PRESET_CONFIGS)}")
        if self._prev_chain is not None:
            # Keep both chains and their actual mixed output intact. Only the latest
            # request is retained, and its fade starts after the current fade ends.
            self._pending_preset = None if preset == self.preset else preset
            return
        if preset != self.preset:
            self._begin_fade(preset)

    def process(self, audio: np.ndarray, preset: str | None = None) -> np.ndarray:
        if preset is not None:
            self.set_preset(preset)

        x = np.asarray(audio, dtype=np.float32)
        if x.shape[0] == 0:
            return x.copy()

        if self.preset == "none" and self._prev_chain is None:
            return x.copy()

        y_new = self._chain.process(x, self.tuning)
        if self._prev_chain is not None:
            y_old = self._prev_chain.process(x, self._prev_chain.controls or DEFAULT)
            n = x.shape[0]
            rem = self._fade_len - self._fade_pos
            take = min(n, rem)
            t = (self._fade_pos + np.arange(take, dtype=np.float32)) / float(self._fade_len)
            w = t[:, None]
            out = y_new.copy()
            out[:take] = (1.0 - w) * y_old[:take] + w * y_new[:take]
            self._fade_pos += take
            if self._fade_pos >= self._fade_len:
                self._prev_chain = None
                pending = self._pending_preset
                self._pending_preset = None
                if pending is not None and pending != self.preset:
                    self._begin_fade(pending)
            return out
        return y_new


# ---------------------------------------------------------------- Public Batch Entry Point

def apply_analog_preset(
    audio: np.ndarray,
    sample_rate: int,
    preset: str = "none",
    seed: int = 42,
) -> np.ndarray:
    """Apply deterministic procedural vinyl or cassette emulation to ``audio`` and return ``float32``."""
    if preset not in PRESET_CONFIGS:
        raise ValueError(f"Unknown preset '{preset}'. Available: {list(PRESET_CONFIGS)}")

    arr = np.asarray(audio)
    if arr.shape[0] == 0:
        return arr.astype(np.float32, copy=True)

    if preset == "none":
        return arr.astype(np.float32, copy=True)

    x_st, was_1d = _ensure_stereo(arr)
    cfg = PRESET_CONFIGS[preset]
    if cfg.media_type == "reel" or cfg.soften:
        processed = _PresetChain(sample_rate, cfg, seed).process(x_st)
        return processed[:, 0] if was_1d else processed
    rng = np.random.default_rng(int(seed))
    n = x_st.shape[0]

    hpf_sos = _design_butter_sos(cfg.hpf_order, cfg.hpf_hz, "highpass", sample_rate)
    y = signal.sosfilt(hpf_sos, x_st, axis=0)

    if cfg.media_type == "vinyl":
        # Elliptical EQ: mono low end in Side channel (12 dB/oct)
        ellip_sos = _design_butter_sos(2, cfg.elliptical_hz, "highpass", sample_rate)
        mid = 0.5 * (y[:, 0] + y[:, 1])
        side = signal.sosfilt(ellip_sos, 0.5 * (y[:, 0] - y[:, 1]))
        y = np.column_stack((mid + side, mid - side))

        # Mix crackle before saturation & LPF so transients glue naturally into the mix
        crackle = generate_vinyl_crackle(
            n,
            sample_rate,
            dust_per_sec=cfg.dust_per_sec,
            pops_per_sec=cfg.pops_per_sec,
            level_dbfs=cfg.crackle_dbfs,
            scratch=cfg.scratch,
            seed=rng,
        )
        y = y + crackle

        # Asymmetric tube/vinyl saturation (4x oversampled, 5 Hz DC-blocker, RMS matching)
        y = apply_saturation(
            y,
            sample_rate,
            mode="vinyl",
            drive=cfg.sat_drive,
            bias=cfg.sat_bias,
            inner_groove=cfg.inner_groove,
        )

        # Surface pink noise
        y = y + generate_pink_noise(n, sample_rate, cfg.noise_dbfs, rng=rng, channels=2)

        # LPF + optional high-shelf
        lpf_sos = _design_butter_sos(cfg.lpf_order, cfg.lpf_hz, "lowpass", sample_rate)
        y = signal.sosfilt(lpf_sos, y, axis=0)
        if cfg.high_shelf_hz > 0.0 and cfg.high_shelf_db != 0.0:
            shelf_sos = design_high_shelf_sos(cfg.high_shelf_hz, cfg.high_shelf_db, sample_rate)
            y = signal.sosfilt(shelf_sos, y, axis=0)

        # Organic wow + random drift
        y = apply_wow_flutter(
            y,
            sample_rate,
            media_type="vinyl",
            wow_pct=cfg.wow_pct,
            flutter_pct=0.0,
            azimuth_ms=0.0,
            seed=rng,
        )
    elif cfg.media_type == "cassette":
        # Head bump peaking EQ
        if cfg.head_bump_hz > 0.0 and cfg.head_bump_db != 0.0:
            bump_sos = design_peaking_sos(cfg.head_bump_hz, cfg.head_bump_db, cfg.head_bump_q, sample_rate)
            y = signal.sosfilt(bump_sos, y, axis=0)

        # Tape saturation with HF pre-emphasis / de-emphasis and 4x oversampling
        y = apply_saturation(
            y,
            sample_rate,
            mode="cassette",
            drive=cfg.sat_drive,
            pre_emph_hz=cfg.pre_emph_hz,
            pre_emph_db=cfg.pre_emph_db,
        )

        # Tape contact-loss approximation
        y = apply_cassette_dropouts(y, sample_rate, wear=cfg.dropout_wear, seed=rng)

        # High-frequency tape rolloff
        lpf_sos = _design_butter_sos(cfg.lpf_order, cfg.lpf_hz, "lowpass", sample_rate)
        y = signal.sosfilt(lpf_sos, y, axis=0)

        # Wow, flutter, and azimuth L/R drift
        y = apply_wow_flutter(
            y,
            sample_rate,
            media_type="cassette",
            wow_pct=cfg.wow_pct,
            flutter_pct=cfg.flutter_pct,
            azimuth_ms=cfg.azimuth_ms,
            seed=rng,
        )

        # Tape hiss (1-12 kHz bandpassed pink noise)
        y = y + generate_tape_hiss(n, sample_rate, cfg.noise_dbfs, rng=rng, channels=2)

    out = (y * 10.0 ** (cfg.makeup_db / 20.0)).astype(np.float32)
    return out[:, 0] if was_1d else out


# ---------------------------------------------------------------- Standalone WAV CLI

def _wav_to_float32(data: np.ndarray) -> tuple[np.ndarray, np.dtype]:
    orig_dtype = data.dtype
    if orig_dtype == np.uint8:
        return (data.astype(np.float32) - 128.0) / 128.0, orig_dtype
    if np.issubdtype(orig_dtype, np.integer):
        info = np.iinfo(orig_dtype)
        scale = float(max(abs(info.min), info.max))
        return (data.astype(np.float32) / scale), orig_dtype
    return data.astype(np.float32), orig_dtype


def main(argv: list[str] | None = None) -> int:
    from scipy.io import wavfile

    parser = argparse.ArgumentParser(description="Apply procedural Vinyl or Cassette preset to a WAV file.")
    parser.add_argument("input", help="Input WAV file path")
    parser.add_argument("output", help="Output WAV file path")
    parser.add_argument("--preset", default="none", choices=list(PRESET_CONFIGS.keys()),
                        help="Analog emulation preset (default: none)")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed (default: 42)")
    args = parser.parse_args(argv)

    sr, raw = wavfile.read(args.input)
    audio_f32, _ = _wav_to_float32(raw)
    try:
        processed = apply_analog_preset(audio_f32, sr, preset=args.preset, seed=args.seed)
    except ValueError as exc:
        parser.error(str(exc))
    wavfile.write(args.output, sr, np.clip(processed, -1.0, 1.0))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
