# Design note: edge collector (C++20)

## Job

Poll every configured Modbus TCP device on a fixed schedule, decode its registers into
engineering values, and publish one JSON message per poll to MQTT. Keep polling on time even
when a device or the broker misbehaves.

## Shape

```
scheduler thread ──every tick──► ThreadPool ──► poll_device(i) ──► BoundedQueue<Reading> ──► publisher thread ──► MQTT
      (Poller)        one task per idle device     RegisterReader                 (drop + count if full)      (libmosquitto)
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
| `mqtt_publisher.{hpp,cpp}` | RAII over libmosquitto, connection state via callbacks |
| `main.cpp` | Wiring, signal handling, ordered shutdown |

`pp_core` (everything except the two network adapters) has no network dependency. The unit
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

## Known limits (M1)

- With the broker down, readings are dropped and counted (`publish_failed`).
  **M2 adds a disk-backed store-and-forward buffer.**
- `seq` restarts at 0 when the collector restarts. Consumers should key gaps on (machine,
  collector start). M2 may persist it alongside the disk buffer.
- QoS 1 messages still in flight inside libmosquitto at shutdown can be lost. M2 will drain
  them before disconnecting.
- Counters are only logged. **M2 exports them on a Prometheus `/metrics` endpoint.**
