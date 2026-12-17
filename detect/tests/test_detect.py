import math

import numpy as np
import pytest

from plantdetect.events import Alarm, EventBuilder, run_offline
from plantdetect.ewma import Ewma
from plantdetect.iforest import WINDOW, IForestDetector, IForestModel, rolling_mean
from plantdetect.limits import WINDOW as LIMIT_WINDOW
from plantdetect.limits import VibrationLimit
from plantdetect.rules import Rules, calibrate_flatline, longest_runs
from plantdetect.scoring import Fault, score
from plantdetect.series import SIGNALS, Decisions, Series

DT = 500  # ms between samples (2 Hz, the collector's default poll)


def series(X, t0=0):
    X = np.asarray(X, dtype=float)
    return Series(t0 + DT * np.arange(len(X), dtype=np.int64), X)


def noisy(n, seed=0, means=(50.0, 2.0, 15.0, 2950.0), sds=(0.05, 0.08, 0.1, 0.8)):
    rng = np.random.default_rng(seed)
    X = rng.normal(means, sds, size=(n, 4))
    X[:, :3] = np.round(X[:, :3], 2)  # register quantisation
    X[:, 3] = np.round(X[:, 3])
    return X


def chunked(det, s, sizes):
    parts, i = [], 0
    for size in sizes:
        parts.append(det.update(s.slice(i, i + size)))
        i += size
    parts.append(det.update(s.slice(i, len(s))))
    return Decisions(*(np.concatenate([getattr(p, f) for p in parts])
                       for f in ("hit", "signal", "score")))


def same(a: Decisions, b: Decisions):
    assert np.array_equal(a.hit, b.hit)
    assert np.array_equal(a.signal, b.signal)
    assert np.allclose(a.score, b.score, equal_nan=True)


# ---- rules -------------------------------------------------------------------------------

def test_null_is_flagged_immediately_on_the_right_signal():
    X = noisy(10)
    X[4, 2] = np.nan
    d = Rules([100] * 4).update(series(X))
    assert d.hit.tolist() == [0, 0, 0, 0, 1, 0, 0, 0, 0, 0]
    assert d.signal[4] == SIGNALS.index("current_a")


def test_flatline_fires_at_the_calibrated_run_length():
    X = noisy(40)
    X[10:30, 1] = 2.0  # vibration stuck for 20 samples
    d = Rules([100, 8, 100, 100]).update(series(X))
    first = int(np.argmax(d.hit))
    assert first == 10 + 8 - 1           # the 8th identical value
    assert d.hit[first:30].all() and not d.hit[30:].any()
    assert set(d.signal[d.hit == 1]) == {1}


def test_calibration_exceeds_every_healthy_run():
    healthy = series(noisy(5000, seed=1))
    lens = calibrate_flatline(healthy)
    assert all(L > r for L, r in zip(lens, longest_runs(healthy.X)))
    assert not Rules(lens).update(healthy).hit.any()


def test_rules_are_chunk_invariant():
    X = noisy(300)
    X[50:80, 3] = 2950.0
    X[120, 0] = np.nan
    s = series(X)
    same(Rules([6] * 4).update(s), chunked(Rules([6] * 4), s, [1, 7, 50, 3, 100]))


# ---- EWMA --------------------------------------------------------------------------------

def test_ewma_warms_up_then_detects_a_step():
    X = noisy(400)
    X[300:, 0] += 5.0  # +5 C, about 100 standard deviations
    d = Ewma(half_life_s=60, z_max=6, warmup=200).update(series(X))
    assert (d.hit[:200] == -1).all()
    assert not d.hit[200:300].any()
    assert d.hit[300:].all() and (d.signal[300:] == 0).all()


def test_ewma_freezes_its_baseline_during_an_anomaly():
    X = noisy(2000)
    X[400:, 0] += 5.0  # a long fault: an unfrozen EWMA (60 s half-life) would absorb it
    d = Ewma(half_life_s=60, z_max=6, warmup=200, rebaseline_after=10_000).update(series(X))
    assert d.hit[400:].all()


def test_ewma_rebaselines_after_a_long_shift():
    X = noisy(1500)
    X[400:, 0] += 5.0
    d = Ewma(half_life_s=60, z_max=6, warmup=200, rebaseline_after=200,
             holdoff_s=0).update(series(X))
    assert d.hit[400:600].all() and not d.hit[1200:].any()


def learned_sd_after_recovery_tails(holdoff_s):
    # Repeated faults whose effect decays slowly after the alarm (like temperature after an
    # overheat): a 10 sd jump that relaxes exponentially (tau 150 samples).
    X = noisy(30_000)
    for start in range(3000, 28_000, 2400):
        X[start:start + 1200, 0] += 0.5 * np.exp(-np.arange(1200) / 150)
    det = Ewma(half_life_s=900, z_max=5, warmup=1000, holdoff_s=holdoff_s)
    det.update(series(X))
    return math.sqrt(det._v[0])


def test_ewma_holdoff_stops_variance_creep_from_recovery_tails():
    true_sd = 0.05
    assert learned_sd_after_recovery_tails(0) > 1.25 * true_sd     # the failure mode exists
    assert learned_sd_after_recovery_tails(600) < 1.15 * true_sd   # and the holdoff fixes it


def test_ewma_is_chunk_invariant():
    X = noisy(800)
    X[500:520, 1] *= 3
    X[600, 2] = np.nan
    s = series(X)
    same(Ewma(60, 5, warmup=100).update(s), chunked(Ewma(60, 5, warmup=100), s, [3, 97, 1, 250]))


BASELINE = ([50.0, 2.0, 15.0, 2950.0], [0.05**2, 0.08**2, 0.1**2, 0.8**2])


def test_ewma_with_a_commissioning_baseline_decides_from_the_first_sample():
    X = noisy(400)
    X[20:, 0] += 5.0
    d = Ewma(half_life_s=60, z_max=6, baseline=BASELINE).update(series(X))
    assert not d.hit[:20].any() and d.hit[20:].all()


def test_a_dead_sensor_does_not_hide_a_fault_on_another_signal():
    X = noisy(400)
    X[50:, 3] = np.nan  # speed sensor dead
    X[300:, 0] += 5.0
    d = Ewma(half_life_s=60, z_max=6, baseline=BASELINE).update(series(X))
    assert not d.hit[:300].any()
    assert d.hit[300:].all() and (d.signal[300:] == 0).all()
    assert (Ewma(60, 6, baseline=BASELINE).update(series(X * np.nan)).hit == -1).all()


# ---- vibration limit ---------------------------------------------------------------------

def test_wear_too_slow_for_the_ewma_trips_the_limit():
    X = noisy(80_000)
    X[:, 1] *= np.linspace(1, 3, len(X))  # 2 mm/s rising to 6 over 11 h
    s = series(X)
    assert not (Ewma(1800, 6, baseline=BASELINE).update(s).hit == 1).any()
    d = VibrationLimit(healthy_mean=2.0).update(s)
    first = int(np.argmax(d.hit == 1))
    assert X[first - LIMIT_WINDOW:first, 1].mean() == pytest.approx(4.0, abs=0.05)
    assert (d.hit[first + 2000:] == 1).all()


def test_limit_ignores_spikes_and_is_capped_at_zone_d():
    X = noisy(600)
    X[300, 1] = 40.0
    X[400:410, 1] = np.nan
    s = series(X)
    assert not (VibrationLimit(2.0).update(s).hit == 1).any()
    assert VibrationLimit(healthy_mean=2.5).limit == 4.5
    same(VibrationLimit(2.0).update(s), chunked(VibrationLimit(2.0), s, [1, 130, 7]))


# ---- Isolation Forest --------------------------------------------------------------------

def test_rolling_mean_matches_a_loop_and_propagates_nan():
    X = np.arange(30, dtype=float).reshape(15, 2)
    X[7, 1] = np.nan
    R = rolling_mean(X, 4)
    assert np.isnan(R[:3]).all()
    assert R[3, 0] == pytest.approx(X[0:4, 0].mean())
    assert np.isnan(R[7:11, 1]).all() and not np.isnan(R[11, 1])


@pytest.fixture(scope="module")
def model():
    return IForestModel.train(series(noisy(4000, seed=2)), n_estimators=50)


def test_iforest_scores_saturate_beyond_the_training_range(model):
    """The documented limitation (docs/design/detection.md): a point beyond the edge of the
    training data is isolated no faster than the most extreme training point, so doubling
    one signal does not score above the training maximum. The blame still lands right."""
    X = noisy(200, seed=3)
    X[100:150, 1] = 4.0  # vibration doubled, far outside the training range
    d = IForestDetector(model, 1.0).update(series(X))
    assert (d.hit[:WINDOW - 1] == -1).all()
    assert d.score[110:150].max() <= model.train_score_max + 1e-9
    assert d.score[110:150].min() > np.median(d.score[WINDOW:95])  # it is ranked unusual
    assert (d.signal[110:150] == 1).all()


def test_iforest_is_chunk_invariant(model):
    X = noisy(300, seed=4)
    X[200, 2] = np.nan
    s = series(X)
    same(IForestDetector(model, 1.0).update(s),
         chunked(IForestDetector(model, 1.0), s, [2, 5, 90, 1]))


# ---- events ------------------------------------------------------------------------------

def dec(hits):
    hits = np.array(hits, dtype=np.int8)
    return Decisions(hits, np.where(hits == 1, 1, -1).astype(np.int8),
                     np.where(hits == 1, 7.0, 0.0))


def test_debounce_needs_k_in_a_row_and_skips_no_decision():
    s = series(np.zeros((8, 4)))
    assert run_offline("m", "d", s, dec([1, 1, 0, 1, 1, 0, 0, 0]), k=3) == []
    alarms = run_offline("m", "d", s, dec([0, 1, -1, 1, 1, 0, 0, 0]), k=3)
    assert len(alarms) == 1
    a = alarms[0]
    assert (a.start_ts, a.raise_ts, a.end_ts, a.signal) == (DT, 4 * DT, 4 * DT, SIGNALS[1])


def test_hold_merges_flicker_and_clear_splits_alarms():
    hits = [1, 1, 1, 0, 0, 1, 1, 1] + [0] * 70 + [1, 1, 1]  # gap of 70 samples = 35 s
    s = series(np.zeros((len(hits), 4)))
    alarms = run_offline("m", "d", s, dec(hits), k=3, clear_s=30)
    assert len(alarms) == 2
    assert alarms[0].end_ts == 7 * DT


def test_event_builder_is_chunk_invariant_and_reports_raise_and_close():
    hits = ([0] * 5 + [1] * 10 + [0] * 80) * 3
    s = series(np.zeros((len(hits), 4)))
    d = dec(hits)
    whole = run_offline("m", "d", s, d)
    b = EventBuilder("m", "d")
    raised, closed = [], []
    for i in range(0, len(hits), 13):
        r, c = b.update(s.slice(i, i + 13), Decisions(d.hit[i:i + 13], d.signal[i:i + 13],
                                                       d.score[i:i + 13]))
        raised += r
        closed += c
    assert [(a.start_ts, a.raise_ts, a.end_ts) for a in raised] == \
           [(a.start_ts, a.raise_ts, a.end_ts) for a in whole]
    assert len(closed) == 3  # each closed 30 s after its last hit


def test_alarms_are_per_signal_within_a_detector():
    # signal 1 anomalous, then signal 2 while signal 1's alarm is still held open
    s = series(np.zeros((12, 4)))
    hits = np.array([1, 1, 1, 0, 1, 1, 1, 0, 0, 0, 0, 0], dtype=np.int8)
    sig = np.array([1, 1, 1, -1, 2, 2, 2, -1, -1, -1, -1, -1], dtype=np.int8)
    alarms = run_offline("m", "rules", s, Decisions(hits, sig, np.ones(12)), k=3)
    assert [(a.signal, a.raise_ts) for a in alarms] == [(SIGNALS[1], 2 * DT),
                                                       (SIGNALS[2], 6 * DT)]


# ---- scoring -----------------------------------------------------------------------------

def test_scoring_definitions():
    H = 3_600_000
    spans = {"m": (0, 24 * H)}
    faults = [
        Fault("m", "overheat", "temperature_c", 2 * H, 2 * H + 300_000),
        Fault("m", "stuck_value", "speed_rpm", 5 * H, 5 * H + 60_000),
        Fault("m", "overheat", "temperature_c", 8 * H, 8 * H + 300_000),   # missed
    ]
    alarms = [
        Alarm("m", "x", "temperature_c", 2 * H + 50_000, 2 * H + 60_000, 2 * H + 400_000, 1),
        Alarm("m", "x", "current_a", 2 * H + 500_000, 2 * H + 510_000, 2 * H + 600_000, 1),
        Alarm("m", "x", "temperature_c", 5 * H + 1_000, 5 * H + 6_000, 5 * H + 61_000, 1),
        Alarm("m", "x", "vibration_mm_s", 12 * H, 12 * H + 1_000, 12 * H + 5_000, 1),
    ]
    r = score(alarms, faults, spans, {"m": 0}, {("m", "overheat"): 600.0})
    # the second alarm (raised 510 s after an overheat start, 210 s after its end) lies in the
    # 600 s after-effect window, so it is explained; the 12 h alarm is false
    assert (r["true_alarms"], r["false_alarms"]) == (3, 1)
    assert r["precision"] == pytest.approx(0.75)
    assert r["by_type"]["overheat"] == pytest.approx({
        "faults": 2, "detected": 1, "recall": 0.5, "ttd_median_s": 60.0, "ttd_p90_s": 60.0,
        "progress_median": 0.2, "signal_correct": 1.0})
    assert r["by_type"]["stuck_value"]["ttd_median_s"] == 6.0
    assert r["by_type"]["stuck_value"]["signal_correct"] == 0.0
    healthy_days = (24 * H - 2 * 900_000 - 60_000) / 86_400_000
    assert r["false_alarms_per_machine_day"] == pytest.approx(1 / healthy_days)
    assert r["chatter"] == pytest.approx(3 / 2)


def test_scoring_ignores_warmup():
    faults = [Fault("m", "overheat", "temperature_c", 1000, 5000)]
    alarms = [Alarm("m", "x", "temperature_c", 1000, 2000, 3000, 1)]
    r = score(alarms, faults, {"m": (0, 100_000)}, {"m": 10_000}, {})
    assert r["alarms"] == 0 and r["by_type"] == {}
    assert not math.isnan(r["precision"])
