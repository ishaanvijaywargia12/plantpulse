#pragma once
// RAII wrapper around a libmosquitto client.
//
// libmosquitto runs its own network thread (mosquitto_loop_start). That thread handles
// keep-alives, QoS 1 acknowledgements and automatic reconnects with exponential back-off.
// Our callbacks run on that thread, so they only record the acknowledgement or a flag, and log.
//
// The object registers `this` with libmosquitto as callback user data, so it must stay at
// a fixed address: copying and moving are deleted.

#include <atomic>
#include <chrono>
#include <memory>
#include <string>

#include "ack_window.hpp"
#include "config.hpp"
#include "forwarder.hpp"
#include "stats.hpp"

struct mosquitto;

namespace plantpulse {

// mosquitto_lib_init()/cleanup() must bracket all use of the library. Create exactly one of
// these in main(), before any MqttPublisher, so cleanup runs after every client is gone.
class MosquittoLibrary {
public:
    MosquittoLibrary();
    ~MosquittoLibrary();
    MosquittoLibrary(const MosquittoLibrary&) = delete;
    MosquittoLibrary& operator=(const MosquittoLibrary&) = delete;
};

class MqttPublisher final : public MessageSink {
public:
    // Starts connecting in the background. `stats` must outlive the publisher.
    MqttPublisher(const MqttConfig& config, CollectorStats& stats);
    ~MqttPublisher();

    MqttPublisher(const MqttPublisher&) = delete;
    MqttPublisher& operator=(const MqttPublisher&) = delete;

    // MessageSink. ready(): connected and fewer than max_unacked messages awaiting PUBACK.
    bool ready() const override;
    // Returns false if the broker is not connected or libmosquitto rejects the message.
    bool publish(const std::string& topic, const std::string& payload) override;

    std::uint64_t settled() const override { return acks_.settled(); }

    std::size_t unacked() const { return acks_.size(); }
    // Shutdown helper: wait until every published message has been acknowledged.
    bool wait_for_acks(std::chrono::milliseconds timeout) const;

    bool connected() const { return connected_.load(std::memory_order_acquire); }
    bool wait_connected(std::chrono::milliseconds timeout) const;

private:
    struct ClientDeleter {
        void operator()(mosquitto* m) const noexcept;
    };

    static void on_connect(mosquitto*, void* self, int rc);
    static void on_disconnect(mosquitto*, void* self, int rc);
    static void on_publish(mosquitto*, void* self, int mid);

    MqttConfig config_;
    CollectorStats& stats_;
    std::atomic<bool> connected_{false};
    AckWindow acks_;
    bool loop_started_ = false;
    std::unique_ptr<mosquitto, ClientDeleter> client_;
};

}  // namespace plantpulse
