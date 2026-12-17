#include "metrics_exporter.hpp"

#include <prometheus/collectable.h>
#include <prometheus/exposer.h>
#include <prometheus/metric_family.h>

namespace plantpulse {
namespace {

using prometheus::ClientMetric;
using prometheus::MetricFamily;
using prometheus::MetricType;

double load(const std::atomic<std::uint64_t>& a) {
    return static_cast<double>(a.load(std::memory_order_relaxed));
}

MetricFamily single(std::string name, std::string help, MetricType type, double value) {
    ClientMetric m;
    if (type == MetricType::Counter) m.counter.value = value;
    else m.gauge.value = value;
    return MetricFamily{std::move(name), std::move(help), type, {std::move(m)}};
}

class StatsCollectable final : public prometheus::Collectable {
public:
    explicit StatsCollectable(MetricsSources s) : s_(std::move(s)) {}

    std::vector<MetricFamily> Collect() const override {
        const CollectorStats& st = *s_.stats;
        std::vector<MetricFamily> out;
        const auto C = MetricType::Counter;
        const auto G = MetricType::Gauge;

        // Per-device polling health.
        MetricFamily polls{"plantpulse_polls_total", "Modbus polls by device and result", C, {}};
        MetricFamily up{"plantpulse_device_up", "1 if the last poll of the device succeeded", G, {}};
        for (const auto& d : s_.devices()) {
            ClientMetric ok, err, u;
            ok.label = {{"device", d.name}, {"result", "ok"}};
            ok.counter.value = static_cast<double>(d.polls_ok);
            err.label = {{"device", d.name}, {"result", "error"}};
            err.counter.value = static_cast<double>(d.poll_errors);
            u.label = {{"device", d.name}};
            u.gauge.value = d.up ? 1.0 : 0.0;
            polls.metric.push_back(std::move(ok));
            polls.metric.push_back(std::move(err));
            up.metric.push_back(std::move(u));
        }
        out.push_back(std::move(polls));
        out.push_back(std::move(up));

        out.push_back(single("plantpulse_poll_overruns_total",
                             "Ticks skipped because the device's previous poll was still running",
                             C, load(st.poll_overruns)));
        out.push_back(single("plantpulse_polls_skipped_backoff_total",
                             "Ticks skipped while a failed device was backing off", C,
                             load(st.polls_skipped_backoff)));
        out.push_back(single("plantpulse_scheduler_lag_resets_total",
                             "Times the scheduler fell a whole tick behind and re-anchored", C,
                             load(st.scheduler_lag_resets)));

        MetricFamily dropped{"plantpulse_readings_dropped_total", "Readings lost, by reason", C, {}};
        for (auto [reason, value] :
             {std::pair{"queue_full", load(st.readings_dropped_queue_full)},
              std::pair{"no_buffer", load(st.publish_failed)},
              std::pair{"buffer_write_error", load(st.buffer_write_errors)},
              std::pair{"buffer_evicted", load(st.buffer_evicted)}}) {
            ClientMetric m;
            m.label = {{"reason", reason}};
            m.counter.value = value;
            dropped.metric.push_back(std::move(m));
        }
        out.push_back(std::move(dropped));

        out.push_back(single("plantpulse_published_total",
                             "Messages handed to the MQTT client (direct + replayed)", C,
                             load(st.published)));
        out.push_back(single("plantpulse_mqtt_acked_total",
                             "Messages acknowledged by the broker (PUBACK)", C, load(st.mqtt_acked)));
        out.push_back(single("plantpulse_mqtt_connected", "1 while connected to the broker", G,
                             s_.mqtt_connected() ? 1.0 : 0.0));
        out.push_back(single("plantpulse_mqtt_unacked", "Messages awaiting PUBACK", G,
                             static_cast<double>(s_.mqtt_unacked())));
        out.push_back(single("plantpulse_queue_depth", "Readings waiting for the publisher", G,
                             static_cast<double>(s_.queue_depth())));
        out.push_back(single("plantpulse_buffer_spilled_total",
                             "Messages that had to wait on disk", C, load(st.spilled_to_disk)));
        out.push_back(single("plantpulse_buffer_corrupt_total",
                             "Damaged places found in the disk buffer", C,
                             load(st.buffer_corrupt)));
        out.push_back(single("plantpulse_buffer_replayed_total",
                             "Messages replayed from the disk buffer", C,
                             load(st.replayed_from_disk)));
        out.push_back(single("plantpulse_buffer_records", "Messages on disk waiting to be sent", G,
                             load(st.buffer_records)));
        out.push_back(single("plantpulse_buffer_bytes", "Disk buffer size in bytes", G,
                             load(st.buffer_bytes)));

        // Histogram: cumulative buckets; the serializer adds the +Inf bucket from count.
        const auto snap = st.poll_duration_seconds.snapshot();
        const auto& bounds = st.poll_duration_seconds.upper_bounds();
        ClientMetric h;
        h.histogram.sample_count = snap.count;
        h.histogram.sample_sum = snap.sum;
        for (std::size_t i = 0; i < bounds.size(); ++i)
            h.histogram.bucket.push_back({snap.cumulative[i], bounds[i]});
        out.push_back(MetricFamily{"plantpulse_poll_duration_seconds",
                                   "Modbus request round-trip time", MetricType::Histogram,
                                   {std::move(h)}});
        return out;
    }

private:
    MetricsSources s_;
};

}  // namespace

MetricsExporter::MetricsExporter(const std::string& bind, MetricsSources sources)
    : collectable_(std::make_shared<StatsCollectable>(std::move(sources))),
      exposer_(std::make_unique<prometheus::Exposer>(bind)) {
    // The exposer holds only a weak_ptr; we own the collectable for as long as we live.
    exposer_->RegisterCollectable(collectable_);
}

MetricsExporter::~MetricsExporter() = default;

}  // namespace plantpulse
