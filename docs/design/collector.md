# Design note: edge collector (C++20)

## Job

Poll every configured Modbus TCP device on a fixed schedule, decode its registers into
engineering values, and publish one JSON message per poll to MQTT. Keep polling on time even
when a device or the broker misbehaves.

## Shape

```
scheduler thread ──every tick──► ThreadPool ──► poll_device(i) ──► BoundedQueue<Reading> ──► publisher thread
      (Poller)        one task per idle device     RegisterReader                 (drop + count if full)        │
                                                                                                    Forwarder ─┤
                                                         broker ready and no backlog ──► MqttPublisher ──► MQTT
                                                         otherwise ──► DiskBuffer (segments on disk) ──┘ replayed in order
metrics thread(s): GET /metrics ──► MetricsExporter reads CollectorStats atomics at scrape time
```

| File | Responsibility |
|------|----------------|
| `config.{hpp,cpp}` | Parse and validate JSON config once; downstream code trusts it |
| `reading.{hpp,cpp}` | Pure decoding (scale, sentinel, u64 timestamp) and JSON payload |
| `register_reader.hpp` | Interface: the only seam between polling logic and the network |
| `modbus_client.{hpp,cpp}` | `RegisterReader` over libmodbus (RAII) |
| `thread_pool.{hpp,cpp}` | Fixed workers, `std::jthread` + `stop_token`, drains on shutdown |
| `bounded_queue.hpp` | MPSC queue; producers never block |
| `poller.{hpp,cpp}` | Scheduling, one-in-flight rule, back-off, sequence numbers |
| `mqtt_publisher.{hpp,cpp}` | RAII over libmosquitto; connection state and PUBACK count via callbacks |
| `forwarder.{hpp,cpp}` | Store-and-forward policy: publish directly, spill to disk, or replay |
| `disk_buffer.{hpp,cpp}` | Segmented append-only log with CRC32 records, recovery and size cap |
| `histogram.{hpp,cpp}` | Lock-free fixed-bucket histogram (poll latency) |
| `metrics_exporter.{hpp,cpp}` | prometheus-cpp Collectable over the stats atomics; `/metrics` |
| `main.cpp` | Wiring, signal handling, ordered shutdown |

`pp_core` (everything except the network and metrics adapters) has no network dependency. The unit
tests link only `pp_core`, with a fake `RegisterReader`, so they run in milliseconds without
a simulator.

## Decisions worth defending

**RAII for every C resource.** libmodbus and libmosquitto hand out raw pointers that must be
freed in a particular way. Each one lives in a `std::unique_ptr` with a custom deleter
(`ModbusClient::ContextDeleter`, `MqttPublisher::ClientDeleter`), so no code path can leak
them. In `ModbusClient::ensure_connected` the new context is held in a local `unique_ptr` and
only moved into the member once `modbus_connect` succeeds. A failed connect frees the context
automatically.

**Ownership is explicit.** The `Poller` owns its devices (`vector<unique_ptr<Device>>`), and
each `Device` owns its `RegisterReader`. The pool, queue and stats are borrowed by reference,
and `main()` owns them and outlives the Poller. `Device` sits behind a `unique_ptr` because
it holds a `std::atomic`, which is neither copyable nor movable, and because pool tasks need
its address to stay stable.

**One in-flight poll per device.** A libmodbus context is not thread-safe, and running late
polls back to back only builds a backlog. The scheduler sets `busy` with `exchange(true)`.
If it was already set, the tick is skipped and counted as an overrun. A `BusyGuard` (RAII)
clears the flag when the task ends, even by exception. The acquire in `exchange` pairs with
the release in the guard, so the next poll of a device sees everything the previous one wrote
(`next_seq`, back-off state) with no mutex. The unit test
`ScheduledPollingNeverOverlapsOnOneDevice` checks this under ThreadSanitizer.

**Thread pool rather than a thread per device.** A poll is mostly network wait, so a few
workers serve many devices, and the thread count does not grow with the device count. Async
I/O (an epoll loop) would scale further. It is harder to read, though, and at plant scale
(tens to hundreds of devices per edge box) a pool is enough. M2's benchmark will test that
claim.

**Drift-free schedule.** `next_tick += interval` against `steady_clock`, not `sleep(interval)`
after each iteration. If the loop falls more than a whole tick behind (for example, the host
was suspended), it re-anchors instead of firing a burst of catch-up polls.

**Producers never block.** If the queue is full, `try_push` fails and the reading is counted
as dropped. A blocking poller would hold its device busy and miss ticks, which would hide a
publisher problem behind a polling problem.

**Failures back off.** A failed read resets the connection and waits 100 ms, doubling each
time up to 10 s. Logs show the first failure and every 10th, so a dead PLC cannot flood them.

**Bad data stays bad.** The 0xFFFF sentinel decodes to `std::optional` empty and is published
as JSON `null`. The collector never substitutes 0 or the last value. Telling the difference
is the detector's job.

**Signals are handled synchronously.** SIGINT and SIGTERM are blocked before any thread
starts, so every thread inherits the mask, and `main()` collects them with `sigwait()`. That
avoids async signal handlers, which may only call async-signal-safe functions. Shutdown then
runs front to back: stop the poller (it waits for in-flight polls), close the queue (the
publisher drains it), then destructors release the pool, the MQTT client and the library.

**Testing under sanitizers.** `make test-collector` builds the tests twice, once with
AddressSanitizer + UndefinedBehaviorSanitizer and once with ThreadSanitizer, and runs both.
`-Werror` with `-Wall -Wextra -Wpedantic -Wshadow` is on for every target.

## Store-and-forward (M2)

**Policy (Forwarder).** Messages leave in the order they were produced. If the disk holds a
backlog, new readings are appended behind it instead of jumping ahead. While the broker is
ready, the publisher thread replays up to 256 backlog messages per loop iteration, so live
readings still flow and the backlog shrinks steadily. A message is popped from disk only
after `mosquitto_publish` accepted it.

**"Ready" means connected and keeping up.** `MqttPublisher` counts messages handed to
libmosquitto that have no PUBACK yet (the `on_publish` callback decrements the count). At
`mqtt.max_unacked` (default 1000) the sink reports not-ready and new readings go to disk. This
also covers a network partition that TCP has not noticed yet: without the cap, messages would
pile up in libmosquitto's memory until keep-alive timed out.

**On-disk format (DiskBuffer).** It is a directory of append-only segment files
(`seg-<20-digit index>.log`, 4 MiB each), where each record is
`[u32 len][u32 crc32][u16 topic_len][topic][payload]` in little-endian.
- *Segments* make reclaiming space cheap: a fully replayed file is unlinked, and when the
  256 MiB cap is reached the oldest segment is evicted as a whole (counted as
  `readings_dropped_total{reason="buffer_evicted"}`). The segment being written is never evicted.
- *CRC32* makes recovery safe. On startup every segment is scanned, a torn tail left by a
  crash is truncated, and corrupt records are never replayed as garbage.
- *Durability*: each append is a single `write()` syscall, so it survives a process crash
  (page cache). `fsync` runs at most once per `fsync_interval_ms` (1 s), so a power loss can
  cost at most about one second of buffered data, without paying an fsync per message.
- A file descriptor is owned by `UniqueFd` (move-only RAII), the same pattern as the
  `unique_ptr` deleters used for the C libraries.
- The buffer is single-threaded by design: only the publisher thread touches it. Other
  threads see its size only through atomics in `CollectorStats`.

**Delivery guarantee: at-least-once, with one documented gap.**
- *Duplicates are possible.* The read position lives only in memory, so a segment that was
  part-replayed before a crash is replayed again from its start. Consumers de-duplicate on
  `(machine, boot_id, seq)`; `boot_id` (the collector's start time) was added to the payload
  because `seq` restarts on every run.
- *The gap.* A message that libmosquitto accepted but the broker had not yet acknowledged
  lives only in libmosquitto's memory. If the connection drops, libmosquitto resends it after
  reconnecting, so nothing is lost. But if the collector also exits before it reconnects,
  those messages are lost, at most `max_unacked` of them, and the count is logged at
  shutdown. Closing the gap needs write-ahead (append everything to disk first and pop only
  on PUBACK), which costs a disk write per message even when the broker is healthy. That is
  the next step if the guarantee has to be strict. The outage tests check this boundary:
  the probe sees exactly `polls_ok` readings from the run that was restarted.

**Shutdown.** The publisher forwards everything still queued (to MQTT or to disk). If
connected, it tries for up to 3 s to drain the disk backlog and waits up to 5 s for
outstanding PUBACKs. Whatever is left stays on disk and the next run replays it. At startup
the collector waits at most 2 s for the broker and then polls regardless, since nothing is
lost while it is down.

**In-flight window.** libmosquitto sends at most `max_inflight` QoS 1 messages before
waiting for PUBACKs. Its default of 20 capped throughput at about 33k msgs/s in the benchmark
(about 20 ÷ round-trip time). The collector sets 200, which carried the full 80k msgs/s offered.

**Per-process device limit.** libmodbus waits with `select()`, which cannot handle file
descriptors of 1024 or above (glibc aborts the process). With one socket per device, a
collector refuses configs with more than 900 devices. Larger sites shard devices across
several collectors, or the Modbus I/O moves to an epoll-based client.

**Reconnect cap.** libmosquitto reconnects 1 s, 2 s, 4 s, … capped at `reconnect_max_s`
(5 s), not its usual 30 s. After an outage, every second spent waiting to retry is data
held on disk instead of reaching consumers.

## Metrics (M2)

`GET :9464/metrics` (prometheus-cpp 1.3.0, MIT, fetched by CMake and pinned by SHA-256).
`MetricsExporter` is a `prometheus::Collectable`: on each scrape it reads the atomics in
`CollectorStats`, the poller's per-device status and the publisher's connection state. The
core library never depends on Prometheus, and the hot path only increments atomics.

| Metric | Type | Meaning |
|--------|------|---------|
| `plantpulse_polls_total{device,result}` | counter | Polls per device, ok/error |
| `plantpulse_device_up{device}` | gauge | 1 if the device's last poll succeeded |
| `plantpulse_poll_duration_seconds` | histogram | Modbus request round-trip |
| `plantpulse_poll_overruns_total` | counter | Ticks skipped because the device was still busy |
| `plantpulse_readings_dropped_total{reason}` | counter | queue_full, no_buffer, buffer_write_error, buffer_evicted |
| `plantpulse_published_total`, `plantpulse_mqtt_acked_total` | counter | Handed to libmosquitto / acknowledged by the broker |
| `plantpulse_mqtt_connected`, `plantpulse_mqtt_unacked` | gauge | Broker state |
| `plantpulse_buffer_records`, `plantpulse_buffer_bytes` | gauge | Disk backlog |
| `plantpulse_buffer_spilled_total`, `plantpulse_buffer_replayed_total` | counter | Store-and-forward activity |

Counters restart at zero with the process. Prometheus `rate()` handles that.

## Known limits

- The unacknowledged-message gap described above (bounded by `max_unacked`).
- The size cap evicts the oldest data when an outage outlasts the disk budget (about 256 MiB,
  roughly 800k messages at about 320 bytes each). That is deliberate: losing the oldest data
  is better than filling the edge box's disk.
- No TLS or authentication on MQTT yet (M6).
