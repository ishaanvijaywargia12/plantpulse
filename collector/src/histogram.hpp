#pragma once
// Fixed-bucket histogram with lock-free observe(), in Prometheus's shape (cumulative
// buckets, count, sum). Lives in the core library so polling code does not depend on the
// Prometheus client; the exporter reads snapshot() at scrape time.
//
// A snapshot is not taken atomically across buckets, so a scrape racing with observe() can
// be off by one observation. Prometheus tolerates that; nothing here needs to be exact.

#include <atomic>
#include <cstdint>
#include <memory>
#include <vector>

namespace plantpulse {

class Histogram {
public:
    explicit Histogram(std::vector<double> upper_bounds);

    void observe(double value);

    struct Snapshot {
        std::vector<std::uint64_t> cumulative;  // one per upper bound, then +Inf
        std::uint64_t count = 0;
        double sum = 0;
    };
    Snapshot snapshot() const;
    const std::vector<double>& upper_bounds() const { return bounds_; }

private:
    std::vector<double> bounds_;
    // std::atomic cannot live in a resizable vector (not movable), so a fixed array it is.
    std::unique_ptr<std::atomic<std::uint64_t>[]> buckets_;  // non-cumulative, + overflow
    std::atomic<double> sum_{0.0};
};

}  // namespace plantpulse
