"""Streaming stereo meters at the input to the codec. The audio is never changed."""
from dataclasses import dataclass
import math
import threading
import time

import numpy as np
from scipy.signal import upfirdn

# Symmetric example interpolator, ITU-R BS.1770-5 Annex 2, four phases.
_HALF = [0.001708984375, -0.0291748046875, -0.0189208984375, -0.00830078125,
         0.010986328125, 0.029296875, 0.0330810546875, 0.014892578125,
         -0.0196533203125, -0.0517578125, -0.0582275390625, -0.026611328125,
         0.033203125, 0.089111328125, 0.1015625, 0.047607421875,
         -0.0594482421875, -0.16650390625, -0.2003173828125, -0.102294921875,
         0.1373291015625, 0.465087890625, 0.77978515625, 0.97216796875]
_TAPS = np.array(_HALF + _HALF[::-1])


def db(value):
    return 20 * math.log10(max(1e-6, float(value)))


@dataclass(frozen=True)
class Levels:
    peak: tuple = (-120., -120.)
    rms: tuple = (-120., -120.)
    true_peak: float = -120.
    overload: bool = False
    at: float = 0.


class Meter:
    """Single audio writer, immutable snapshots for the UI, one reset request."""
    def __init__(self, rate):
        self.rate = rate
        self.history = np.zeros((11, 2))
        self.energy = np.zeros(2)
        self.peak = np.zeros(2)
        self.max_tp = 0.
        self.overload = False
        self.latest = Levels()
        self.reset = threading.Event()

    def feed(self, block):
        if not len(block):
            return
        if self.reset.is_set():
            self.reset.clear()
            self.max_tp = 0.
            self.overload = False
            self.peak.fill(0.)
        x = np.asarray(block, dtype=np.float64)
        n = len(x)
        extended = np.concatenate((self.history, x))
        self.history = extended[-11:].copy()
        # Only read the causal output, never the artificial zero tail of a block.
        up = upfirdn(_TAPS, extended, up=4, axis=0)[44:44 + 4*n]
        current = np.max(np.abs(x), axis=0)
        self.peak = np.maximum(current, self.peak * 10 ** (-18 * n / self.rate / 20))
        self.max_tp = max(self.max_tp, float(np.max(np.abs(up))), float(current.max()))
        self.overload |= bool(np.any(current > 1.0))
        c = -math.expm1(-n / (0.300 * self.rate))
        self.energy += c * (np.mean(x*x, axis=0) - self.energy)
        self.latest = Levels(tuple(map(db, self.peak)), tuple(map(db, np.sqrt(self.energy))),
                             db(self.max_tp), self.overload, time.monotonic())
