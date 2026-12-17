# Design note: storage and dashboards (M3)

## Job

Store every collector reading in TimescaleDB exactly once, even if the broker redelivers,
the ingest service restarts or the database restarts. Show the plant and the pipeline's own
health in Grafana, with dashboards kept as code.

```
Mosquitto ──(MQTT v5, persistent session, QoS 1, manual PUBACK)──► ingest (Python)
                                                                       │ batch: ≤ 2000 rows or ≤ BATCH_MAX_WAIT_MS
                                                                       ▼ one INSERT … SELECT unnest(…) ON CONFLICT DO NOTHING
                                                                  TimescaleDB hypertable `telemetry`
                                                                       ▲                         ▲
                                                   Grafana (TimescaleDB, read-only role)   Prometheus ◄── /metrics of collector + ingest
```

## Schema (`deploy/timescaledb/01-schema.sh`)

- **Hypertable** `telemetry`, partitioned into 1-day chunks on `time` (the PLC sample time).
  A recent-range query touches only recent chunks, and retention means dropping whole
  chunks, not running a huge `DELETE`.
- **Wide rows**: one column per signal. The signal set is fixed by the register profile,
  and the question detectors and dashboards ask, "all signals of a machine at time t", is a
  single row with no pivot. A narrow `(signal, value)` table would suit a signal set that
  changes per device. That is not the situation here.
- **NULL means bad quality.** A sensor fault (0xFFFF in the register, `null` in MQTT) is
  stored as `NULL`, never as 0. Averages and percentiles then skip it automatically.
- **De-duplication key** `UNIQUE (machine, boot_id, seq, time)`. On a hypertable a unique
  index must include the partition column; a duplicate carries the same `time`, so adding
  it costs nothing.
- **Three timestamps per row**: `time` (PLC sample), `collected_at` (collector got the
  Modbus response) and `ingested_at` (`clock_timestamp()` at insert). End-to-end latency
  is then plain SQL (`scripts/latency_report.sh`), with no extra instrumentation.
- **Least privilege.** The `ingest` role may only `SELECT, INSERT`; Grafana uses
  `grafana_reader` (`SELECT` only). Passwords are generated into a git-ignored `.env`
  by `scripts/init_env.sh`.
- **OSS image** (`timescaledb:2.32.2-pg17-oss`, Apache-2.0 only). Compression, retention
  policies and continuous aggregates are under the Timescale License, so they are left
  out deliberately. Telemetry to Timescale is disabled (`timescaledb.telemetry_level=off`).

## Ingest service (`ingest/plantingest/`)

**At-least-once delivery, made idempotent.**
1. The MQTT session is persistent (v5 `clean_start=False`, 7-day session expiry), so the
   broker queues messages while ingest is down. Broker persistence is on, so the queue
   also survives a clean broker restart. A broker that is *killed* loses what it queued since
   its last save (every 5 s).
2. PUBACK is sent **manually, only after the batch's transaction commits**
   (`manual_ack=True`, paho ≥ 2.0). A crash before commit means the broker redelivers.
3. `ON CONFLICT DO NOTHING` drops the redelivered copies. The duplicate count is a metric.

**Backpressure for free.** MQTT v5 *Receive Maximum* (10,000) caps the messages in flight
to this client. If the database is down, nothing is acknowledged, so the broker stops
sending at the cap and holds the rest. Ingest memory stays bounded, and the backlog
lives in the broker, which already persists it.

**One statement per batch.** Each column is sent as an array, and
`INSERT … SELECT * FROM unnest($1::timestamptz[], …)` rebuilds the rows on the server.
That is one round trip for thousands of rows. `COPY` would be faster but cannot do
`ON CONFLICT`.

**Connection generations.** Each message is tagged with the MQTT connection it arrived
on. After a reconnect, acks for messages from the old connection are skipped, because the
broker has already redelivered them on the new one. Those rows are still written; the
redelivered copies become duplicates.

**Database failures** are retried with back-off (0.5 s doubling to 10 s). The failed batch
goes back in front of newer messages, and the connection is rebuilt.

**Invalid payloads** are counted, logged and acknowledged (after the next flush), so a
poison message cannot be redelivered forever. The parser checks every value against what the
table can hold, and rejects timestamps before 2000 or more than a day ahead. If the database
still refuses a row, the batch is halved until that row is found, logged and dropped, and the
rest is written.

**Threads.** paho's network thread parses messages into the `Batcher` (a lock-protected
list). The main thread flushes and sends the acks.

**The batching trade-off** is latency against round trips: a batch is written when it
reaches 2,000 rows or when its oldest row has waited `BATCH_MAX_WAIT_MS`. At plant rate
(6 msgs/s) batches never fill, so every row waits the full timer. Under load they fill by
size, so the timer only matters when traffic is light. The default is 20 ms: at plant rate
that means 2 small commits a second for collector→DB p50 27 ms (RESULTS.md, M3).

**Nagle meets late acks.** Lowering the timer from 50 ms to 20 ms first gained almost nothing
(collector→DB p50 58 → 51 ms), and ingest flushed twice per poll tick instead of once. The
cause was in TCP, not in this code. Mosquitto leaves Nagle's algorithm on by default, so
while a small packet it sent is unacknowledged, it holds the next ones. Ingest sends its
PUBACKs only after commit, so nothing carried the TCP ACK back promptly, and the broker
waited for the kernel's delayed ACK (about 40 ms on Linux). `set_tcp_nodelay true` in
`mosquitto.conf` fixed it: p50 27 ms, and one flush per tick. A subscriber that acks
immediately (the M1 probe) never shows this, which is why it only appeared with manual acks.

## Dashboards (`deploy/grafana/`)

- Datasources, folder and dashboards are **provisioned from files**. UI edits are
  disabled, so the JSON in the repo is the only source of truth.
  `generate_dashboards.py` writes the JSON.
- **Plant overview** (TimescaleDB): temperature, vibration (with ISO 10816 zone
  thresholds at 2.8 and 7.1 mm/s), current, speed per machine, plus a data-quality and
  latency table. Queries use `$__timeGroupAlias` (→ `time_bucket`) with a 1 s minimum
  interval. Gaps shorter than 3 s are bridged; longer gaps (real outages, sensor dropouts)
  stay visible as breaks.
- **Pipeline health** (Prometheus): devices up, broker and DB connectivity, disk backlog,
  readings lost, throughput at each hop, sample→DB latency percentiles, store-and-forward
  activity, Modbus round-trip, batch sizes and error rates.

## Known limits

- One ingest instance. Scaling out would use MQTT v5 shared subscriptions
  (`$share/ingest/…`), which the idempotent insert already makes safe.
- No retention job yet. With the OSS build that would be a scheduled `drop_chunks()` call.
- No TLS between components (M6).
