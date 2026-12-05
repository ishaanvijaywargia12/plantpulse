# Measured results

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

## Not yet measured
- Collector saturation above 80k msgs/s (needs more devices than one collector process can open)
- Ingest saturation throughput (only catch-up after an outage is measured)
- Detection precision / recall / time-to-detect (M4)
- Copilot answer quality (M5)
