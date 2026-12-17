#pragma once
// Store-and-forward policy, kept separate from both MQTT and the disk so it can be unit
// tested with fakes.
//
// Every message is written to the log before it is sent, and messages leave in the order they
// were produced.
//
//   handle(m):  append to the log; if nothing older is waiting and the sink is ready, send it
//   drain(n):   remove what the broker has acknowledged, then send up to n waiting messages
//
// A message leaves the log only when the broker has acknowledged it and all before it, so a
// collector killed at any moment sends the rest again after a restart (at-least-once).

#include <chrono>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <optional>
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
    // How many published messages, counted in publish order, are acknowledged with none before
    // them still waiting.
    virtual std::uint64_t settled() const = 0;
};

class Forwarder {
public:
    // `buffer` may be null: store-and-forward disabled, failed publishes are dropped.
    Forwarder(MessageSink& sink, DiskBuffer* buffer, CollectorStats& stats,
              std::chrono::milliseconds fsync_interval = std::chrono::milliseconds(1000));

    void handle(const std::string& topic, const std::string& payload);
    std::size_t drain(std::size_t max_messages);  // returns how many were sent
    void maybe_sync();                             // fsync at most once per interval
    bool backlog() const { return buffer_ && buffer_->unsent() > 0; }

private:
    void remove_acknowledged();
    void update_gauges();

    MessageSink& sink_;
    DiskBuffer* buffer_;
    CollectorStats& stats_;
    std::chrono::milliseconds fsync_interval_;
    // Log ids of sent messages, in publish order; nullopt for one that could not be logged.
    std::deque<std::optional<std::uint64_t>> in_flight_;
    std::uint64_t settled_ = 0;            // how many the sink had settled when last asked
    std::uint64_t waited_ = 0;             // messages still to send that had to wait
    std::chrono::steady_clock::time_point last_sync_ = std::chrono::steady_clock::now();
};

}  // namespace plantpulse
