# PlantPulse — plan

PlantPulse is an industrial-IoT telemetry stack with an AI maintenance copilot. A simulated
plant exposes PLC-style registers. A C++20 edge collector polls them and publishes over MQTT.
A pipeline stores the data in TimescaleDB and shows it in Grafana. Anomaly detection runs on
the time series, and an LLM agent explains anomalies, citing the machine manuals.

Everything runs locally: Docker Compose first, then local Kubernetes (k3d). No hardware is needed.

## Architecture

```
 ┌──────────────────────────── plant-sim (Python, pymodbus) ───────────────────────────┐
 │  pump-01 :5020      motor-01 :5021      conveyor-01 :5022     (Modbus TCP servers)    │
 │     ▲ physics model: load → current → temperature (1st-order lag), rpm, vibration    │
 │     ▲ fault injector: bearing_wear | overheat | sensor_dropout | stuck_value          │
 │     └─ ground truth ──► /data/ground_truth.jsonl        HTTP :8080 /faults (manual)  │
 └───────────────────────────────▲─────────────────────────────────────────────────────┘
                                 │ Modbus TCP, FC3 read holding registers (one block per poll)
 ┌───────────────────────────────┴──── edge collector (C++20, CMake) ──────────────────┐
 │  scheduler thread ──tick every poll_interval_ms──► ThreadPool (N workers)            │
 │        one in-flight poll per device (overrun counted, never queued twice)           │
 │  worker: ModbusClient (RAII over libmodbus) → decode registers → Reading             │
 │        ──► BoundedQueue<Reading> ──► publisher thread ──► MqttPublisher (libmosquitto)│
 │  DiskBuffer store-and-forward when broker is down        /metrics (Prometheus)       │
 └───────────────────────────────┬─────────────────────────────────────────────────────┘
                                 │ MQTT QoS 1   topic: plantpulse/<site>/<machine>/telemetry
                         ┌───────▼────────┐
                         │   Mosquitto    │
                         └───────┬────────┘
                 [M3] ingest ────┘ (batch insert)
                         ┌───────▼────────┐      ┌──────────┐
                         │  TimescaleDB   │◄─────┤ Grafana  │
                         └───────┬────────┘      └──────────┘
          [M4] anomaly detector ─┤ (EWMA / rolling z-score → Isolation Forest)
                                 ▼ anomaly event
          [M5] maintenance copilot: LLM tool-calling loop
                 tools: query_telemetry, search_manuals (RAG), get_maintenance_log
                 output: probable cause + next step, with citations
```

## Milestones

Each milestone runs with one command and has tests. Status is updated as work lands.

| # | Milestone | Done when | Status |
|---|-----------|-----------|--------|
| M1 | **Simulated plant + C++ collector → MQTT.** 3 machines on Modbus TCP, fault injector with ground truth, collector with thread pool, GoogleTest suite, Compose stack | `make m1` brings the stack up and a probe confirms all 3 machines arrive on MQTT with valid payloads | **done** (2026-12-05) |
| M2 | **Collector hardening.** Disk-backed store-and-forward, Prometheus `/metrics`, reconnect and backoff, broker-outage test, throughput benchmark | Outage test shows zero loss across a broker restart; benchmark numbers recorded | **done** (2026-12-05) |
| M2b | **OPC UA** (optional). OPC UA server in the simulator, plus an OPC UA client in the collector (open62541, MPL-2.0) behind the same `RegisterReader`-style interface | One machine is readable over OPC UA end to end | stretch |
| M3 | **Pipeline.** Ingest service MQTT → TimescaleDB hypertable (batched); Grafana dashboards provisioned as code | Dashboards show live data; p50/p99 sample→DB latency measured | **done** (2026-12-05) |
| M4 | **Anomaly detection.** EWMA / rolling z-score baseline, then Isolation Forest; scored against injected-fault ground truth | Precision, recall and time-to-detect reported per fault type | done 2026-12-06 |
| M5 | **AI maintenance copilot.** Hand-written tool-calling loop, RAG over manuals and maintenance notes written for this repo, citations | Scored on a small labelled set of anomaly scenarios | done 2026-12-06 |
| M6 | **Deploy + CI.** k3d cluster, manifests or Helm, Prometheus/OpenTelemetry, GitHub Actions (C++ build + tests + smoke test) | `make k8s-up` works; CI green | planned |

## Measurable results (collected as milestones land)

Only measured numbers go in `RESULTS.md`. Each one records the command that produced it and the
machine it ran on.

| Result | How it is measured | Milestone |
|--------|--------------------|-----------|
| Collector throughput (msgs/s) | Scale simulated devices and poll rate until the collector saturates; count MQTT messages at the broker | M1 baseline, M2 benchmark |
| End-to-end latency p50/p99 | PLC sample timestamp (in registers) → MQTT receive (M1); → row committed in TimescaleDB (M3) | M1, M3 |
| Behaviour during broker outage | Stop Mosquitto for N seconds under load; count gaps in per-machine `seq`, buffered bytes, and drain time after recovery | M2 |
| Detection precision / recall / time-to-detect | Detector events matched to `ground_truth.jsonl` fault windows | M4 |
| Copilot answer quality | Labelled scenarios (fault type → expected cause and action); score root-cause accuracy, citation validity, and tool-call count | M5 |

## Key design decisions

- **Signals are summary values, not waveforms.** A PLC exposes RMS vibration (mm/s), not raw
  accelerometer samples, and Modbus polling at 1–10 Hz could not carry a waveform anyway. The
  simulator models RMS directly. If a bearing dataset is used (M4), its run-to-failure RMS trend
  will shape the bearing-wear fault curve.
- **Sample timestamps live in the registers.** Registers 0–3 hold the simulator's sample time
  (u64 epoch ms). That is what makes end-to-end latency measurable from the PLC onwards.
- **Sensor faults use a sentinel.** `0xFFFF` means "sensor fault", as many PLCs use an
  out-of-range code. The collector publishes `null` for that signal and never invents a value.
- **Ground truth never reaches the data path.** Fault state is written only to
  `ground_truth.jsonl`, so the detector cannot cheat.
- **One contiguous Modbus read per poll.** One FC3 request per device per tick, not one per
  register, which keeps round-trips constant as the signal count grows.

## Third-party components (vetted)

| Component | Use | Licence | Notes |
|-----------|-----|---------|-------|
| libmodbus 3.1.10 (Ubuntu 24.04 pkg) | Modbus TCP client in C++ | LGPL-2.1+ | Dynamically linked; licence read from the package's copyright file |
| libmosquitto 2.0.18 (Ubuntu pkg) | MQTT client in C++ | EPL-2.0 or EDL-1.0 | Eclipse project, actively maintained |
| Eclipse Mosquitto 2 (Docker image) | MQTT broker | EPL-2.0 or EDL-1.0 | |
| nlohmann/json 3.11.3 (Ubuntu pkg) | JSON config + payloads | MIT | Header-only |
| GoogleTest 1.14 (Ubuntu pkg) | C++ unit tests | BSD-3-Clause | |
| pymodbus 3.9.2 (PyPI) | Modbus TCP servers in the simulator | BSD-3-Clause | Pinned: 3.10+ is mid-migration to a new datastore API |
| paho-mqtt 2.2 (PyPI) | MQTT probe / test tooling | EPL-2.0 or BSD-3-Clause | |
| prometheus-cpp 1.3.0 (+ bundled civetweb) | `/metrics` endpoint | MIT (both) | Not packaged in Ubuntu 24.04; FetchContent of the release tarball pinned by SHA-256; repo active (last push Sep 2026) |
| numpy 2.5.5 (PyPI) | Arrays for detectors | BSD-3-Clause (bundles MIT/Zlib/CC0 parts) | |
| scikit-learn 1.9.1 (PyPI) | Isolation Forest (offline comparison) | BSD-3-Clause | Pulls scipy 1.18.1, joblib 1.6.0, threadpoolctl 3.8.0: all BSD-3-Clause |
| anthropic 2.17.0 (PyPI) | Claude API client for the copilot (M5) | Apache-2.0 | Maintained by Anthropic; checked 2026-12-06 from the wheel metadata. Its dependencies, from installed package metadata: httpx2 2.18.0 (BSD-3), pydantic 2.14.4 and pydantic-core (MIT), jiter, anyio, h11, docstring-parser, annotated-types, typing-inspection (MIT), sniffio (MIT or Apache-2.0), idna (BSD-3), typing-extensions (PSF-2.0), opentelemetry-api (Apache-2.0) |
| Ollama 0.40.21 (native macOS app; `ollama/ollama` image optional) | Serves the local LLM for the copilot (M5) | MIT | Checked 2026-12-06 via pkg.go.dev and Wikipedia (repo LICENSE not fetched directly); maintained, frequent releases. Installed by the user from ollama.com |
| Qwen3 8B (`qwen3:8b`, Q4_K_M GGUF via Ollama) | Default copilot model (M5) | Apache-2.0 | Licence text read from the model's own metadata (`/api/show`) on 2026-12-06; weights by Alibaba Cloud's Qwen team. Weights stay in Ollama's store, not in this repo |
| Copilot corpus (`copilot/corpus/`) | Manuals and maintenance log for RAG | Written for this repo | No third-party text; operating ranges measured from the simulator |
| open62541 (M2b) | OPC UA | MPL-2.0 | To vet the version when M2b starts |
| TimescaleDB 2.32.2, `-oss` image (M3) | Time-series DB | Apache-2.0 | OSS build contains only Apache-2.0 code; TSL features (compression, continuous aggregates, policies) deliberately unused. Usage telemetry turned off |
| PostgreSQL 17 (in that image) | Database | PostgreSQL Licence | |
| Grafana 13.3.2 (Docker image) | Dashboards | AGPL-3.0 | Run unmodified as a separate service; only provisioning files are ours, so no AGPL obligation reaches this repo's code |
| Prometheus v3.16.0 (Docker image) | Metrics scraping | Apache-2.0 | |
| psycopg 3.3.9 (PyPI) | PostgreSQL driver for ingest | LGPL-3.0 | Used as an unmodified library |
| prometheus-client 0.26.0 (PyPI) | Ingest `/metrics` | Apache-2.0 | |
| paho-mqtt 2.2.0 in ingest | MQTT v5 client, manual acks | EPL-2.0 or BSD-3-Clause | |
| NASA IMS bearing dataset (M4) | Shape of bearing-wear trend | **Unclear, not used** | Checked 2026-12-05: the [data.gov record](https://catalog.data.gov/dataset/ims-bearings) lists it as a U.S. government work, but NASA's [resource page](https://data.nasa.gov/dataset/ims-bearings) says "other license specified", and the data came from the Univ. of Cincinnati IMS centre (Rexnord-supported). Not bundled or derived from until clarified; vibration stays synthetic (exponential degradation, the shape run-to-failure studies report) |

## Repository layout

```
sim/            plant simulator (Python): machine models, fault injector, Modbus servers
collector/      C++20 edge collector: src/, tests/ (GoogleTest), config/, Dockerfile
ingest/         MQTT → TimescaleDB ingest service (Python), tests/
detect/         anomaly detection: rules, EWMA, Isolation Forest; offline evaluation; live service
copilot/        maintenance copilot: hand-written tool loop, BM25 retrieval, corpus, scenario eval
deploy/         broker, TimescaleDB schema, Prometheus and Grafana provisioning (k8s manifests in M6)
tools/          probes and benchmark scripts
docs/design/    one short design note per component
RESULTS.md      measured numbers only
RESUME_NOTES.md resume bullets with verification status
```
