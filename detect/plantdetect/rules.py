"""Data-quality rules: the sensor faults that statistics cannot see.

* bad_quality: a signal reported NULL (0xFFFF). Unambiguous, so it fires at once.
* flatline:    a signal repeated the exact same value for `flatline_len[j]` samples in a row.
               A stuck sensor reports a perfectly normal number, so no threshold on the value
               can catch it. Only the missing noise gives it away.

Run lengths are calibrated on healthy data (calibrate_flatline), because quantisation makes
healthy repeats common: speed is whole rpm with about 0.8 rpm of noise, so equal neighbours are
routine. A fixed guess would either miss stuck values or fire all day.
"""

from __future__ import annotations

import math

import numpy as np

from .series import SIGNALS, Decisions, Series


def longest_runs(X: np.ndarray) -> list[int]:
    """Longest run of identical consecutive non-NaN values, per signal."""
    out = []
    for j in range(X.shape[1]):
        col = X[:, j]
        best = run = 0
        prev = math.nan
        for v in col.tolist():
            run = run + 1 if v == prev else 1  # NaN != NaN, so a NaN breaks the run
            prev = v
            if v == v:  # not NaN
                best = max(best, run)
        out.append(best)
    return out


def calibrate_flatline(healthy: Series, margin: float = 2.0, minimum: int = 6) -> list[int]:
    """Run length per signal that healthy data never reached, times a safety margin."""
    return [max(minimum, math.ceil(margin * r)) for r in longest_runs(healthy.X)]


class Rules:
    """Streaming: call update() with consecutive chunks of one machine's series."""

    def __init__(self, flatline_len: list[int]) -> None:
        if len(flatline_len) != len(SIGNALS):
            raise ValueError("one flatline length per signal")
        self.flatline_len = list(flatline_len)
        self._prev = [math.nan] * len(SIGNALS)
        self._run = [0] * len(SIGNALS)

    def update(self, s: Series) -> Decisions:
        n = len(s)
        d = Decisions.empty(n)
        hit, sig, score = d.hit.tolist(), d.signal.tolist(), d.score.tolist()
        rows = s.X.tolist()
        prev, run, limit = self._prev, self._run, self.flatline_len
        for i, row in enumerate(rows):
            for j, v in enumerate(row):
                if v != v:  # NaN: bad quality
                    run[j] = 0
                    prev[j] = math.nan
                    if not hit[i]:
                        hit[i], sig[i], score[i] = 1, j, math.inf
                    continue
                run[j] = run[j] + 1 if v == prev[j] else 1
                prev[j] = v
                if run[j] >= limit[j] and not hit[i]:
                    hit[i], sig[i], score[i] = 1, j, float(run[j])
        return Decisions(np.array(hit, dtype=np.int8), np.array(sig, dtype=np.int8),
                         np.array(score, dtype=np.float64))
