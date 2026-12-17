#include "forwarder.hpp"

#include <algorithm>

namespace plantpulse {

Forwarder::Forwarder(MessageSink& sink, DiskBuffer* buffer, CollectorStats& stats,
                     std::chrono::milliseconds fsync_interval)
    : sink_(sink), buffer_(buffer), stats_(stats), fsync_interval_(fsync_interval) {
    if (buffer_ != nullptr) waited_ = buffer_->unsent();  // left by the previous run
    update_gauges();
}

void Forwarder::handle(const std::string& topic, const std::string& payload) {
    const bool can_send = !backlog() && sink_.ready();
    const bool logged = buffer_ != nullptr && buffer_->append({topic, payload});
    if (can_send && sink_.publish(topic, payload)) {
        CollectorStats::inc(stats_.published);
        if (logged)
            in_flight_.push_back(buffer_->take_newest());
        else if (buffer_ != nullptr)
            in_flight_.push_back(std::nullopt);  // disk full: sent without a copy on disk
    } else if (logged) {
        ++waited_;
        CollectorStats::inc(stats_.spilled_to_disk);
    } else {
        CollectorStats::inc(buffer_ == nullptr ? stats_.publish_failed
                                               : stats_.buffer_write_errors);  // dropped
    }
    update_gauges();
}

std::size_t Forwarder::drain(std::size_t max_messages) {
    if (buffer_ == nullptr) return 0;
    remove_acknowledged();
    waited_ = std::min(waited_, buffer_->unsent());  // some may have been evicted
    std::size_t count = 0;
    while (count < max_messages && sink_.ready()) {
        const auto message = buffer_->peek();
        if (!message || !sink_.publish(message->topic, message->payload)) break;
        in_flight_.push_back(buffer_->take());
        ++count;
        CollectorStats::inc(stats_.published);
        if (waited_ > 0) {
            --waited_;
            CollectorStats::inc(stats_.replayed_from_disk);
        }
    }
    update_gauges();
    return count;
}

void Forwarder::remove_acknowledged() {
    std::optional<std::uint64_t> newest;
    for (const auto settled = sink_.settled(); settled_ < settled; ++settled_) {
        if (in_flight_.front()) newest = in_flight_.front();
        in_flight_.pop_front();
    }
    if (newest) buffer_->commit(*newest);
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
    stats_.buffer_records.store(buffer_->unsent(), std::memory_order_relaxed);
    stats_.buffer_bytes.store(buffer_->bytes(), std::memory_order_relaxed);
    stats_.buffer_evicted.store(buffer_->evicted_records(), std::memory_order_relaxed);
    stats_.buffer_corrupt.store(buffer_->corrupt_records(), std::memory_order_relaxed);
}

}  // namespace plantpulse
