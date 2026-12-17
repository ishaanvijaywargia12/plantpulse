# Design note: anomaly detection (M4)

## Job

Raise an alarm when a machine develops a fault, fast enough to act on, without crying wolf.
Prove it with numbers against the simulator's ground truth, never against our own guesses.

```
TimescaleDB telemetry ──(every 2 s, by ingested_at)──► detect service
                                                         per machine:  rules ─┐
                                                                       limit ─┤
                                                                       EWMA ──┴─► EventBuilder ──► anomalies table ──► Grafana
offline: plantsim models ──► 24 h healthy (train) │ 72 h faulty (validation) │ 168 h faulty (test) ──► same detectors ──► scoring
```

## Four detectors, four jobs

| Detector | Catches | How |
|---|---|---|
| `rules` | sensor faults | NULL (0xFFFF) → bad quality, at once; the same value N times in a row → flatline |
| `ewma` | physical faults | per-signal EWMA mean and variance, alarm when \|z\| > 6 |
| `limit` | slow bearing wear | 60 s mean vibration above twice the healthy level, or 4.5 mm/s (ISO 10816 zone D) |
| `iforest` | (evaluated, not deployed) | Isolation Forest on 5 s rolling means of the four signals |

**Sensor faults need rules, not statistics.** A stuck sensor reports a perfectly normal
number; only the missing noise gives it away. The flatline run length is calibrated on the
healthy data (2× the longest healthy run, per machine and signal), because quantisation makes
healthy repeats common: speed is whole rpm, so it legitimately repeats up to 15 times. A
hand-picked "5 identical values" would have fired all day.

**The EWMA baseline**, with the decisions that turned out to matter:
- *Start from the commissioning baseline.* An EWMA variance that starts at 0 makes early
  z-scores huge. The first version spent its first 10 minutes averaging and made no decisions, so
  a fault injected right after `make up` went unseen. It now starts from the mean and variance
  of the 24 healthy training hours. After a lasting change to a machine, retrain.
- *Score each signal on its own.* The first version skipped a whole row if any signal was NULL,
  so one dead sensor hid every physical fault on that machine.
- *Freeze while anomalous.* Otherwise the fault is absorbed into "normal".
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

**The limit, because the EWMA cannot see slow wear.** The EWMA compares with the last half hour.
Wear spread over half an hour or more is learned as it grows, never reaches z > 6, and so never
freezes the baseline. The simulator's random faults last 3–7 minutes, which is why 100% recall on
them hid this. The limit compares with two levels that do not move: twice the machine's healthy
vibration, as the vibration guide advises, and ISO 10816-3 zone D. It is vibration only, because
ISO gives that signal an absolute scale. A slow rise in temperature would still be missed.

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
  with faults (seed 55). Faults arrive per machine as a Poisson process (mean 30 min idle).
- **Labels are used only for choosing thresholds (validation) and scoring (test).** Training
  uses healthy data only, as a plant would after commissioning.
- **Two earlier test splits (seeds 33 and 44) were retired.** The detectors were changed after
  each was scored, so they were no longer unseen; their reports are in `results/m4/dev-seed33/`
  and `dev-seed44/`.
- **Slow wear is scored separately:** 45 bearing faults that take 0.5 to 24 h to reach 4×
  vibration, because the random faults are all over within 7 minutes.
- **The copilot's scenarios still use the M4 detectors** (no baseline, no limit), so its saved
  results stay reproducible.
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
- **Replay at start.** It replays the last ~11 min without writing alarms, so a
  restart does not cause a burst of alarms. It closes alarms a previous run left open.
- **Writes one row per alarm.** It upserts each alarm into `anomalies` (role `detect`:
  read telemetry, write anomalies). A failed write is retried, not dropped, because the
  detector state has already moved on.
- **Grafana** draws alarms as annotations on every plant chart and lists them in a table.

**What the remaining misses are.** The deployed detectors "missed" 10 overheats and 1 stuck
value on the test week. Each started while an alarm from the previous fault was still open on
the same signal of that machine. The operator was already alarmed on that signal, but the strict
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
