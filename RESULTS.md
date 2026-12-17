# Measured results

Milestones appear in the order they were built. The 2026-12-17 section has the current numbers for the
collector and the detectors.

Only numbers that were actually measured. Each entry gives the date, the setup and the command.
Host: Apple M5 Pro, 24 GB RAM, Docker Desktop 29.5.3 (linux/arm64 VM, 15 vCPU, 7.7 GiB).

## M1 — 2026-12-05

### Unit tests
- Simulator: 13 pytest tests pass (`make test-sim`).
- Collector: 25 GoogleTest tests pass under **ASan+UBSan** and under **TSan** (`make test-collector`).

### End-to-end, default poll rate (500 ms, 3 devices), 30 s window (`make probe`)
| Metric | Value |
|--------|-------|
| Messages | 181 (6.03 msgs/s; expected 6/s) |
| Sequence gaps | 0 on all 3 machines |
| Schema errors | 0 |
| Latency, PLC sample → probe receive | p50 36 ms, p99 42 ms |
| of which collector → probe (MQTT hop) | p50 1 ms, p99 5 ms |
| Injected `sensor_dropout` (motor-01 current_a, 10 s) | exactly 20 `null` values (10 s × 2 Hz), 0 elsewhere |

Most of the sample → receive latency is data age, not processing. The simulator updates every
100 ms, and at this poll rate the two schedules happened to be phase-locked about 35 ms apart.

### End-to-end, fast polling (10 ms, 3 devices), 30 s window (`POLL_INTERVAL_MS=10`)
| Metric | Value |
|--------|-------|
| Messages | 9001 (**300.03 msgs/s** = 3 devices × 100 Hz, the scheduled rate) |
| Sequence gaps / overruns / queue drops / publish failures | 0 / 0 / 0 / 0 |
| Latency, PLC sample → probe receive | p50 49 ms, p99 100 ms (bounded by the simulator's 100 ms tick) |
| MQTT hop (collector → probe) | p50 0 ms, p99 1 ms, max 10 ms |
| Collector container | 3.6% CPU, 2.9 MiB memory (`docker stats` snapshot) |

This shows the collector keeps up with the schedule. It is **not** a saturation benchmark:
300 msgs/s is the most 3 devices at 100 Hz can produce. The M2 benchmark will scale the
device count until the collector itself saturates.

### Failure behaviour (observed in logs, M1 code: no disk buffer yet)
| Scenario | Observed |
|----------|----------|
| Broker stopped ~10 s under load | `connection lost` logged; reconnected ~4 s after the broker returned (1→2→4→8 s back-off); 87 readings dropped and counted as `publish_failed` (expected until M2's disk buffer) |
| Collector started before the broker | Initial DNS lookup failed; libmosquitto kept retrying; connected within 4 s of the broker starting |
| Simulator (PLC) stopped ~8 s | Each device logged one warning, backed off 100 ms → 3.2 s, and logged "recovered after 6 failed polls" on return |
| SIGTERM | Clean shutdown: poller stopped, queue drained, final counters logged |

## M2 — 2026-12-05

### Unit tests
- Collector: **42** GoogleTest tests pass under ASan+UBSan and under TSan (adds disk buffer,
  forwarder, histogram and device-cap tests). Simulator: 13 pytest tests.

### Broker outage, store-and-forward (`make outage`, `make outage-restart`)
Setup: 3 devices polled every 100 ms (30 msgs/s). The probe subscribes with a persistent
session for 80 s. Mosquitto is stopped for 30 s, then started again. Raw output:
`results/outage-*/`.

| Metric | Broker down 30 s | Broker down 30 s, **collector restarted mid-outage** |
|--------|------------------|------------------------------------------------------|
| Messages received by probe | 2402 | 2326 (~2.5 s of polling missed while the collector restarted) |
| **Sequence gaps (lost messages)** | **0** | **0** (in each of the 2 collector runs) |
| Run boundaries (first run's last reading seen; second run starts at seq 0) | n/a | ok: 1107 readings produced, 1107 received |
| Duplicates | 1 (QoS 1 resend after reconnect; at-least-once as designed) | 0 |
| Disk backlog peak | 1044 messages | 984 messages (459 recovered from disk by the new process) |
| Broker up → collector reconnected | 5.0 s (reconnect back-off cap 5 s) | 5.0 s |
| Reconnected → backlog fully drained | within one 0.5 s metrics sample | within one 0.5 s sample |

On-disk cost: 147,131 bytes for 459 records, **≈321 bytes per buffered message**, so the
256 MiB default cap holds about 800k messages (≈7.4 h at 30 msgs/s).

### Throughput (`make bench`)
Setup: libmodbus bench PLC (C++, `collector/tools/bench_plc.cpp`) → collector → Mosquitto
QoS 1, in Docker on the host above. Every device is polled every 10 ms (the collector's
minimum), so offered load = devices × 100/s. Rates come from the collector's own Prometheus
counters over a 30 s window. **acked/s** counts messages the broker acknowledged (PUBACK).
Raw output: `results/bench-sweep-final.csv`.

| Devices | Workers | max_inflight | Offered/s | **Acked/s** | Skipped ticks/s | Collector CPU | Broker CPU | Dropped |
|--------:|--------:|-------------:|----------:|------------:|----------------:|--------------:|-----------:|--------:|
| 50 | 4 | 200 | 5,000 | 4,998 | 0 | 45% | 11% | 0 |
| 100 | 4 | 200 | 10,000 | 10,000 | 0 | 82% | 16% | 0 |
| 200 | 4 | 200 | 20,000 | 19,990 | 0 | 114% | 20% | 0 |
| 400 | 4 | 200 | 40,000 | 39,984 | 11 | 199% | 34% | 0 |
| 800 | 4 | 200 | 80,000 | 60,426 | 19,579 | 302% | 52% | 0 |
| 400 | 16 | 200 | 40,000 | 39,940 | 61 | 188% | 21% | 0 |
| **800** | **16** | **200** | **80,000** | **79,921** | 71 | **322%** | 37% | **0** |
| 800 | 16 | 20 | 80,000 | 32,954 | 25 | 306% | 16% | 883,397 |

What the numbers show:
- **16 workers carried the full 80k msgs/s offered with zero loss**, using about 3.2 cores.
  80k/s is the ceiling of this benchmark setup (800 devices × 100 Hz; see the next point),
  not a measured collector saturation point.
- **With 4 workers, polling saturates at about 60k polls/s.** The scheduler then skips ticks
  (counted as overruns) instead of queueing them, so data gets coarser but nothing builds up
  or gets lost. Adding workers removes the limit.
- **libmosquitto's default of 20 in-flight QoS 1 messages was the first bottleneck**: about
  33k msgs/s, roughly 20 ÷ round-trip time. The excess spilled to disk until the 256 MiB cap
  evicted the oldest data (883k messages). Raising it to 200 removed the limit; 1000 measured
  the same (`results/bench-max-inflight.csv`: 79,990/s at 200, 79,986/s at 1000). The default
  is now 200.
- **Per-process device limit: libmodbus uses `select()`**, which aborts the process on a
  file descriptor ≥ 1024. The first sweep crashed the bench PLC at 800 devices (2 fds per
  device; `results/bench-fdsetsize-crash-partial.csv`). The collector (1 fd per device) now
  refuses configs with more than 900 devices, and the bench splits devices over two PLC
  processes.
- Poll round-trip p50 and p99 both fall in the lowest histogram bucket (≤ 0.5 ms) in every
  case, so finer buckets are needed to resolve them.

## M3 — 2026-12-05

Same machine as M1/M2 (Docker Desktop on macOS). Stack: Mosquitto → ingest (Python) →
TimescaleDB 2.32.2 (OSS) → Grafana 13.3.2.

### Tests
- `make test-ingest`: 16 passed, 1 skipped (the DB integration test, which needs a database).
- `make test-ingest-db`: the integration test against the running TimescaleDB passed (batch
  insert, `NULL` for bad-quality signals, re-inserting the same batch adds 0 rows).

### Sample → DB latency (`scripts/latency_report.sh`)
Plant rate: 3 machines polled every 500 ms (6 msgs/s), 1,080 rows per 3-minute window.
Columns are p50 / p99 in ms. "Sample" is the PLC timestamp in the registers, "collector" is
when the Modbus response arrived, and "in DB" is `clock_timestamp()` at insert. Raw outputs
are in `results/latency/`.

| Broker `TCP_NODELAY` | Batch wait | PLC sample → row in DB | collector → row in DB | Ingest flushes/s |
|---|---|---|---|---|
| off (Mosquitto default) | 200 ms | 214.5 / 229.3 | 208.2 / 218.0 | – |
| off | 50 ms | 65.3 / 74.2 | 58.2 / 65.2 | – |
| off | 20 ms | 57.9 / 72.6 | 51.2 / 63.3 | 3.98 |
| **on** | 50 ms | 65.0 / 73.4 | 58.0 / 64.6 | – |
| **on (shipped)** | **20 ms (shipped)** | **34.1 / 43.8** | **27.0 / 34.9** | 2.00 |

- PLC sample → collector was 6–7 ms p50 in all five runs. It is data age: the phase between
  the simulator's 100 ms tick and the poll schedule, fixed for one collector run. After a later
  collector restart (`make m3`, 45 s window) it was 32 ms p50, so sample→DB was 60.9 / 69.8 ms
  while collector→DB stayed 28.1 / 36.3 ms. Collector→DB is therefore the figure that
  reflects the pipeline.
- At plant rate, batches never fill, so latency is the batch timer plus a few ms. Ingest's
  database write takes p50 1.9 ms and p99 6.7 ms (from the `plantingest_flush_seconds`
  histogram, 20 ms run with Nagle on).
- **Nagle's algorithm** explains the 20 ms row with `TCP_NODELAY` off: 4 flushes/s for
  2 poll ticks/s means each tick's 3 messages arrived in two bursts. Ingest acks only after
  commit, so the broker's later small packets waited for a delayed TCP ACK. Turning on
  `set_tcp_nodelay` in Mosquitto cut collector→DB p50 from 51 to 27 ms. The MQTT hop alone
  (collector → a probe that acks at once) measured p50 1 ms, p99 2 ms in the same session.
  See `docs/design/pipeline.md`.

### Ingest outage (`make ingest-outage`)
The collector polled every 10 ms (300 msgs/s offered). Ingest was stopped for 120 s while the
broker queued for its persistent session, then restarted. Output is in
`results/ingest-outage-20261205-231631/`.

| Metric | Value |
|--------|-------|
| Collector readings (`polls_ok`, from its shutdown log) | 40,008 |
| Rows in TimescaleDB for that collector run | 40,008 |
| Sequence gaps / every machine starts at seq 0 | 0 / yes |
| Duplicates skipped by `ON CONFLICT` | 0 |
| Backlog written after restart | 36,765 rows in 2.26 s |
| Catch-up rate | ≥ 16,275 rows/s (lower bound: the 2.26 s includes `docker compose start` and 0.25 s polling) |

This measures catch-up, not ingest saturation. A dedicated ingest benchmark is not done yet.

### Dashboards
Both provisioned dashboards were rendered in headless Chrome inside the Docker network.
**Plant overview** showed injected faults as they happened: pump-01 overheat (temperature
climbing), motor-01 bearing wear (vibration rising through the ISO 10816 zones) and a
conveyor-01 sensor dropout (gap in the line; 40.3% bad samples in the table). **Pipeline
health** showed 3 devices up and collector-acked equal to ingest-inserted at 6/s.

## M4 — 2026-12-06

### Tests
- `make test-detect`: 18 passed: rules, EWMA, Isolation Forest, alarm events and scoring.
  Every detector and the event builder are also checked to give identical output whether data
  arrives in one piece or in chunks, so offline scores apply to the live service.
- `make test-sim`: 16 passed (adds the offline generator and the runtime fault switch).

### Offline evaluation (`make eval`; `results/m4/report.{md,json}`)
Data comes from the simulator's own models, run faster than real time, sampled at 2 Hz and
quantised like the registers. Faults arrive per machine as a Poisson process (mean 30 min idle).
- Train: 24 h healthy (seed 11).
- Validation: 72 h (seed 22), used to choose thresholds.
- Test: 168 h × 3 machines (seed 44), 904 faults: bearing_wear 239, overheat 222,
  sensor_dropout 214, stuck_value 229.
- Chosen on validation: EWMA half-life 1800 s, z > 6; Isolation Forest factor 0.95 × the
  training maximum. Debounce 3 samples, hold 30 s. The run takes about 3 minutes.

| Detector | Precision | Recall | False alarms / machine-day | Bearing wear: recall · TTD p50 / p90 | Overheat | Sensor dropout | Stuck value |
|---|---|---|---|---|---|---|---|
| rules | 100% | 49.0% | 0 | – | – | 100% · 1.2 / 1.4 s | 100% · 5.8 / 13.7 s |
| EWMA | 100% | 49.2% | 0 | 100% · 107 / 150 s | 92.8% · 25 / 44 s | – | – |
| Isolation Forest | 69.6% | 39.7% | 48.4 | 81.2% · 88 / 248 s | 55.0% · 46 / 141 s | – | 18.8% · 37 / 80 s |
| **rules + EWMA (deployed)** | **100%** | **98.2%** | **0** | **100% · 107 / 150 s** | **92.8% · 25 / 44 s** | **100% · 1.2 / 1.4 s** | **100% · 5.8 / 13.7 s** |
| rules + Isolation Forest | 74.1% | 84.0% | 48.4 | 81.2% | 55.0% | 100% | 100% |

- **Definitions** (`detect/plantdetect/scoring.py`):
  - Detected means an alarm was raised during the fault. TTD is raise time minus fault start.
  - Precision counts an alarm as true if it was raised during a fault or its after-effect
    window: 3 thermal time constants for physical faults, 10 s for sensor faults.
  - False alarms are counted per machine-day of healthy time.
- **The 16 "missed" overheats all started while a temperature alarm from the previous
  fault's recovery tail was still open** on that machine. The operator was already alarmed
  on that signal, but the scoring rule (fixed before scoring) counts it as missed.
- **Bearing wear is caught at a median of 35% of the way into the fault.** By the simulator's
  own formula, that is a vibration multiplier of about 1.30×.
- Blamed signal: correct for 100% of rules and EWMA detections. Isolation Forest blamed the
  right signal for 85% of bearing-wear and 96% of overheat detections.
- **Isolation Forest loses because its scores saturate.** A bearing at 3–4× vibration scored
  below the healthy maximum: a point beyond the training range is isolated no faster than the
  most extreme training point. Catching faults therefore needs a threshold below the healthy
  maximum, which costs about 48 false alarms per machine-day. See `docs/design/detection.md`.
- **Caveat:** simulated noise is Gaussian and load profiles are simple. Zero false alarms in a
  simulated week is not a claim about a real plant.

#### How the numbers changed during development
| Stage | What was found | Effect |
|---|---|---|
| First run | `rolling_mean` used a plain cumulative sum, so one NULL poisoned every later row and Isolation Forest stopped deciding after a machine's first dropout. Caught by a unit test. | IF validation F1 0.06 → 0.71 |
| Test split seed 33 | Combining detectors merged same-signal alarms, losing a bad-sensor alarm inside an open value alarm | rules + EWMA dropouts 98.4% → 100% |
| Test split seed 33 | EWMA variance creep: thermal recovery tails learned as normal; motor-01 overheats (+17–22 °C) scored z 3.1–4.7 (9 genuine misses). In synthetic tests (true sd 0.05), Huber clipping at 3 sd did not help (learned sd 0.084 with and without it). A 900 s learning holdoff after alarms did (repeated recovery tails: 0.068 without, 0.051 with). | overheat recall 89.2% → 92.8%; no genuine misses |

The seed 33 split was used for this diagnosis, so it was retired and the reported numbers come
from a fresh split (seed 44). Its report is kept in `results/m4/dev-seed33/`.

### Live end-to-end check (`make detect-live`; `results/m4-live-20261206-012446/`)
This uses the full pipeline: simulator → Modbus → collector → MQTT → ingest → TimescaleDB →
detect service → `anomalies` table. Alarms were scored against the simulator's ground truth
with the same scoring code as the offline run. Random faults ran for 30 min (mean 300 s idle
per machine), then the run waited for running faults to finish: 37.9 min scored.

| Detector | Faults | Precision | Recall | False alarms | Bearing wear | Overheat | Sensor dropout |
|---|---|---|---|---|---|---|---|
| rules + EWMA (deployed) | 9 | 100% (8 alarms) | 7/9 | 0 | 5/5 · TTD p50 125 s | 1/2 · 9 s | 1/2 · 1.2 s |

- **The sample is small.** Nine faults, and the random draw included no stuck values. The
  check shows the live path produces the offline behaviour; the offline test week is the
  measurement.
- **Both misses had an alarm already open on that signal**, the same case as the offline
  overheat misses:
  - A pump-01 dropout started 7.8 s after the previous one ended, inside the 30 s hold of
    its alarm.
  - A pump-01 overheat started while the temperature alarm from the previous overheat's
    recovery was still open.
- **The Mac slept during the run.** The lid was closed from 02:11:16 to 02:19:12 IST
  (`pmset` log: clamshell sleep, on battery). The Docker VM froze, leaving a 473.9 s gap in
  telemetry on all three machines. The plant's physics paused with it, but the fault
  scheduler's wall clock did not, so the pump's cooling time before the second overheat
  shrank by about 8 minutes.
  - At the fault's start the pump was still about +3.7 °C above baseline, so its alarm was
    still open.
  - The detect service resumed after the gap with no false alarm.
  - The script now prints the largest sample gap, so a future run flags this itself.

## M5 — 2026-12-06

### Tests
- `make test-copilot`: 22 passed. They cover retrieval, the tool summaries and argument
  validation, the fixture's time cut-off, the Ollama adapter, and the agent loop. The loop
  tests use a scripted fake model to cover each stop reason, the citation refusals, tool
  errors and the turn limit.
- `make test-sim`: 17 passed (adds scheduled fault injection).
- The live tools were checked against TimescaleDB as the `copilot` role. A DELETE through
  that connection failed with `ReadOnlySqlTransaction`.

### Retrieval alone (`make retrieval-eval`)
Hand-written BM25 over 29 manual sections, scored on 24 labelled queries. The queries were
written before retrieval was run, and not tuned afterwards.

| hit@1 | hit@4 (what the tool returns) | recall@4 | MRR |
|---|---|---|---|
| 83% | 100% | 96% | 0.91 |

All 4 queries where the top hit was wrong are paraphrases, for example "running hot"
against a section titled "Overheating": the known weakness of lexical search. The relevant
section was still in the top 4.

### Copilot on labelled scenarios (`make copilot-eval-local`; `results/m5-*/`)
**Setup:**
- **Model:** qwen3:8b (4-bit, Apache-2.0) in the native Ollama app on this Mac (M5 Pro,
  GPU). It costs $0, and no data leaves the machine.
- **Scenarios:** each is 50 simulated minutes of the whole plant, with one injected fault or
  none. The deployed M4 detectors produce the alarms, and the model sees nothing after
  "now". Each split has 42 scenarios:
  - 12 **alarm**: asked 60 s after an alarm, naming detector and signal;
  - 12 **vague**: "something is up with X";
  - 12 **early**: a physical fault has started but no alarm yet, with a neutral question;
  - 6 **healthy**: the same neutral question, no fault.
- **Grading:** root cause and affected signal are enums graded by code, with no LLM judge.
  Citations count as valid when the answer cites at least one section and every cited
  section was retrieved in that run.

**Held-out test split (seeds 201/202), scored once with frozen code:**

| | Root cause | Alarm | Vague | Early | Healthy | Signal | Citations valid (first try) | Cites an expected section |
|---|---|---|---|---|---|---|---|---|
| Lookup table, no LLM (`baseline.py`) | 71% (30/42) | 12/12 | 12/12 | 0/12 | 6/6 | 71% | – | – |
| **Copilot, qwen3:8b** | **67% (28/42)** | **11/12** | **11/12** | **0/12** | **6/6** | 71% | 98% (90%) | 64% |

- **Per run:** 3.2 tool calls and 3.9 model calls on average, 72 s median (120 s p90).
  The largest prompt was 3368 tokens, against a 16k context.
- **The copilot does not beat the lookup table on root cause.** Once a detector has
  alarmed, the alarm already names the fault: the table gets 24/24 and the copilot 22/24.
  The two misses:
  - a stuck sensor labelled `sensor_dropout`;
  - an overheat labelled `sensor_dropout`.
- **What the copilot adds is the rest of the answer.** It explains the evidence, gives
  actions from the manual, and cites the sections it used: 98% of answers cited only
  retrieved sections, 90% on the first try. The table gives a label and nothing else.
- **Neither catches a fault before the detectors do (early 0/12).** These faults are 15–70 s
  old and below the alarm threshold: vibration about 1.1× normal, or temperature 1–2 °C up.
  That is the size of a healthy machine's wander, and the model called them all
  `no_fault`. It never called a healthy machine faulty (6/6).
- **Failure modes seen:**
  - **Tool call written as text:** 1 test run, 3 dev runs. The model wrote the
    `submit_diagnosis` call as text instead of a tool call. The loop does not parse prose,
    so these score as `no_diagnosis`.
  - **Misquoted maintenance log:** in 1 dev run the summary claimed a regrease on a date
    when the log records a coupling-insert replacement. Grounding checks the citations, not
    every sentence.
- **Not measured:**
  - whether the recommended actions are good;
  - a stronger model: the Claude path (`make copilot-eval`) is built but not run, to keep
    M5 free;
  - real plant data.

#### Development on the dev split (seeds 101/102), before the test split was generated
| Run | Change | Root cause | Alarm | Vague | Early | Healthy |
|---|---|---|---|---|---|---|
| Lookup table | – | 71% | 12/12 | 12/12 | 0/12 | 6/6 |
| v1 | first run | 57% | 7/12 | 11/12 | 0/12 | 6/6 |
| v2 | `get_alarms` gives the alarm's reason (bad quality / frozen for N samples / z) | 57% | 9/12 | 10/12 | 0/12 | 5/6 |
| v3 | each root-cause enum value is defined in the tool schema | 62% | 9/12 | 10/12 | 2/12 | 5/6 |

Why each change was made:
- **v1 → v2:** in v1 the model compared stuck readings with the normal range and called
  them healthy. With alarm reasons it read them as frozen, but labelled them
  `sensor_dropout`, because the bare enum name read as "any sensor fault".
- **v2 → v3:** v3 defined the enum values, which fixed part of that.

Both changes are generic tool-design fixes: what an alarm list shows, and what a label
means. Nothing was tuned to individual scenarios. The test split was generated and scored
only after v3 was frozen.

## Crash safety, slow wear and bad messages — 2026-12-17

A review of the finished system found gaps its own tests had missed. Each is fixed and measured here.

### Collector killed under load (`make crash`; `results/crash/`)
50 devices at 10 ms (5,000 readings/s). *Stopped*: broker stopped, collector restarted, broker started.
*Frozen*: broker paused, collector killed with SIGKILL, broker resumed.

| Case | Lost, first version | **Lost, write-ahead log** | Duplicates, write-ahead log |
|---|---|---|---|
| Stopped | 49 | **0** | 13,018 |
| Frozen | 998 | **0** | 11,973 |

- The first version wrote to disk only when the broker was down, so messages sent but not yet
  acknowledged were in memory only. The M2 outage test runs at 30 msgs/s, where almost nothing is
  waiting, so it never showed this.
- The duplicates are the oldest log segment sent again after the restart. Ingest drops them.
- Not covered: a *broker* killed with SIGKILL can lose up to 5 s of messages it had already acknowledged
  for an offline subscriber (`autosave_interval`).

### Throughput with the write-ahead log (`make bench`; `results/bench-sweep-write-ahead-log.csv`)

| Devices | Workers | Offered/s | **Acked/s** | Skipped ticks/s | Collector CPU | Dropped |
|--:|--:|--:|--:|--:|--:|--:|
| 400 | 16 | 40,000 | 39,995 | 0 | 183% | 0 |
| **800** | **16** | **80,000** | **79,980** | 21 | **332%** | **0** |
| 800 | 4 | 80,000 | 59,440 | 20,559 | 307% | 0 |

### Correction: the M2 bottleneck was Nagle, not the in-flight window
M2 blamed libmosquitto's window of 20 for a 33k msgs/s ceiling, because raising it to 200 removed the
ceiling. In this sweep a window of 20 carried the full load. What had changed was the broker setting
`set_tcp_nodelay true`, added in M3 for latency. 800 devices, 16 workers, window of 20, 20 s
(`results/bench-nagle-vs-inflight.csv`):

| Collector | Nagle off in the broker | Nagle on |
|---|---|---|
| Before the write-ahead log | 79,989/s | 21,850/s, 711,595 dropped |
| Write-ahead log | 79,986/s | 20,639/s, 991,849 dropped |

So Nagle held back the broker's PUBACKs, and a larger window only hid it. The M2 ceiling and the M3
latency stall had one cause.

### Detection (`make eval`; `results/m4/report.md`)
Two changes: the EWMA starts from the healthy training day instead of a 10-minute warm-up, and a
fixed vibration limit (60 s mean above twice healthy, or 4.5 mm/s) joins the deployed set. Seed 44 was
retired, and this is a new test week (seed 55, 941 faults). The chosen thresholds did not change.

| Detector | Precision | Recall | False alarms / machine-day |
|---|---|---|---|
| **rules + EWMA + limit (deployed)** | **100%** | **98.8%** | **0** |
| Isolation Forest | 72.2% | 38.5% | 46.0 |

All 11 misses (10 overheats, 1 stuck value) started while an alarm was already open on the same signal.

Bearing wear that takes longer than the random faults' 3-7 minutes (3 machines x 3 seeds each):

| Wear reaches 4x vibration in | EWMA alone | **Deployed** | Vibration when alarmed |
|---|---|---|---|
| 0.5 h | 0/9 | **9/9** | 2.0-2.1x healthy |
| 1, 3, 6 and 24 h | 0/36 | **36/36** | 1.9-2.0x healthy |

The limit and the slow-wear test were written together, so this shows the gap is closed for this
simulator's wear curve, not that every slow fault is caught.

### Full stack, new code
A separate copy of the stack was started, and two faults were injected about 30 s later. Overheating
alarmed after 39 s and bearing wear after 54 s; the first version decided nothing for 10 minutes. Four
malformed messages (not JSON, no schema, a sequence number too big for the column, an infinite
temperature) were logged and dropped. Ingest kept running with no gap in any machine's sequence.

### Tests
Collector 51 (under ASan+UBSan and TSan), ingest 25 plus 2 against a database, detection 22, copilot 22.
The copilot results above were not re-run. Its scenarios still use the M4 detectors.

## Not yet measured
- Collector saturation above 80k msgs/s (needs more devices than one collector process can open)
- Ingest saturation throughput (only catch-up after an outage is measured)
- Copilot with a stronger model (Claude path built, not run: it costs money)
- Quality of the copilot's recommended actions (only their grounding in cited sections is checked)
