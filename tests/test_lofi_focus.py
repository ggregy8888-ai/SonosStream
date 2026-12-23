"""Lo-Fi: Focus must be muffled, keep drum hits down and behave the same at any volume."""
from dataclasses import replace

import numpy as np
import pytest

from analog_presets import AnalogPresetStreamProcessor, PRESET_CONFIGS, StreamingHitSoftener

RATE = 48000


def render(x, preset="lofi_focus", block=1024):
    processor = AnalogPresetStreamProcessor(RATE, preset)
    return np.vstack([processor.process(x[i:i + block]) for i in range(0, len(x), block)])


def drums(seconds=6):
    """Steady quiet chord with a hard hit and a bright hat every 170 ms."""
    t = np.arange(seconds * RATE) / RATE
    beat = t % 0.17
    rng = np.random.default_rng(3)
    x = 0.05 * (np.sin(2 * np.pi * 220 * t) + np.sin(2 * np.pi * 330 * t))
    x += 0.6 * np.sin(2 * np.pi * 180 * beat) * np.exp(-beat / 0.03)
    x += 0.15 * rng.standard_normal(len(t)) * np.exp(-beat / 0.02)
    return np.column_stack((x, x)).astype(np.float32)


def band(x, low, high):
    power = np.abs(np.fft.rfft(x[RATE:, 0].astype(float))) ** 2
    f = np.fft.rfftfreq(len(x) - RATE, 1 / RATE)
    return 10 * np.log10(power[(f >= low) & (f < high)].sum())


def punch(x):
    """Distance between hits and the material between them, in dB."""
    y = x[2 * RATE:].astype(float)
    level = 10 * np.log10((y[:len(y) // 480 * 480, 0].reshape(-1, 480) ** 2).mean(1) + 1e-12)
    return np.percentile(level, 95) - np.percentile(level, 30)


def test_highs_are_muffled_relative_to_the_body():
    x = drums()
    y = render(x)
    change = {edges: band(y, *edges) - band(x, *edges) for edges in ((150, 1500), (3000, 6000), (6000, 18000))}
    assert change[3000, 6000] < change[150, 1500] - 12
    assert change[6000, 18000] < change[150, 1500] - 28


def test_hits_are_softened(monkeypatch):
    x = drums()
    softened = punch(render(x))
    monkeypatch.setitem(PRESET_CONFIGS, "lofi_focus", replace(PRESET_CONFIGS["lofi_focus"], soften=0.0))
    assert softened < punch(render(x)) - 3
    assert softened < punch(x) - 3


@pytest.mark.parametrize("volume", [0.5, 0.15])
def test_softening_does_not_depend_on_source_volume(volume):
    x = drums().astype(float)
    full = StreamingHitSoftener(RATE, 0.85).process(x)
    quiet = StreamingHitSoftener(RATE, 0.85).process(x * volume)
    np.testing.assert_allclose(quiet[RATE:] / volume, full[RATE:], atol=0.02)


def test_first_bars_are_not_squashed():
    t = np.arange(4 * RATE) / RATE
    x = np.repeat((0.2 * np.sin(2 * np.pi * 300 * t))[:, None], 2, axis=1).astype(np.float32)
    y = render(x)
    early, late = (np.std(y[int(a * RATE):int(b * RATE)]) for a, b in ((0.3, 0.8), (3, 4)))
    assert abs(20 * np.log10(early / late)) < 1.5


def test_softener_only_turns_down_and_never_exceeds_its_limit():
    x = np.vstack((drums(2) * 0.05, drums(2))).astype(float)
    y = StreamingHitSoftener(RATE, 0.85).process(x)
    loud = np.abs(x) > 1e-3
    ratio = y[loud] / x[loud]
    assert ratio.max() <= 1 + 1e-9
    assert ratio.min() >= 10 ** (-StreamingHitSoftener.MAX_CUT_DB / 20) - 1e-9
