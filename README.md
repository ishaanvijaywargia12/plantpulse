# PlantPulse

Industrial-IoT telemetry with an AI maintenance copilot: a simulated plant on Modbus TCP, a
C++20 edge collector publishing over MQTT, an ingest service writing to TimescaleDB, Grafana
dashboards, anomaly detection scored against fault ground truth, and an LLM maintenance
copilot (tool calling + retrieval over the plant's manuals, with citations). See [PLAN.md](PLAN.md).

Needs only Docker. The copilot also needs an LLM: by default the free
[Ollama](https://ollama.com/download) app running `qwen3:8b` on this machine, or the Claude API
with `ANTHROPIC_API_KEY` set (`--llm claude`, `make copilot-eval`; costs money).

```bash
make test     # simulator, ingest, detect, copilot pytest; collector GoogleTest (ASan/UBSan and TSan builds)
make m1       # tests, start the stack, run the end-to-end MQTT probe
make m3       # tests, stack, DB integration test, sample→DB latency report
make eval     # anomaly detectors: train, tune on validation, score on a 7-day test set (~3 min)
make detect-live     # random faults in the live plant for 30 min, alarms scored (~1 h)
make ask Q="What is wrong with pump-01?"   # ask the copilot about the live plant
make retrieval-eval  # score manual search on labelled queries (no LLM)
make copilot-baseline     # lookup-table baseline on the 42 labelled scenarios (no LLM)
make copilot-eval-local   # score the copilot on the scenarios with the local model
make fault M=pump-01 T=bearing_wear D=300   # inject a fault (types: bearing_wear, overheat, sensor_dropout, stuck_value)
make metrics  # collector's Prometheus metrics (also at http://localhost:9464/metrics)
make outage   # stop the broker for 30 s under load; prove zero loss (store-and-forward)
make outage-restart  # same, and restart the collector mid-outage (backlog must survive on disk)
make bench    # throughput sweep with a libmodbus bench PLC (~6 min)
make latency  # sample→DB latency percentiles from TimescaleDB
make ingest-outage   # stop ingest for 2 min under load; prove zero loss, measure catch-up
make logs
make down
```

`make up` first runs `scripts/init_env.sh`, which writes random database and Grafana passwords
to a git-ignored `.env`.

| URL (localhost only) | What |
|---|---|
| http://localhost:3000 | Grafana: *Plant overview* and *Pipeline health* (anonymous read-only; admin password in `.env`) |
| http://localhost:9090 | Prometheus |
| http://localhost:9464/metrics | Collector metrics (ingest exports on :9465 inside the network) |
| `localhost:5433` | TimescaleDB |
| http://localhost:18080 | Fault API (`SIM_API_PORT`): `POST /faults`, `POST /random_faults` |
| `localhost:1883` | MQTT (`MQTT_HOST_PORT`) |

Poll rate: `POLL_INTERVAL_MS=100 make up`.

Watch the raw telemetry:

```bash
docker compose exec mosquitto mosquitto_sub -t 'plantpulse/#' -v
```

- Design notes: [simulator](docs/design/simulator.md), [collector](docs/design/collector.md), [storage and dashboards](docs/design/pipeline.md), [anomaly detection](docs/design/detection.md), [maintenance copilot](docs/design/copilot.md)
- Measured numbers: [RESULTS.md](RESULTS.md); raw outputs in `results/`
