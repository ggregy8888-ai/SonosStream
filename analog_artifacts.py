"""Procedural analog media artifacts (vinyl crackle, pink noise, tape hiss, dropouts).

All generators are deterministic by ``seed`` / ``np.random.Generator`` and operate
internally in ``np.float64`` without external WAV samples.
"""

from __future__ import annotations

import numpy as np
from scipy import signal

# Paul Kellet's 3-pole/3-zero pinking filter coefficients (accurate +/-0.05 dB above 9 Hz @ 44.1/48 kHz)
_PINK_B = np.array([0.049922035, -0.095993537, 0.050612699, -0.004408786], dtype=np.float64)
_PINK_A = np.array([1.0, -2.494956002, 2.017265875, -0.522189400], dtype=np.float64)

_SOS_CACHE: dict[tuple, tuple[np.ndarray, float]] = {}


def _ensure_rng(seed: int | np.random.Generator | None) -> np.random.Generator:
    if isinstance(seed, np.random.Generator):
        return seed
    return np.random.default_rng(42 if seed is None else int(seed))


def _ensure_2d(audio: np.ndarray) -> tuple[np.ndarray, bool]:
    arr = np.asarray(audio, dtype=np.float64)
    if arr.ndim == 1:
        return arr[:, None], True
    if arr.ndim == 2:
        return arr, False
    raise ValueError(f"Expected 1D or 2D audio array, got shape {arr.shape}")


def _impulse_rms_gain(sos: np.ndarray, num_samples: int = 16384) -> float:
    """Compute exact stationary white-noise output RMS gain sqrt(sum(h^2)) via Parseval."""
    imp = np.zeros(num_samples, dtype=np.float64)
    imp[0] = 1.0
    h = signal.sosfilt(sos, imp)
    rms = float(np.sqrt(np.sum(h * h)))
    return rms if rms > 1e-12 else 1.0


def _get_pink_sos(sample_rate: int) -> tuple[np.ndarray, float]:
    key = ("pink", int(sample_rate))
    if key not in _SOS_CACHE:
        sos_pink = signal.tf2sos(_PINK_B, _PINK_A).astype(np.float64)
        hp_hz = min(20.0, 0.4 * sample_rate)
        sos_hp = signal.butter(1, hp_hz, btype="highpass", fs=sample_rate, output="sos")
        sos = np.vstack([sos_pink, sos_hp])
        _SOS_CACHE[key] = (sos, _impulse_rms_gain(sos))
    return _SOS_CACHE[key]


def _get_tape_hiss_sos(sample_rate: int) -> tuple[np.ndarray, float]:
    key = ("hiss", int(sample_rate))
    if key not in _SOS_CACHE:
        sos_pink, _ = _get_pink_sos(sample_rate)
        low_hz = min(1000.0, 0.25 * sample_rate)
        high_hz = min(12000.0, 0.48 * sample_rate)
        if high_hz <= low_hz + 10.0:
            low_hz = max(10.0, 0.1 * sample_rate)
            high_hz = 0.48 * sample_rate
        sos_bp = signal.butter(2, [low_hz, high_hz], btype="bandpass", fs=sample_rate, output="sos")
        sos = np.vstack([sos_pink, sos_bp])
        _SOS_CACHE[key] = (sos, _impulse_rms_gain(sos))
    return _SOS_CACHE[key]


def generate_pink_noise(
    num_samples: int,
    sample_rate: int,
    level_dbfs: float,
    rng: int | np.random.Generator = 42,
    channels: int = 2,
) -> np.ndarray:
    """Generate calibrated pink noise in ``float64`` with shape ``(num_samples, channels)``."""
    if num_samples <= 0:
        return np.zeros((0, channels), dtype=np.float64)
    gen = _ensure_rng(rng)
    sos, unit_rms = _get_pink_sos(sample_rate)
    white = gen.standard_normal((num_samples, channels), dtype=np.float64)
    pink = signal.sosfilt(sos, white, axis=0)
    target_rms = 10.0 ** (float(level_dbfs) / 20.0)
    return pink * (target_rms / unit_rms)


def generate_tape_hiss(
    num_samples: int,
    sample_rate: int,
    level_dbfs: float,
    rng: int | np.random.Generator = 42,
    channels: int = 2,
) -> np.ndarray:
    """Generate 1-12 kHz bandpassed pink noise (tape hiss) calibrated to ``level_dbfs``."""
    if num_samples <= 0:
        return np.zeros((0, channels), dtype=np.float64)
    gen = _ensure_rng(rng)
    sos, unit_rms = _get_tape_hiss_sos(sample_rate)
    white = gen.standard_normal((num_samples, channels), dtype=np.float64)
    hiss = signal.sosfilt(sos, white, axis=0)
    target_rms = 10.0 ** (float(level_dbfs) / 20.0)
    return hiss * (target_rms / unit_rms)


def _stylus_pulse(t: np.ndarray, tau: float) -> np.ndarray:
    """Smooth, non-ringing bipolar stylus velocity pulse with exact zero DC integral."""
    u = t / float(tau)
    return u * (1.0 - 0.5 * u) * np.exp(-u)


def _build_vinyl_kernels(sample_rate: int) -> tuple[np.ndarray, np.ndarray]:
    """Build non-ringing bipolar stylus click (h_sharp) and warm RIAA pop body (h_body) kernels."""
    len_sharp = max(12, int(np.ceil(0.006 * sample_rate)))
    t_sharp = np.arange(len_sharp, dtype=np.float64) / float(sample_rate)
    h_sharp = 0.65 * _stylus_pulse(t_sharp, 0.00019) + 0.35 * _stylus_pulse(t_sharp, 0.00048)
    peak_sharp = float(np.max(np.abs(h_sharp)))
    if peak_sharp > 0.0:
        h_sharp /= peak_sharp

    len_body = max(16, int(np.ceil(0.018 * sample_rate)))
    t_body = np.arange(len_body, dtype=np.float64) / float(sample_rate)
    h_body = _stylus_pulse(t_body, 0.00135)
    peak_body = float(np.max(np.abs(h_body)))
    if peak_body > 0.0:
        h_body /= peak_body

    return h_sharp, h_body


def _power_law_second_moment(base: float, span: float, exponent: float) -> float:
    """Exact numerical E[(base + span * U^exponent)^2] for U ~ Uniform(0, 1)."""
    u = np.linspace(0.0, 1.0, 20000, endpoint=False, dtype=np.float64) + 0.5 / 20000.0
    x = base + span * np.power(u, exponent)
    return float(np.mean(x * x))


_CLICK_AMP_EA2 = _power_law_second_moment(base=0.55, span=1.85, exponent=1.8)
_POP_AMP_EA2 = _power_law_second_moment(base=1.80, span=2.40, exponent=1.4)
# Uniform(0.10, 0.45): E[r] = 0.275, E[r^2] = (0.10^2 + 0.45^2 + 0.10*0.45) / 3
_CLICK_BODY_ER = 0.275
_CLICK_BODY_ER2 = (0.10 * 0.10 + 0.45 * 0.45 + 0.10 * 0.45) / 3.0


def _crackle_scale(
    sample_rate: int,
    dust_per_sec: float,
    pops_per_sec: float,
    level_dbfs: float,
    scratch: bool,
    h_sharp: np.ndarray,
    h_body: np.ndarray,
) -> float:
    """Compute analytical scaling factor via Campbell's theorem + 15% stereo crosstalk."""
    e_sharp = float(np.sum(h_sharp * h_sharp))
    e_body = float(np.sum(h_body * h_body))
    m_len = min(len(h_sharp), len(h_body))
    e_cross = float(np.sum(h_sharp[:m_len] * h_body[:m_len]))

    e_click_event = _CLICK_AMP_EA2 * (
        e_sharp + _CLICK_BODY_ER2 * e_body + 2.0 * _CLICK_BODY_ER * e_cross
    )
    e_pop_event = _POP_AMP_EA2 * (
        (0.65 * 0.65) * e_sharp + e_body + 2.0 * 0.65 * e_cross
    )

    # Each groove defect strikes one 45-degree wall (L or R with p=0.5) + 15% cartridge crosstalk
    wall_xt_factor = 0.5 * (1.0 + 0.15 * 0.15)
    var_ch = (
        wall_xt_factor
        * (float(dust_per_sec) * e_click_event + float(pops_per_sec) * e_pop_event)
        / float(sample_rate)
    )
    if scratch:
        e_scratch_event = (2.4 ** 2) * e_sharp + (3.2 ** 2) * e_body + 2.0 * 2.4 * 3.2 * e_cross
        p0 = 0.92 + 0.15 * 0.18
        p1 = 0.18 + 0.15 * 0.92
        var_ch += 0.5 * (p0 * p0 + p1 * p1) * e_scratch_event / (1.800 * float(sample_rate))

    theo_rms = float(np.sqrt(max(var_ch, 1e-18)))
    target_rms = 10.0 ** (float(level_dbfs) / 20.0)
    return target_rms / theo_rms


def _place_spaced_indices(
    rng: np.random.Generator,
    count: int,
    num_samples: int,
    min_gap: int,
) -> np.ndarray:
    """Draw ``count`` sample indices while spreading close collisions >= min_gap apart when possible."""
    if count <= 0 or num_samples <= 0:
        return np.empty(0, dtype=np.int64)
    idx = np.sort(rng.integers(0, num_samples, size=count))
    if count <= 1 or min_gap <= 1 or count * min_gap >= num_samples:
        return idx
    for i in range(1, count):
        if idx[i] - idx[i - 1] < min_gap:
            idx[i] = min(num_samples - 1, idx[i - 1] + min_gap)
    return idx


def generate_vinyl_crackle(
    num_samples: int,
    sample_rate: int,
    dust_per_sec: float = 1.9,
    pops_per_sec: float = 0.45,
    level_dbfs: float = -50.5,
    scratch: bool = False,
    seed: int | np.random.Generator = 42,
) -> np.ndarray:
    """Generate procedural vinyl clicks, warm pops, optional 33 1/3 RPM scratch, and 15% crosstalk."""
    if num_samples <= 0:
        return np.zeros((0, 2), dtype=np.float64)

    gen = _ensure_rng(seed)
    h_sharp, h_body = _build_vinyl_kernels(sample_rate)
    duration = float(num_samples) / float(sample_rate)

    sharp_trains = np.zeros((num_samples, 2), dtype=np.float64)
    body_trains = np.zeros((num_samples, 2), dtype=np.float64)

    if dust_per_sec > 0.0:
        n_clicks = int(gen.poisson(dust_per_sec * duration))
        if n_clicks > 0:
            min_gap = min(
                int(0.016 * sample_rate),
                max(0, int(0.25 * sample_rate / max(dust_per_sec, 1.0))),
            )
            idx = _place_spaced_indices(gen, n_clicks, num_samples, min_gap)
            ch = gen.integers(0, 2, size=n_clicks)
            pol = gen.choice(np.array([-1.0, 1.0]), size=n_clicks, p=[0.30, 0.70])
            amp = (0.55 + 1.85 * (gen.random(n_clicks) ** 1.8)) * pol
            body_ratio = gen.uniform(0.10, 0.45, size=n_clicks)
            np.add.at(sharp_trains, (idx, ch), amp)
            np.add.at(body_trains, (idx, ch), amp * body_ratio)

    if pops_per_sec > 0.0:
        n_pops = int(gen.poisson(pops_per_sec * duration))
        if n_pops > 0:
            min_gap = min(
                int(0.030 * sample_rate),
                max(0, int(0.25 * sample_rate / max(pops_per_sec, 1.0))),
            )
            idx = _place_spaced_indices(gen, n_pops, num_samples, min_gap)
            ch = gen.integers(0, 2, size=n_pops)
            pol = gen.choice(np.array([-1.0, 1.0]), size=n_pops, p=[0.25, 0.75])
            amp = (1.80 + 2.40 * (gen.random(n_pops) ** 1.4)) * pol
            np.add.at(sharp_trains, (idx, ch), 0.65 * amp)
            np.add.at(body_trains, (idx, ch), amp)

    if scratch:
        period = max(1, int(round(1.800 * sample_rate)))
        offset = int(round(0.45 * sample_rate)) % period
        pan = (0.92, 0.18) if gen.random() < 0.5 else (0.18, 0.92)
        pos = offset
        while pos < num_samples:
            jitter = int(gen.integers(-12, 13))
            idx = pos + jitter
            if 0 <= idx < num_samples:
                sharp_trains[idx, 0] += 2.4 * pan[0]
                sharp_trains[idx, 1] += 2.4 * pan[1]
                body_trains[idx, 0] += 3.2 * pan[0]
                body_trains[idx, 1] += 3.2 * pan[1]
            pos += period

    raw = np.empty((num_samples, 2), dtype=np.float64)
    for ch_i in range(2):
        c_sharp = signal.fftconvolve(sharp_trains[:, ch_i], h_sharp, mode="full")[:num_samples]
        c_body = signal.fftconvolve(body_trains[:, ch_i], h_body, mode="full")[:num_samples]
        raw[:, ch_i] = c_sharp + c_body

    out = np.empty_like(raw)
    out[:, 0] = raw[:, 0] + 0.15 * raw[:, 1]
    out[:, 1] = raw[:, 1] + 0.15 * raw[:, 0]

    scale = _crackle_scale(sample_rate, dust_per_sec, pops_per_sec, level_dbfs, scratch, h_sharp, h_body)
    return out * scale


def _dropout_envelope(n_att: int, n_rel: int, depth: float) -> np.ndarray:
    att = 0.5 * (1.0 - np.cos(np.pi * np.arange(n_att, dtype=np.float64) / float(n_att)))
    rel = 0.5 * (1.0 + np.cos(np.pi * np.arange(n_rel, dtype=np.float64) / float(n_rel)))
    return np.concatenate([att, rel]) * float(depth)


def _get_dropout_lpf_sos(sample_rate: int) -> np.ndarray:
    key = ("dropout_lpf", int(sample_rate))
    if key not in _SOS_CACHE:
        cutoff = min(1500.0, 0.48 * sample_rate)
        sos = signal.butter(2, cutoff, btype="lowpass", fs=sample_rate, output="sos")
        _SOS_CACHE[key] = (sos, 1.0)
    return _SOS_CACHE[key][0]


def apply_cassette_dropouts(
    audio: np.ndarray,
    sample_rate: int,
    wear: float = 0.15,
    seed: int | np.random.Generator = 42,
) -> np.ndarray:
    """Apply Wallace spacing loss dropouts (12 ms attack, 55 ms release, up to -6 dB + 1.5 kHz LPF)."""
    x, was_1d = _ensure_2d(audio)
    if wear <= 0.0 or x.shape[0] == 0:
        out = x.copy()
        return out[:, 0] if was_1d else out

    gen = _ensure_rng(seed)
    n_samples, n_ch = x.shape
    duration = float(n_samples) / float(sample_rate)
    rate_hz = 0.15 + 1.85 * (float(wear) ** 1.3)
    n_events = int(gen.poisson(rate_hz * duration))

    if n_events == 0:
        out = x.copy()
        return out[:, 0] if was_1d else out

    n_att = max(1, int(round(0.012 * sample_rate)))
    n_rel = max(1, int(round(0.055 * sample_rate)))
    max_skew = int(round(0.008 * sample_rate))
    env = np.zeros((n_samples, n_ch), dtype=np.float64)

    centers = gen.integers(0, n_samples, size=n_events)
    for n0 in centers:
        depth = float(np.clip(wear * gen.uniform(0.45, 1.0), 0.0, 1.0))
        pulse = _dropout_envelope(n_att, n_rel, depth)
        p_len = len(pulse)
        skew = int(gen.integers(-max_skew, max_skew + 1)) if (n_ch == 2 and max_skew > 0) else 0
        offsets = (0, skew) if n_ch == 2 else (0,) * n_ch
        for ch, off in enumerate(offsets):
            start = int(n0) + off - n_att
            end = start + p_len
            dst_s = max(0, start)
            dst_e = min(n_samples, end)
            if dst_s < dst_e:
                src_s = dst_s - start
                src_e = src_s + (dst_e - dst_s)
                env[dst_s:dst_e, ch] = np.maximum(env[dst_s:dst_e, ch], pulse[src_s:src_e])

    env = np.clip(env, 0.0, 1.0)
    sos = _get_dropout_lpf_sos(sample_rate)
    x_lpf = signal.sosfilt(sos, x, axis=0)
    min_gain = 10.0 ** (-6.0 / 20.0)
    dull = (1.0 - env) * x + env * x_lpf
    gain = 1.0 - env * (1.0 - min_gain)
    out = dull * gain
    return out[:, 0] if was_1d else out


# ---------------------------------------------------------------- stateful streaming helpers

class StreamingPinkNoise:
    """Stateful block-by-block calibrated pink noise generator."""

    def __init__(self, sample_rate: int, level_dbfs: float, rng: np.random.Generator, channels: int = 2):
        self.sos, unit_rms = _get_pink_sos(sample_rate)
        self.gain = (10.0 ** (float(level_dbfs) / 20.0)) / unit_rms
        self.rng = rng
        self.channels = channels
        self.zi = np.zeros((self.sos.shape[0], 2, channels), dtype=np.float64)

    def next_block(self, num_samples: int) -> np.ndarray:
        if num_samples <= 0:
            return np.zeros((0, self.channels), dtype=np.float64)
        white = self.rng.standard_normal((num_samples, self.channels), dtype=np.float64)
        y, self.zi = signal.sosfilt(self.sos, white, axis=0, zi=self.zi)
        return y * self.gain


class StreamingTapeHiss:
    """Stateful block-by-block calibrated 1-12 kHz tape hiss generator."""

    def __init__(self, sample_rate: int, level_dbfs: float, rng: np.random.Generator, channels: int = 2):
        self.sos, unit_rms = _get_tape_hiss_sos(sample_rate)
        self.gain = (10.0 ** (float(level_dbfs) / 20.0)) / unit_rms
        self.rng = rng
        self.channels = channels
        self.zi = np.zeros((self.sos.shape[0], 2, channels), dtype=np.float64)

    def next_block(self, num_samples: int) -> np.ndarray:
        if num_samples <= 0:
            return np.zeros((0, self.channels), dtype=np.float64)
        white = self.rng.standard_normal((num_samples, self.channels), dtype=np.float64)
        y, self.zi = signal.sosfilt(self.sos, white, axis=0, zi=self.zi)
        return y * self.gain


class StreamingVinylCrackle:
    """Stateful block-by-block vinyl click & pop generator with overlap-add kernel tails."""

    def __init__(
        self,
        sample_rate: int,
        dust_per_sec: float,
        pops_per_sec: float,
        level_dbfs: float,
        scratch: bool,
        rng: np.random.Generator,
    ):
        self.sample_rate = int(sample_rate)
        self.dust_per_sec = float(dust_per_sec)
        self.pops_per_sec = float(pops_per_sec)
        self.scratch = bool(scratch)
        self.rng = rng
        self.h_sharp, self.h_body = _build_vinyl_kernels(self.sample_rate)
        self.scale = _crackle_scale(
            self.sample_rate, self.dust_per_sec, self.pops_per_sec, level_dbfs, self.scratch,
            self.h_sharp, self.h_body,
        )
        self.tail_sharp = np.zeros((len(self.h_sharp) - 1, 2), dtype=np.float64)
        self.tail_body = np.zeros((len(self.h_body) - 1, 2), dtype=np.float64)
        self.sample_pos = 0
        self.last_click_pos = -self.sample_rate
        self.last_pop_pos = -self.sample_rate
        self.min_click_gap = min(
            int(0.016 * self.sample_rate),
            max(0, int(0.25 * self.sample_rate / max(self.dust_per_sec, 1.0))),
        )
        self.min_pop_gap = min(
            int(0.030 * self.sample_rate),
            max(0, int(0.25 * self.sample_rate / max(self.pops_per_sec, 1.0))),
        )
        self.period = max(1, int(round(1.800 * self.sample_rate)))
        self.next_scratch_base = int(round(0.45 * self.sample_rate)) % self.period
        self.next_scratch_pos = self.next_scratch_base + int(self.rng.integers(-12, 13))
        self.scratch_pan = (0.92, 0.18) if self.rng.random() < 0.5 else (0.18, 0.92)

    def next_block(self, num_samples: int) -> np.ndarray:
        if num_samples <= 0:
            return np.zeros((0, 2), dtype=np.float64)

        duration = float(num_samples) / float(self.sample_rate)
        sharp_trains = np.zeros((num_samples, 2), dtype=np.float64)
        body_trains = np.zeros((num_samples, 2), dtype=np.float64)

        if self.dust_per_sec > 0.0:
            n_clicks = int(self.rng.poisson(self.dust_per_sec * duration))
            if n_clicks > 0:
                idx = np.sort(self.rng.integers(0, num_samples, size=n_clicks))
                ch = self.rng.integers(0, 2, size=n_clicks)
                pol = self.rng.choice(np.array([-1.0, 1.0]), size=n_clicks, p=[0.30, 0.70])
                amp = (0.55 + 1.85 * (self.rng.random(n_clicks) ** 1.8)) * pol
                body_ratio = self.rng.uniform(0.10, 0.45, size=n_clicks)
                for k in range(n_clicks):
                    pos_abs = self.sample_pos + int(idx[k])
                    if pos_abs - self.last_click_pos < self.min_click_gap:
                        pos_abs = self.last_click_pos + self.min_click_gap
                    rel = pos_abs - self.sample_pos
                    if 0 <= rel < num_samples:
                        c_i = int(ch[k])
                        sharp_trains[rel, c_i] += amp[k]
                        body_trains[rel, c_i] += amp[k] * body_ratio[k]
                        self.last_click_pos = pos_abs

        if self.pops_per_sec > 0.0:
            n_pops = int(self.rng.poisson(self.pops_per_sec * duration))
            if n_pops > 0:
                idx = np.sort(self.rng.integers(0, num_samples, size=n_pops))
                ch = self.rng.integers(0, 2, size=n_pops)
                pol = self.rng.choice(np.array([-1.0, 1.0]), size=n_pops, p=[0.25, 0.75])
                amp = (1.80 + 2.40 * (self.rng.random(n_pops) ** 1.4)) * pol
                for k in range(n_pops):
                    pos_abs = self.sample_pos + int(idx[k])
                    if pos_abs - self.last_pop_pos < self.min_pop_gap:
                        pos_abs = self.last_pop_pos + self.min_pop_gap
                    rel = pos_abs - self.sample_pos
                    if 0 <= rel < num_samples:
                        c_i = int(ch[k])
                        sharp_trains[rel, c_i] += 0.65 * amp[k]
                        body_trains[rel, c_i] += amp[k]
                        self.last_pop_pos = pos_abs

        if self.scratch:
            block_end = self.sample_pos + num_samples
            while self.next_scratch_pos < block_end:
                rel = self.next_scratch_pos - self.sample_pos
                if 0 <= rel < num_samples:
                    sharp_trains[rel, 0] += 2.4 * self.scratch_pan[0]
                    sharp_trains[rel, 1] += 2.4 * self.scratch_pan[1]
                    body_trains[rel, 0] += 3.2 * self.scratch_pan[0]
                    body_trains[rel, 1] += 3.2 * self.scratch_pan[1]
                self.next_scratch_base += self.period
                self.next_scratch_pos = self.next_scratch_base + int(self.rng.integers(-12, 13))

        self.sample_pos += num_samples

        raw = np.empty((num_samples, 2), dtype=np.float64)
        ls = len(self.h_sharp) - 1
        lb = len(self.h_body) - 1
        new_tail_sharp = np.zeros((ls, 2), dtype=np.float64)
        new_tail_body = np.zeros((lb, 2), dtype=np.float64)

        for ch_i in range(2):
            cs = signal.fftconvolve(sharp_trains[:, ch_i], self.h_sharp, mode="full")
            cb = signal.fftconvolve(body_trains[:, ch_i], self.h_body, mode="full")
            take_s = min(ls, num_samples)
            cs[:take_s] += self.tail_sharp[:take_s, ch_i]
            if num_samples < ls:
                new_tail_sharp[: ls - num_samples, ch_i] += self.tail_sharp[num_samples:, ch_i]
            new_tail_sharp[:, ch_i] += cs[num_samples : num_samples + ls]

            take_b = min(lb, num_samples)
            cb[:take_b] += self.tail_body[:take_b, ch_i]
            if num_samples < lb:
                new_tail_body[: lb - num_samples, ch_i] += self.tail_body[num_samples:, ch_i]
            new_tail_body[:, ch_i] += cb[num_samples : num_samples + lb]

            raw[:, ch_i] = cs[:num_samples] + cb[:num_samples]

        self.tail_sharp = new_tail_sharp
        self.tail_body = new_tail_body

        out = np.empty_like(raw)
        out[:, 0] = raw[:, 0] + 0.15 * raw[:, 1]
        out[:, 1] = raw[:, 1] + 0.15 * raw[:, 0]
        return out * self.scale


class StreamingCassetteDropouts:
    """Stateful block-by-block Wallace spacing loss dropout processor."""

    def __init__(self, sample_rate: int, wear: float, rng: np.random.Generator, channels: int = 2):
        self.sample_rate = int(sample_rate)
        self.wear = float(wear)
        self.rng = rng
        self.channels = channels
        self.sos = _get_dropout_lpf_sos(self.sample_rate)
        self.zi = np.zeros((self.sos.shape[0], 2, channels), dtype=np.float64)
        self.n_att = max(1, int(round(0.012 * self.sample_rate)))
        self.n_rel = max(1, int(round(0.055 * self.sample_rate)))
        self.max_skew = int(round(0.008 * self.sample_rate))
        self.tail_len = self.n_att + self.n_rel + 2 * self.max_skew + 4
        self.env_tail = np.zeros((self.tail_len, channels), dtype=np.float64)

    def process(self, audio: np.ndarray) -> np.ndarray:
        x = np.asarray(audio, dtype=np.float64)
        n_samples = x.shape[0]
        if self.wear <= 0.0 or n_samples == 0:
            return x.copy()

        x_lpf, self.zi = signal.sosfilt(self.sos, x, axis=0, zi=self.zi)
        duration = float(n_samples) / float(self.sample_rate)
        rate_hz = 0.15 + 1.85 * (self.wear ** 1.3)
        n_events = int(self.rng.poisson(rate_hz * duration))

        buf = np.zeros((n_samples + self.tail_len, self.channels), dtype=np.float64)
        buf[: self.tail_len] = self.env_tail

        for _ in range(n_events):
            n0 = int(self.rng.integers(0, n_samples))
            depth = float(np.clip(self.wear * self.rng.uniform(0.45, 1.0), 0.0, 1.0))
            pulse = _dropout_envelope(self.n_att, self.n_rel, depth)
            p_len = len(pulse)
            skew = int(self.rng.integers(-self.max_skew, self.max_skew + 1)) if (
                self.channels == 2 and self.max_skew > 0
            ) else 0
            offsets = (0, skew) if self.channels == 2 else (0,) * self.channels
            for ch, off in enumerate(offsets):
                start = max(0, n0 + self.max_skew + off)
                end = min(len(buf), start + p_len)
                if start < end:
                    buf[start:end, ch] = np.maximum(buf[start:end, ch], pulse[: end - start])

        env = np.clip(buf[:n_samples], 0.0, 1.0)
        self.env_tail[:] = 0.0
        rem = len(buf) - n_samples
        take = min(self.tail_len, rem)
        self.env_tail[:take] = buf[n_samples : n_samples + take]

        min_gain = 10.0 ** (-6.0 / 20.0)
        dull = (1.0 - env) * x + env * x_lpf
        gain = 1.0 - env * (1.0 - min_gain)
        return dull * gain
