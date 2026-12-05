#pragma once
// Store-and-forward policy, kept separate from both MQTT and the disk so it can be unit
// tested with fakes.
//
// Invariant: messages leave in the order they were produced. So while anything is waiting
// on disk, new messages go to disk too (behind it), never straight to the broker.
//
//   handle(m):  disk empty and sink ready -> publish directly
//               otherwise                 -> append to disk
//   drain(n):   while sink ready, publish the oldest disk message, then pop it
//
// A message is popped from disk only after the sink accepted it (at-least-once).

#include <chrono>
#include <cstddef>
#include <string>

#include "disk_buffer.hpp"
#include "stats.hpp"

namespace plantpulse {

class MessageSink {
public:
    virtual ~MessageSink() = default;
    // True if a publish now is expected to succeed (connected, and not too many messages
    // waiting for acknowledgement).
    virtual bool ready() const = 0;
    virtual bool publish(const std::string& topic, const std::string& payload) = 0;
};

class Forwarder {
public:
    // `buffer` may be null: store-and-forward disabled, failed publishes are dropped.
    Forwarder(MessageSink& sink, DiskBuffer* buffer, CollectorStats& stats,
              std::chrono::milliseconds fsync_interval = std::chrono::milliseconds(1000));

    void handle(const std::string& topic, const std::string& payload);
    std::size_t drain(std::size_t max_messages);  // returns how many were replayed
    void maybe_sync();                             // fsync at most once per interval
    bool backlog() const { return buffer_ && !buffer_->empty(); }

private:
    void update_gauges();

    MessageSink& sink_;
    DiskBuffer* buffer_;
    CollectorStats& stats_;
    std::chrono::milliseconds fsync_interval_;
    std::chrono::steady_clock::time_point last_sync_ = std::chrono::steady_clock::now();
};

}  // namespace plantpulse
