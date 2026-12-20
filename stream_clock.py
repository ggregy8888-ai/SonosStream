"""Bound live latency without replaying samples already sent to a listener."""
from functools import lru_cache

import numpy as np


def bridge_gap(last, block, continuation=None, frames=128):
    """Join to fresh PCM using an unsent continuation, or hold the last sample."""
    if last is None or not len(block):
        return block
    n = min(frames, len(block))
    if continuation is not None:
        n = min(n, len(continuation))
    if n < 2:
        return block
    fade = (0.5 - 0.5 * np.cos(np.linspace(0, np.pi, n)))[:, None]
    start = continuation[:n] if continuation is not None else last
    result = block.copy()
    result[:n] = start * (1 - fade) + block[:n] * fade
    return result


@lru_cache(maxsize=4)
def _sinc_plan(length, change):
    # Leave both edges untouched. A raised-cosine phase ramp has zero
    # slope at either end, so adjacent blocks need no filter history.
    radius = 16
    positions = np.arange(radius, length + change - radius)
    phase = np.linspace(0, np.pi, len(positions))
    sample = positions - change * (0.5 - 0.5 * np.cos(phase))
    indices = np.floor(sample).astype(int)[:, None] + np.arange(1 - radius, radius + 1)
    distance = sample[:, None] - indices
    weights = np.sinc(distance) * np.sinc(distance / radius)
    weights /= weights.sum(axis=1, keepdims=True)
    return radius, indices, weights.astype(np.float32)


class ClockCorrection:
    """Filter burst jitter; take up small clock differences one sample at a time."""

    def __init__(self):
        self.lead = 0.0

    def adjust(self, block, lead_s):
        self.lead += 0.05 * (lead_s - self.lead)
        if len(block) < 256:
            return block
        if self.lead > 0.040 and lead_s > 0.020:
            change = -1
        elif self.lead < -0.008 and lead_s < -0.004:
            change = 1
        else:
            return block
        edge, indices, weights = _sinc_plan(len(block), change)
        middle = np.einsum("ij,ijk->ik", weights, block[indices])
        return np.concatenate((block[:edge], middle, block[-edge:]))
