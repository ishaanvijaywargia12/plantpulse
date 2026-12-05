"""Multivariate detector: Isolation Forest over the four signals of one machine.

Isolation Forest (Liu et al., 2008) builds random trees that split on random features at
random thresholds. Points in sparse regions are isolated in few splits, so a short average
path length means "anomalous". It needs no labels, only healthy data to learn what normal
looks like, which is the realistic situation: a plant has hours of normal running and few,
unlabelled failures.

Why it should beat the EWMA baseline here: normal values depend on load. On the conveyor,
current swings with every batch. A per-signal threshold has to tolerate the whole swing, but
"high vibration *for this current*" is a joint pattern, and the forest sees all four signals
together.

Features are a rolling mean of each signal over the last `window` samples (5 s at 2 Hz).
That averages away per-sample noise, so that the forest sees the machine state rather than
the noise, and costs at most `window / 2` samples of delay. A window containing a NULL makes
no decision; the rules handle bad data.

Threshold: the alarm threshold is `factor` times the highest score seen on the healthy
training data, so it is set relative to the model's own scale, and `factor` is tuned on
validation data. The blamed signal is the feature furthest (in training standard deviations)
from its training mean, a simple and explainable attribution.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sklearn.ensemble import IsolationForest

from .series import Decisions, Series

WINDOW = 10


def rolling_mean(X: np.ndarray, window: int) -> np.ndarray:
    """Row i = mean of X[i-window+1 .. i]; the first window-1 rows are NaN, and so is any
    window that contains a NaN (only that window: a plain cumulative sum would carry one NaN
    into every later row)."""
    out = np.full_like(X, np.nan)
    if len(X) < window:
        return out
    zero = np.zeros((1, X.shape[1]))
    nan = np.isnan(X)
    c = np.cumsum(np.vstack([zero, np.where(nan, 0.0, X)]), axis=0)
    bad = np.cumsum(np.vstack([zero, nan.astype(np.float64)]), axis=0)
    sums = c[window:] - c[:-window]
    out[window - 1:] = np.where(bad[window:] - bad[:-window] > 0, np.nan, sums / window)
    return out


@dataclass
class IForestModel:
    """A trained per-machine model: the forest plus training statistics."""

    forest: IsolationForest
    feat_mean: np.ndarray
    feat_std: np.ndarray
    train_score_max: float

    @staticmethod
    def train(healthy: Series, max_samples_fit: int = 50_000, n_estimators: int = 200,
              seed: int = 0) -> "IForestModel":
        F = rolling_mean(healthy.X, WINDOW)
        F = F[~np.isnan(F).any(axis=1)]
        rng = np.random.default_rng(seed)
        fit = F if len(F) <= max_samples_fit else F[rng.choice(len(F), max_samples_fit,
                                                               replace=False)]
        forest = IsolationForest(n_estimators=n_estimators, random_state=seed).fit(fit)
        scores = -forest.score_samples(F)  # higher = more anomalous
        return IForestModel(forest, F.mean(axis=0), F.std(axis=0) + 1e-9, float(scores.max()))


class IForestDetector:
    """Streaming wrapper: keeps the last WINDOW-1 rows so chunks join seamlessly."""

    def __init__(self, model: IForestModel, factor: float) -> None:
        self.model = model
        self.threshold = factor * model.train_score_max
        self._tail = np.empty((0, len(model.feat_mean)))

    def update(self, s: Series) -> Decisions:
        n = len(s)
        d = Decisions.empty(n)
        joined = np.vstack([self._tail, s.X])
        F = rolling_mean(joined, WINDOW)[len(self._tail):]
        self._tail = joined[-(WINDOW - 1):]
        ok = ~np.isnan(F).any(axis=1)
        d.hit[~ok] = -1
        if ok.any():
            score = -self.model.forest.score_samples(F[ok])
            d.score[ok] = score
            d.hit[ok] = (score > self.threshold).astype(np.int8)
            dev = np.abs((F[ok] - self.model.feat_mean) / self.model.feat_std)
            d.signal[ok] = dev.argmax(axis=1).astype(np.int8)
        return d
