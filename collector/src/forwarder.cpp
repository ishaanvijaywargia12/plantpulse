#include "forwarder.hpp"

namespace plantpulse {

Forwarder::Forwarder(MessageSink& sink, DiskBuffer* buffer, CollectorStats& stats,
                     std::chrono::milliseconds fsync_interval)
    : sink_(sink), buffer_(buffer), stats_(stats), fsync_interval_(fsync_interval) {
    update_gauges();
}

void Forwarder::handle(const std::string& topic, const std::string& payload) {
    const bool direct_allowed = !backlog() && sink_.ready();
    if (direct_allowed && sink_.publish(topic, payload)) {
        CollectorStats::inc(stats_.published);
        return;
    }
    if (buffer_ == nullptr) {
        CollectorStats::inc(stats_.publish_failed);  // no store-and-forward: dropped
        return;
    }
    if (buffer_->append({topic, payload}))
        CollectorStats::inc(stats_.spilled_to_disk);
    else
        CollectorStats::inc(stats_.buffer_write_errors);  // disk full or I/O error: dropped
    update_gauges();
}

std::size_t Forwarder::drain(std::size_t max_messages) {
    if (buffer_ == nullptr) return 0;
    std::size_t sent = 0;
    while (sent < max_messages && sink_.ready()) {
        auto message = buffer_->peek();
        if (!message) break;
        if (!sink_.publish(message->topic, message->payload)) break;  // keep it on disk
        buffer_->pop();
        ++sent;
        CollectorStats::inc(stats_.published);
        CollectorStats::inc(stats_.replayed_from_disk);
    }
    if (sent > 0) update_gauges();
    return sent;
}

void Forwarder::maybe_sync() {
    if (buffer_ == nullptr) return;
    const auto now = std::chrono::steady_clock::now();
    if (now - last_sync_ >= fsync_interval_) {
        buffer_->sync();
        last_sync_ = now;
    }
}

void Forwarder::update_gauges() {
    // The buffer belongs to the publisher thread; these atomics are how other threads
    // (the metrics endpoint) see its state.
    if (buffer_ == nullptr) return;
    stats_.buffer_records.store(buffer_->records(), std::memory_order_relaxed);
    stats_.buffer_bytes.store(buffer_->bytes(), std::memory_order_relaxed);
    stats_.buffer_evicted.store(buffer_->evicted_records(), std::memory_order_relaxed);
}

}  // namespace plantpulse
