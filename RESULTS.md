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

### Failure behaviour (observed in logs)
| Scenario | Observed |
|----------|----------|
| Broker stopped ~10 s under load | `connection lost` logged; reconnected ~4 s after the broker returned (1→2→4→8 s back-off); 87 readings dropped and counted as `publish_failed` (expected until M2's disk buffer) |
| Collector started before the broker | Initial DNS lookup failed; libmosquitto kept retrying; connected within 4 s of the broker starting |
| Simulator (PLC) stopped ~8 s | Each device logged one warning, backed off 100 ms → 3.2 s, and logged "recovered after 6 failed polls" on return |
| SIGTERM | Clean shutdown: poller stopped, queue drained, final counters logged |

## Not yet measured
- Collector saturation throughput (M2)
- Zero-loss broker outage with store-and-forward (M2)
- Sample → TimescaleDB latency (M3)
- Detection precision / recall / time-to-detect (M4)
- Copilot answer quality (M5)
