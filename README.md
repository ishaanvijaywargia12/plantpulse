# PlantPulse

Industrial-IoT telemetry with an AI maintenance copilot: a simulated plant on Modbus TCP, a
C++20 edge collector publishing over MQTT and, in later milestones, TimescaleDB/Grafana,
anomaly detection and an LLM copilot. See [PLAN.md](PLAN.md).

Needs only Docker.

```bash
make test     # simulator pytest + collector GoogleTest (ASan/UBSan and TSan builds)
make m1       # tests, start the stack, run the end-to-end MQTT probe
make fault M=pump-01 T=bearing_wear D=300   # inject a fault (types: bearing_wear, overheat, sensor_dropout, stuck_value)
make metrics  # collector's Prometheus metrics (also at http://localhost:9464/metrics)
make outage   # stop the broker for 30 s under load; prove zero loss (store-and-forward)
make outage-restart  # same, and restart the collector mid-outage (backlog must survive on disk)
make bench    # throughput sweep with a libmodbus bench PLC (~6 min)
make logs
make down
```

Host ports: fault API on `127.0.0.1:18080` (`SIM_API_PORT`), MQTT on `127.0.0.1:1883`
(`MQTT_HOST_PORT`). Poll rate: `POLL_INTERVAL_MS=100 make up`.

Watch the raw telemetry:

```bash
docker compose exec mosquitto mosquitto_sub -t 'plantpulse/#' -v
```

- Design notes: [collector](docs/design/collector.md), [simulator](docs/design/simulator.md)
- Measured numbers: [RESULTS.md](RESULTS.md); raw outputs in `results/`
