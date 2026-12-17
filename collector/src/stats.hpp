#pragma once
// Collector counters and gauges, updated lock-free from several threads. Relaxed atomics are
// enough: each value is independent and only read for reporting, never used to synchronise
// other data. metrics_exporter.cpp turns these into Prometheus metrics at scrape time.

#include <atomic>
#include <cstdint>

#include "histogram.hpp"

namespace plantpulse {

struct CollectorStats {
    // Polling
    std::atomic<std::uint64_t> polls_ok{0};
    std::atomic<std::uint64_t> poll_errors{0};
    std::atomic<std::uint64_t> poll_overruns{0};          // tick fired while device still busy
    std::atomic<std::uint64_t> polls_skipped_backoff{0};  // device in reconnect back-off
    std::atomic<std::uint64_t> readings_dropped_queue_full{0};
    std::atomic<std::uint64_t> scheduler_lag_resets{0};   // scheduler fell a whole tick behind
    Histogram poll_duration_seconds{
        {0.0005, 0.001, 0.0025, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0}};

    // Publishing / store-and-forward
    std::atomic<std::uint64_t> published{0};          // accepted by the MQTT client
    std::atomic<std::uint64_t> publish_failed{0};     // dropped (only without a disk buffer)
    std::atomic<std::uint64_t> mqtt_acked{0};         // PUBACK received from the broker
    std::atomic<std::uint64_t> spilled_to_disk{0};    // had to wait on disk
    std::atomic<std::uint64_t> replayed_from_disk{0};
    std::atomic<std::uint64_t> buffer_write_errors{0};  // could not log or send: dropped
    std::atomic<std::uint64_t> buffer_records{0};       // gauge: waiting to be sent
    std::atomic<std::uint64_t> buffer_bytes{0};         // gauge
    std::atomic<std::uint64_t> buffer_evicted{0};       // dropped by the disk size cap
    std::atomic<std::uint64_t> buffer_corrupt{0};       // damage found in the log

    static void inc(std::atomic<std::uint64_t>& c) { c.fetch_add(1, std::memory_order_relaxed); }
};

}  // namespace plantpulse
