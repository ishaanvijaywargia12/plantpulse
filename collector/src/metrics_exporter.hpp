#pragma once
// Prometheus /metrics endpoint.
//
// The rest of the collector keeps its numbers in plain atomics (CollectorStats) and knows
// nothing about Prometheus. This adapter is a prometheus-cpp Collectable: on each scrape it
// reads those atomics and builds metric families. Nothing is copied on the hot path, and
// the Prometheus dependency stays in the I/O layer.

#include <cstddef>
#include <functional>
#include <memory>
#include <string>
#include <vector>

#include "poller.hpp"
#include "stats.hpp"

namespace prometheus {
class Exposer;
class Collectable;
}  // namespace prometheus

namespace plantpulse {

struct MetricsSources {
    const CollectorStats* stats = nullptr;
    std::function<std::vector<Poller::DeviceStatus>()> devices;
    std::function<bool()> mqtt_connected;
    std::function<std::size_t()> mqtt_unacked;
    std::function<std::size_t()> queue_depth;
};

class MetricsExporter {
public:
    // Starts an HTTP server on `bind` (e.g. "0.0.0.0:9464") serving GET /metrics.
    // Throws if the address cannot be bound. Every source must outlive the exporter.
    MetricsExporter(const std::string& bind, MetricsSources sources);
    ~MetricsExporter();

    MetricsExporter(const MetricsExporter&) = delete;
    MetricsExporter& operator=(const MetricsExporter&) = delete;

private:
    std::shared_ptr<prometheus::Collectable> collectable_;
    std::unique_ptr<prometheus::Exposer> exposer_;  // declared last: stops serving first
};

}  // namespace plantpulse
