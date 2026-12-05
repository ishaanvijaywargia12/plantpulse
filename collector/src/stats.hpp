#pragma once
// Collector counters, updated lock-free from several threads. Relaxed atomics are enough:
// each counter is independent and only read for reporting, never used to synchronise data.
// M2 exports these as Prometheus metrics.

#include <atomic>
#include <cstdint>

namespace plantpulse {

struct CollectorStats {
    std::atomic<std::uint64_t> polls_ok{0};
    std::atomic<std::uint64_t> poll_errors{0};
    std::atomic<std::uint64_t> poll_overruns{0};         // tick fired while device still busy
    std::atomic<std::uint64_t> polls_skipped_backoff{0};  // device in reconnect back-off
    std::atomic<std::uint64_t> readings_dropped_queue_full{0};
    std::atomic<std::uint64_t> published{0};
    std::atomic<std::uint64_t> publish_failed{0};
    std::atomic<std::uint64_t> scheduler_lag_resets{0};  // scheduler fell a whole tick behind

    static void inc(std::atomic<std::uint64_t>& c) { c.fetch_add(1, std::memory_order_relaxed); }
};

}  // namespace plantpulse
