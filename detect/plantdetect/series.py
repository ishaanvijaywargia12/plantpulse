"""The data every detector consumes: one machine's samples as numpy arrays.

`X[:, j]` is signal SIGNALS[j]; NaN means the sensor reported bad quality (NULL in the
database, 0xFFFF in the register). Detectors never see the fault labels.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

SIGNALS = ("temperature_c", "vibration_mm_s", "current_a", "speed_rpm")


@dataclass
class Series:
    ts_ms: np.ndarray  # int64, ascending
    X: np.ndarray      # float64, shape (n, len(SIGNALS)); NaN = bad quality

    def __len__(self) -> int:
        return len(self.ts_ms)

    def slice(self, start: int, stop: int) -> "Series":
        return Series(self.ts_ms[start:stop], self.X[start:stop])

    @staticmethod
    def from_rows(rows: list[tuple[int, dict[str, float | None]]]) -> "Series":
        """rows: (ts_ms, {signal: value or None}) in time order."""
        ts = np.fromiter((r[0] for r in rows), dtype=np.int64, count=len(rows))
        X = np.array([[np.nan if v[s] is None else v[s] for s in SIGNALS] for _, v in rows],
                     dtype=np.float64).reshape(len(rows), len(SIGNALS))
        return Series(ts, X)


@dataclass
class Decisions:
    """Per-sample output of a detector.

    hit:    1 = anomalous, 0 = normal, -1 = no decision (missing data or warming up)
    signal: index into SIGNALS of the signal most to blame, -1 if none
    score:  detector-specific size of the anomaly (z-score, isolation score, run length)
    """

    hit: np.ndarray
    signal: np.ndarray
    score: np.ndarray

    @staticmethod
    def empty(n: int) -> "Decisions":
        return Decisions(np.zeros(n, dtype=np.int8), np.full(n, -1, dtype=np.int8),
                         np.zeros(n, dtype=np.float64))
