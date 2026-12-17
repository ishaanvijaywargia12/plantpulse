"""Absolute vibration limit, for wear too slow for the EWMA.

The EWMA compares a signal with its own recent past, so wear spread over an hour or more is
learned as the new normal and never alarms. This detector compares with two levels that do not
move: the machine's healthy level, measured at commissioning, and ISO 10816-3 zone D. The limit
is whichever comes first, twice the healthy level or 4.5 mm/s (copilot/corpus/guide-vibration.md).

It works on a 60 s mean, so a spike cannot trip it. Vibration only: ISO gives it an absolute
scale, while a healthy temperature depends on the weather.
"""

from __future__ import annotations

from collections import deque

import numpy as np

from .series import SIGNALS, Decisions, Series

ZONE_D_MM_S = 4.5
WINDOW = 120  # samples: 60 s at 2 Hz
VIBRATION = SIGNALS.index("vibration_mm_s")


class VibrationLimit:
    def __init__(self, healthy_mean: float) -> None:
        self.limit = min(2 * healthy_mean, ZONE_D_MM_S)
        self._window: deque[float] = deque(maxlen=WINDOW)

    def update(self, s: Series) -> Decisions:
        d = Decisions.empty(len(s))
        for i, x in enumerate(s.X[:, VIBRATION].tolist()):
            if x == x:  # not NaN
                self._window.append(x)
            if x != x or len(self._window) < WINDOW:
                d.hit[i] = -1
                continue
            mean = sum(self._window) / WINDOW
            d.score[i] = mean
            if mean > self.limit:
                d.hit[i], d.signal[i] = 1, VIBRATION
        return d
