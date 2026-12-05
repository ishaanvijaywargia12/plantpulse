# Design note: anomaly detection (M4)

## Job

Raise an alarm when a machine develops a fault, fast enough to act on, without crying wolf.
Prove it with numbers against the simulator's ground truth, never against our own guesses.

```
TimescaleDB telemetry ──(every 2 s, by ingested_at)──► detect service
                                                         per machine:  rules ─┐
                                                                       EWMA ──┴─► EventBuilder ──► anomalies table ──► Grafana
offline: plantsim models ──► 24 h healthy (train) │ 72 h faulty (validation) │ 168 h faulty (test) ──► same detectors ──► scoring
```

## Three detectors, three jobs

| Detector | Catches | How |
|---|---|---|
| `rules` | sensor faults | NULL (0xFFFF) → bad quality, at once; the same value N times in a row → flatline |
| `ewma` | physical faults | per-signal EWMA mean and variance, alarm when \|z\| > 6 |
| `iforest` | (evaluated, not deployed) | Isolation Forest on 5 s rolling means of the four signals |

**Sensor faults need rules, not statistics.** A stuck sensor reports a perfectly normal
number; only the missing noise gives it away. The flatline run length is calibrated on the
healthy data (2× the longest healthy run, per machine and signal), because quantisation makes
healthy repeats common: speed is whole rpm, so it legitimately repeats up to 15 times. A
hand-picked "5 identical values" would have fired all day.

**The EWMA baseline**, with the decisions that turned out to matter:
- *Warm-up with plain statistics.* An EWMA variance that starts at 0 makes early z-scores
  huge. The first 10 minutes seed the mean and variance and make no decisions.
- *Freeze while anomalous.* Otherwise a slow fault (bearing wear grows over minutes) is
  absorbed into "normal".
- *Hold off after an alarm.* Found by evaluation, not foreseen. After an overheat ends,
  temperature relaxes for minutes. Those samples sit under the threshold, so they were
  learned as normal, and the variance crept up. With faults every ~30 min and a 30 min
  half-life it never came back down: on motor-01 (the slowest thermal time constant) a
  +20 °C overheat scored only z 3–4.7 and was missed. The baseline now does not learn for
  900 s (3 time constants) after the last anomalous sample. Clipping deviations
  (Huber-style) was tried first and did not help, because the inflation comes from many
  1–3 σ samples, not a few large ones. A unit test reproduces both the failure and the fix.
- *Re-baseline safeguard.* After 30 min of continuous anomaly the baseline re-learns, so a
  real permanent change of operating point cannot hold an alarm on forever.

**Why Isolation Forest lost.** It is unsupervised and multivariate, so in principle it could
learn "high vibration *for this load*". In practice:
1. *Scores saturate at the edge of the training data.* Each split threshold is drawn inside
   the range of the data at that node, so a point beyond the edge follows the same branches
   as the most extreme healthy point and is isolated no faster. A bearing at 3–4× normal
   vibration scored *below* the healthy maximum. The unit test
   `test_iforest_scores_saturate_beyond_the_training_range` pins this down.
2. *One bad signal out of four is diluted.* Splits on the three normal signals behave
   normally, so the average path stays long.

The only way to catch faults was a threshold below the healthy maximum, which costs about
48 false alarms per machine-day. The univariate EWMA, which scores distance with no upper
bound, does far better on these faults. A multivariate method that does not saturate
(Mahalanobis distance on load-conditioned residuals, or an autoencoder's reconstruction
error) is the obvious next step if load-dependent faults are added to the simulator.

## Alarms (`events.py`)

- **Debounce:** raised after 3 anomalous samples in a row (1.5 s at 2 Hz).
- **Hold:** an alarm stays open until 30 s with no anomalous sample, so a fault flickering
  around the threshold is one alarm, not twenty.
- **Per signal, per detector.** "motor-01 current: bad sensor" and "motor-01 temperature:
  high" are separate alarms, as on a real alarm list. The first version merged alarms across
  detectors, which folded a new bad-sensor alarm into an open temperature alarm and lost it.
  The combination is now a plain union.

## Evaluation protocol (`evaluate.py`, `scoring.py`)

- **Data:** `plantsim.offline` drives the *same* `Plant.step()` as the live simulator,
  faster than real time (about 0.3 s per simulated hour), sampled at the collector's 2 Hz
  and passed through the register encoding (same quantisation, NULL for bad sensors).
  Modbus, MQTT and the database are skipped; the live check covers them.
- **Splits:** train 24 h healthy (seed 11); validation 72 h with faults (seed 22); test 168 h
  with faults (seed 44). Faults arrive per machine as a Poisson process (mean 30 min idle).
- **Labels are used only for choosing thresholds (validation) and scoring (test).** Training
  uses healthy data only, as a plant would after commissioning.
- **The first test split (seed 33) was retired.** It was used to diagnose the two problems
  above, so it was no longer unseen; its report is kept in `results/m4/dev-seed33/`.
- **Event-level scoring:**
  - A fault is detected if an alarm on its machine is raised during the fault.
    Time-to-detect = raise − fault start.
  - An alarm is a true positive if it was raised inside some fault's effect window. The
    window is the fault plus an after-effect tail: 3 thermal time constants for physical
    faults, 10 s for sensor faults.
  - False alarms are reported per machine-day of healthy time.

## Live service (`service.py`)

- **Reads by `ingested_at`, not sample time.** Rows replayed from the collector's disk buffer
  after an outage carry old sample times but new ingest times. A cursor on `time` would skip
  them. It reads up to 2 s before now, so a row whose transaction commits late is not missed.
- **Warm-up replay.** At start it replays the last ~11 min without writing alarms, so a
  restart does not cause a burst of alarms. It closes alarms a previous run left open.
- **Writes one row per alarm.** It upserts each alarm into `anomalies` (role `detect`:
  read telemetry, write anomalies). A failed write is retried, not dropped, because the
  detector state has already moved on.
- **Grafana** draws alarms as annotations on every plant chart and lists them in a table.

**What the remaining misses are.** All 16 overheats the deployed detectors "missed" on the
test week started while a temperature alarm from the previous fault's recovery tail was
still open on that machine. The operator was already alarmed on that signal, but the strict
rule (raised *during* the fault) counts it as missed. The rule was fixed before scoring and
is kept as is.

## Known limits

- **Simulated data is kinder than a real plant.** The noise is Gaussian, the load
  profiles are simple, and there are no maintenance stops or sensor recalibrations. Zero
  false alarms in a simulated week does not mean zero in a real one.
- **Early bearing wear is caught late.** Detection comes at about a third of the way into the
  fault, around 1.3× normal vibration (the simulator's own formula at that progress). Real
  condition monitoring would use spectra (bearing defect frequencies), which a PLC's RMS
  value cannot show.
- **Thresholds are per plant, not per machine.** One z threshold serves all machines.
