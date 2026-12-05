"""Baseline detector: per-signal EWMA mean and variance, alarm on a large z-score.

For each signal x the detector keeps an exponentially weighted mean m and variance v and
scores z = (x - m) / sqrt(v). A sample is anomalous when max_j |z_j| > z_max.

Decisions worth defending:
* Warm-up with plain statistics. Starting an EWMA variance at 0 makes early z-scores huge.
  The first `warmup` samples are averaged plainly to seed m and v, and they make no decisions.
* Freeze while anomalous. If the baseline kept learning during a fault, a slow fault such as
  bearing wear would be absorbed into "normal", and a big excursion would inflate the variance
  and blind the detector for a long time afterwards. So m and v update only on normal samples.
  A safeguard re-baselines after `rebaseline_after` anomalous samples in a row, so a real,
  permanent change of operating point cannot hold an alarm on forever.
* Hold off learning after an alarm. When a fault ends, the machine takes minutes to recover
  (temperature relaxes with the thermal time constant). Those samples fall under the threshold,
  so without a holdoff they were learned as normal, and their slow systematic deviation
  inflated the variance. With faults every ~30 min and a 30 min half-life it never recovered:
  on motor-01 a +20 C overheat then scored only z 3-4.7 and was missed. So the baseline does
  not learn until `holdoff_s` after the last anomalous sample: 900 s, 3 thermal time
  constants of the slowest machine, when the tail is within 5% of settled. (Clipping
  deviations, Huber-style, was tried first and did not help: the inflation comes from many
  1-3 sd samples, not from a few large ones.)
* It is univariate, so a load change that legitimately moves current and temperature together
  looks the same as a fault. That is the known weakness this baseline is here to show.
"""

from __future__ import annotations

import math

import numpy as np

from .series import SIGNALS, Decisions, Series


class Ewma:
    def __init__(self, half_life_s: float, z_max: float, dt_s: float = 0.5,
                 warmup: int = 1200, rebaseline_after: int = 3600,
                 holdoff_s: float = 900.0) -> None:
        self.alpha = 1.0 - 0.5 ** (dt_s / half_life_s)
        self.z_max = z_max
        self.warmup = warmup
        self.rebaseline_after = rebaseline_after
        self.holdoff = int(holdoff_s / dt_s)  # samples
        self._since_hit = self.holdoff          # samples since the last anomalous one
        k = len(SIGNALS)
        self._m = [0.0] * k
        self._v = [0.0] * k
        self._n = [0] * k          # samples seen per signal (for the warm-up)
        self._sum = [0.0] * k
        self._sumsq = [0.0] * k
        self._anomalous_run = 0

    def update(self, s: Series) -> Decisions:
        n = len(s)
        hit = [0] * n
        sig = [-1] * n
        score = [0.0] * n
        a, m, v = self.alpha, self._m, self._v
        for i, row in enumerate(s.X.tolist()):
            if any(x != x for x in row) or self._n[0] < self.warmup:
                hit[i] = -1  # missing data (rules handle it) or still warming up
                self._learn(row)
                continue
            best_j, best_z = -1, 0.0
            for j, x in enumerate(row):
                z = abs(x - m[j]) / math.sqrt(v[j]) if v[j] > 0 else 0.0
                if z > best_z:
                    best_j, best_z = j, z
            sig[i], score[i] = best_j, best_z
            if best_z > self.z_max:
                hit[i] = 1
                self._anomalous_run += 1
                self._since_hit = 0
                if self._anomalous_run < self.rebaseline_after:
                    continue  # freeze the baseline while anomalous
            else:
                self._anomalous_run = 0
                self._since_hit += 1
                if self._since_hit < self.holdoff:
                    continue  # still recovering from an anomaly: do not learn yet
            for j, x in enumerate(row):  # standard EW mean / variance update
                d = x - m[j]
                m[j] += a * d
                v[j] = (1 - a) * (v[j] + a * d * d)
        return Decisions(np.array(hit, dtype=np.int8), np.array(sig, dtype=np.int8),
                         np.array(score, dtype=np.float64))

    def _learn(self, row: list[float]) -> None:
        """Warm-up: accumulate plain mean/variance, then seed the EWMA from them."""
        for j, x in enumerate(row):
            if x != x or self._n[j] >= self.warmup:
                continue
            self._n[j] += 1
            self._sum[j] += x
            self._sumsq[j] += x * x
            if self._n[j] == self.warmup:
                mean = self._sum[j] / self._n[j]
                self._m[j] = mean
                self._v[j] = max(self._sumsq[j] / self._n[j] - mean * mean, 1e-12)
