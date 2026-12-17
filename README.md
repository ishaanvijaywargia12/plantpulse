# PlantPulse

An industrial-IoT telemetry stack you can run on a laptop: a C++20 edge collector reads PLC registers over
Modbus TCP and ships them through MQTT into TimescaleDB, with anomaly detection and a local-LLM maintenance
copilot on top. Every component is load-tested or scored against ground truth, and the results include the
ones that did not go its way.

[![ci](https://github.com/ishaanvijaywargia12/plantpulse/actions/workflows/ci.yml/badge.svg)](https://github.com/ishaanvijaywargia12/plantpulse/actions/workflows/ci.yml)
![C++20](https://img.shields.io/badge/C%2B%2B-20-blue) ![Python](https://img.shields.io/badge/Python-3.12-blue)
![Docker Compose](https://img.shields.io/badge/runs%20in-Docker%20Compose-informational)

## Highlights

- **80k msgs/s with zero loss** from 800 simulated devices on about 3.3 cores, every reading written to disk first.
- **Zero messages lost when the collector is killed** at 5,000 msgs/s with the broker frozen. The first version
  passed its outage test but lost 998 here; a write-ahead disk log with CRC32 recovery fixed it.
- **One root cause behind two slowdowns**: the broker's Nagle buffering. Turning it off cut collector-to-database
  p50 latency from 51 to 27 ms, and lifted throughput at the default in-flight window from 21k to 80k msgs/s.
- **Anomaly detection: 100% precision, 98.8% recall, zero false alarms** on a held-out simulated week with 941
  injected faults, plus 45 of 45 slow bearing-wear faults (0.5 to 24 h) that the first version never saw.
- **LLM copilot vs a no-LLM lookup table: 67% vs 71% root-cause accuracy.** The copilot does not beat the
  baseline on root cause; what it adds is evidence, actions and citations. All data is simulated.

## What it does

- **Simulated plant** (Python, pymodbus): a pump, a motor and a conveyor exposed as Modbus TCP servers, with
  physics-based temperature, vibration, current and RPM. A seeded fault injector (bearing wear, overheating,
  sensor dropout, stuck value) writes ground truth to a file the data path never reads.
- **Edge collector** (C++20): polls every device on a fixed schedule through a thread pool, decodes registers
  and publishes JSON over MQTT QoS 1. Every reading goes to a disk log first and leaves it once the broker has it.
- **Ingest** (Python): MQTT v5 to a TimescaleDB hypertable with batched, idempotent inserts; it acknowledges a
  message only after the row is committed.
- **Detection** (Python): sensor-health rules, EWMA z-scores and a fixed vibration limit, writing alarms to an `anomalies` table.
- **Maintenance copilot** (Python): a hand-written tool-calling loop over alarms, telemetry, BM25 search of the
  plant's manuals and the maintenance log. It runs on a local Qwen3-8B through Ollama, connects to the
  database as a read-only role, and refuses answers that cite sections it never retrieved.
- **Observability**: Prometheus metrics from the collector and ingest; Grafana dashboards provisioned as code.

## Architecture

```mermaid
flowchart LR
    subgraph plant ["Simulated plant - Python"]
        SIM["pump-01, motor-01, conveyor-01<br/>Modbus TCP servers"]
        GT["Fault ground truth<br/>ground_truth.jsonl"]
    end
    subgraph edge ["Edge collector - C++20"]
        POLL["Scheduler + thread pool"]
        FWD["Forwarder"]
        DISK["Disk buffer<br/>segmented log, CRC32"]
    end
    SIM -->|"Modbus TCP"| POLL
    POLL -->|"bounded queue"| FWD
    FWD -->|"every reading, first"| DISK
    DISK -->|"in order; removed on PUBACK"| FWD
    FWD -->|"MQTT QoS 1"| MQ["Mosquitto"]
    MQ -->|"MQTT v5, ack after commit"| ING["Ingest - Python"]
    ING --> DB["TimescaleDB"]
    DB --> DET["Detector<br/>rules + EWMA + limit"]
    DET -->|"alarms"| DB
    DB --> GRAF["Grafana"]
    DB -->|"read-only role"| COP["Maintenance copilot<br/>tool loop + BM25"]
    LLM["Qwen3-8B via Ollama"] --- COP
    GT -.->|"scoring only"| DET
```

Design decisions:

- **One in-flight poll per device.** A libmodbus context is not thread-safe, so a late tick is skipped and
  counted as an overrun rather than queued. Under overload the data gets coarser instead of building a backlog.
- **Store-and-forward on disk, not in memory.** A segmented append-only log with CRC32 records survives a
  collector crash; a size cap (256 MiB by default) evicts the oldest data instead of filling the disk.
- **At-least-once, hop by hop.** QoS 1 from the collector, PUBACK from ingest only after commit, and
  `ON CONFLICT` inserts so a resend never creates a duplicate row.
- **Ground truth never enters the data path.** Fault state goes only to `ground_truth.jsonl`, so detectors and
  the copilot cannot see the answer.
- **Root cause is graded by code, not by an LLM judge.** The copilot ends with a `submit_diagnosis` tool call
  whose root cause and signal are enums, so every scenario has an exact right or wrong answer.

Design notes: [simulator](docs/design/simulator.md), [collector](docs/design/collector.md),
[storage and dashboards](docs/design/pipeline.md), [anomaly detection](docs/design/detection.md),
[maintenance copilot](docs/design/copilot.md).

## Results

All numbers were measured on one machine (Apple M5 Pro, 24 GB; Docker Desktop linux/arm64 VM) with the
command shown. Full tables, setups and caveats: [RESULTS.md](RESULTS.md). Raw outputs: `results/`.

| Result | Value | How it was measured | Evidence |
|---|---|---|---|
| Collector throughput | 79,980 acked msgs/s of 80,000 offered, 0 dropped, ~332% CPU | `make bench`: libmodbus bench PLC, 800 devices polled every 10 ms, 16 workers, 30 s window, broker PUBACK counts | [RESULTS.md, M2](RESULTS.md#throughput-make-bench), `results/bench-sweep-write-ahead-log.csv` |
| Nagle bottleneck | 20 messages in flight: 79,986 msgs/s with the broker's Nagle buffering off, 20,639 with it on | Same load, 20 s window, broker setting on vs off | `results/bench-nagle-vs-inflight.csv` |
| Collector killed | 0 readings lost at 5,000 msgs/s (first version: 49 and 998); about 12,000 duplicates, removed downstream | `make crash`: broker stopped or frozen, collector restarted or killed | `results/crash/` |
| Broker outage | 0 sequence gaps, 1 QoS 1 duplicate; 0 gaps with a collector restart mid-outage | `make outage`, `make outage-restart`: 3 devices at 100 ms, broker stopped 30 s, 80 s probe | `results/outage-broker-30s*/summary.json` |
| Backlog drain | within one 0.5 s metrics sample of reconnecting | Collector metrics sampled every 0.5 s | same |
| Ingest outage | 40,008 readings produced, 40,008 rows stored, 0 gaps, 0 duplicates; 36,765-row backlog written in 2.26 s | `make ingest-outage`: 300 msgs/s, ingest stopped 120 s | `results/ingest-outage-20261205-231631/` |
| Collector to DB latency | p50 27.0 ms, p99 34.9 ms (was 51.2 / 63.3 ms) | `scripts/latency_report.sh`, 3 machines at 500 ms, 20 ms batch wait, broker `TCP_NODELAY` off vs on | `results/latency/` |
| Detection, deployed rules + EWMA + limit | precision 100%, recall 98.8%, 0 false alarms per machine-day | `make eval`: thresholds tuned on a 72 h validation split, scored once on a 168 h x 3 machine test split with 941 faults | `results/m4/report.md` |
| Detection, Isolation Forest | precision 72.2%, recall 38.5%, 46.0 false alarms per machine-day | same split | `results/m4/report.md` |
| Time to detect, p50 | sensor dropout 1.2 s, overheat 25 s, bearing wear 112 s | same split | `results/m4/report.md` |
| Slow bearing wear | 45 of 45, at about twice healthy vibration (EWMA alone: 0 of 45) | faults taking 0.5, 1, 3, 6 and 24 h, 3 machines, 3 seeds | `results/m4/report.md` |
| Live end-to-end detection | 7 of 9 faults, 8 alarms, 0 false | `make detect-live`: full pipeline, 37.9 min scored, before the limit was added. Small sample | `results/m4-live-20261206-012446/` |
| Retrieval (BM25) | hit@4 100%, hit@1 83%, MRR 0.91 | `make retrieval-eval`: 24 labelled queries written before retrieval ran | [RESULTS.md, M5](RESULTS.md#retrieval-alone-make-retrieval-eval) |
| Copilot root cause, overall | **67%** (28/42); lookup-table baseline **71%** (30/42) | `make copilot-eval-local` and `make copilot-baseline`: 42 held-out simulated scenarios (seeds 201/202), scored once with frozen code | `results/m5-ollama/report.md`, `results/m5-baseline/report.md` |
| Copilot after an alarm | 22/24 (baseline 24/24) | alarm and vague questions | same |
| Copilot before any alarm | 0/12 (baseline 0/12) | fault started, below detector threshold | same |
| Copilot on healthy machines | 6/6, no false calls | same | same |
| Copilot citations | 98% cite only retrieved sections (90% on first try) | checked by the loop and the scorer | `results/m5-ollama/report.md` |

What the numbers do and do not show:

- **80k msgs/s is the ceiling of the benchmark, not a measured collector saturation point** (800 devices x
  100 Hz). With 4 workers polling saturates at about 60k polls/s and the scheduler skips ticks instead of
  queueing them.
- **libmodbus uses `select()`**, which aborts a process on a file descriptor of 1024 or more. The first sweep
  crashed the bench PLC; the collector now refuses configs above 900 devices.
- **Isolation Forest lost because its scores saturate**: a bearing at 3-4x normal vibration scored below the
  healthy maximum. Catching faults required a threshold below that maximum, costing about 46 false alarms per
  machine-day. Development also found an EWMA variance-creep bug (recovery tails learned as normal), fixed
  with a learning holdoff after alarms; that split was then retired and a fresh test split scored.
- **The copilot does not beat the lookup table on root cause.** Once a detector alarms, the alarm already names
  the fault. The copilot's value is the explanation, the manual-based actions and the citations; the table gives
  a label and nothing else. Neither catches a fault before the detectors do.
- Copilot runs average 3.2 tool calls and 72 s median on the local model, at $0 and with no data leaving the
  machine. Copilot development history (dev split 57% to 62%, two generic tool-design fixes before the test
  split was generated) is in [RESULTS.md](RESULTS.md#development-on-the-dev-split-seeds-101102-before-the-test-split-was-generated).

## Quickstart

Needs Docker. The copilot also needs an LLM: by default the [Ollama](https://ollama.com/download) app running
`qwen3:8b` on the host (`OLLAMA_URL` overrides the address). A Claude backend is built (`make copilot-eval`,
needs `ANTHROPIC_API_KEY`) but has not been run.

```bash
make up       # writes random DB/Grafana passwords to a git-ignored .env, starts the stack, runs migrations
make m1       # tests, stack, end-to-end MQTT probe
make fault M=pump-01 T=bearing_wear D=300   # inject a fault: bearing_wear, overheat, sensor_dropout, stuck_value
make ask Q="What is wrong with pump-01?"    # ask the copilot about the live plant
make down     # stop (keeps data); make clean also deletes volumes
```

Reproduce the results:

```bash
make bench               # collector throughput sweep (~6 min)
make outage              # broker down 30 s under load, zero-loss check
make outage-restart      # same, with a collector restart mid-outage
make crash               # collector killed at 5,000 msgs/s, zero-loss check (~2 min, own containers)
make ingest-outage       # ingest down 2 min under load, zero-loss check and catch-up
make latency             # sample-to-DB latency percentiles (stack must be up)
make eval                # detectors: train, tune on validation, score on the test week (~3 min)
make detect-live         # random faults in the live plant for 30 min, alarms scored (~1 h)
make retrieval-eval      # BM25 manual search on labelled queries (no LLM)
make copilot-baseline    # lookup-table baseline on the 42 scenarios (no LLM)
make copilot-eval-local  # copilot on the 42 scenarios with the local model (slow)
```

Local endpoints: Grafana http://localhost:3000 (*Plant overview*, *Pipeline health*), Prometheus
http://localhost:9090, collector metrics http://localhost:9464/metrics, TimescaleDB `localhost:5433`,
fault API http://localhost:18080 (`SIM_API_PORT`), MQTT `localhost:1883` (`MQTT_HOST_PORT`). Poll rate:
`POLL_INTERVAL_MS=100 make up`. Raw telemetry: `docker compose exec mosquitto mosquitto_sub -t 'plantpulse/#' -v`.

## Tests

```bash
make test   # every suite, each in its own Docker image
```

Last run 2026-12-17:

| Suite | Command | Count |
|---|---|---|
| Collector (GoogleTest) | `make test-collector` | 51, run twice: under ASan+UBSan and under TSan |
| Simulator (pytest) | `make test-sim` | 17 |
| Ingest (pytest) | `make test-ingest` | 25 passed, 2 skipped (they need a database: `make test-ingest-db` runs them against the running stack) |
| Detection (pytest) | `make test-detect` | 22 |
| Copilot (pytest) | `make test-copilot` | 22, including a scripted fake model for each loop stop reason |

## Tech stack

| Area | Tools |
|---|---|
| Edge collector | C++20 (`std::jthread`, atomics, RAII), CMake, libmodbus, libmosquitto, prometheus-cpp, nlohmann/json, GoogleTest, ASan/UBSan/TSan |
| Protocols | Modbus TCP, MQTT QoS 1 (Mosquitto; MQTT v5 persistent sessions for ingest) |
| Simulator, ingest, detection, copilot | Python 3.12, pymodbus, paho-mqtt, psycopg, NumPy, scikit-learn |
| Storage and monitoring | TimescaleDB (OSS), Prometheus, Grafana (dashboards as code) |
| LLM | Qwen3-8B (4-bit) via Ollama; hand-written tool loop and BM25, no agent framework |
| Runtime | Docker, Docker Compose |

## Limitations

- **All data is simulated.** The plant, its noise (Gaussian) and its load profiles are simple models. Zero false
  alarms in a simulated week says nothing about a real plant.
- **Copilot**: evaluated on 42 held-out simulated scenarios with one local model. The Claude path is built but
  not run. The quality of recommended actions is not measured, only their grounding in cited sections. The
  model sometimes writes its final tool call as prose (1 test run), which scores as no diagnosis.
- **A killed broker can lose data.** Mosquitto saves its queue every 5 s, so killing it with SIGKILL can lose
  readings it had already acknowledged for an offline subscriber. A clean stop loses nothing.
- **Slow drift is only watched on vibration.** A temperature that climbs over hours would be missed.
- **Not measured**: collector saturation above 80k msgs/s, ingest saturation throughput (only catch-up after an
  outage).
- **Planned, not built**: OPC UA, Kubernetes (k3d), and OpenTelemetry. CI runs the test suites only, not the load, outage or crash tests.
- Single-machine results, each run once; no repeated-run variance is reported.

## Repository layout

```
collector/   C++20 edge collector, GoogleTest suite, libmodbus bench PLC (tools/bench_plc.cpp)
sim/         plant simulator, fault injector, MQTT probe
ingest/      MQTT -> TimescaleDB ingest service
detect/      rules, EWMA, Isolation Forest, scoring against ground truth
copilot/     tool loop, retrieval, scenarios, baseline, eval; corpus/ holds the manuals written for the repo
deploy/      Mosquitto, TimescaleDB schema, Prometheus, Grafana provisioning
bench/       throughput benchmark
scripts/     outage, latency, eval and migration scripts
results/     raw outputs behind RESULTS.md
docs/design/ design notes per component
```

Roadmap and milestone status: [PLAN.md](PLAN.md).
