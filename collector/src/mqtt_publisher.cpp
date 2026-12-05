#include "mqtt_publisher.hpp"

#include <algorithm>
#include <stdexcept>
#include <thread>

#include <mosquitto.h>

#include "log.hpp"

namespace plantpulse {

MosquittoLibrary::MosquittoLibrary() { mosquitto_lib_init(); }
MosquittoLibrary::~MosquittoLibrary() { mosquitto_lib_cleanup(); }

void MqttPublisher::ClientDeleter::operator()(mosquitto* m) const noexcept { mosquitto_destroy(m); }

MqttPublisher::MqttPublisher(const MqttConfig& config, CollectorStats& stats)
    : config_(config),
      stats_(stats),
      client_(mosquitto_new(config.client_id.c_str(), /*clean_session=*/true, this)) {
    if (!client_) throw std::runtime_error("mosquitto_new failed");
    mosquitto_connect_callback_set(client_.get(), &MqttPublisher::on_connect);
    mosquitto_disconnect_callback_set(client_.get(), &MqttPublisher::on_disconnect);
    // Fires when a QoS 1 message gets its PUBACK (for QoS 0: once it is written to the socket).
    mosquitto_publish_callback_set(client_.get(), &MqttPublisher::on_publish);
    mosquitto_max_inflight_messages_set(client_.get(),
                                        static_cast<unsigned>(std::max(1, config_.max_inflight)));
    // Reconnect after 1 s, doubling up to reconnect_max_s, while the broker is unreachable.
    // A low cap matters: after an outage, every second spent waiting to retry is a second
    // of data sitting on disk instead of reaching the broker.
    mosquitto_reconnect_delay_set(client_.get(), 1,
                                  static_cast<unsigned>(std::max(1, config_.reconnect_max_s)),
                                  /*exponential=*/true);

    // connect_async records host/port and starts connecting. If the broker is not up yet
    // this fails, but the network thread started below keeps retrying, so a collector that
    // starts before its broker still connects once the broker appears.
    const int rc = mosquitto_connect_async(client_.get(), config_.host.c_str(), config_.port,
                                           config_.keepalive_s);
    if (rc != MOSQ_ERR_SUCCESS)
        log::warn("mqtt initial connect to {}:{} failed ({}), will keep retrying", config_.host,
                  config_.port, mosquitto_strerror(rc));
    if (mosquitto_loop_start(client_.get()) != MOSQ_ERR_SUCCESS)
        throw std::runtime_error("mosquitto_loop_start failed");
    loop_started_ = true;
}

MqttPublisher::~MqttPublisher() {
    // Order matters: disconnect cleanly, stop the network thread, then the unique_ptr
    // destroys the client. Destroying first would pull the client out from under the thread.
    mosquitto_disconnect(client_.get());
    if (loop_started_) mosquitto_loop_stop(client_.get(), /*force=*/false);
}

bool MqttPublisher::ready() const {
    return connected() && unacked() < config_.max_unacked;
}

bool MqttPublisher::publish(const std::string& topic, const std::string& payload) {
    if (!connected()) return false;
    // Count before handing the message over: on_publish can run on the network thread
    // before mosquitto_publish even returns, and the counter must never go below zero.
    unacked_.fetch_add(1, std::memory_order_relaxed);
    const int rc = mosquitto_publish(client_.get(), /*mid=*/nullptr, topic.c_str(),
                                     static_cast<int>(payload.size()), payload.data(),
                                     config_.qos, /*retain=*/false);
    if (rc != MOSQ_ERR_SUCCESS) {
        unacked_.fetch_sub(1, std::memory_order_relaxed);
        log::debug("mqtt publish failed: {}", mosquitto_strerror(rc));
        return false;
    }
    return true;
}

bool MqttPublisher::wait_connected(std::chrono::milliseconds timeout) const {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    while (!connected()) {
        if (std::chrono::steady_clock::now() >= deadline) return false;
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    return true;
}

bool MqttPublisher::wait_for_acks(std::chrono::milliseconds timeout) const {
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    while (unacked() > 0) {
        if (std::chrono::steady_clock::now() >= deadline) return false;
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
    }
    return true;
}

void MqttPublisher::on_publish(mosquitto*, void* self, int) {
    auto* p = static_cast<MqttPublisher*>(self);
    p->unacked_.fetch_sub(1, std::memory_order_relaxed);
    CollectorStats::inc(p->stats_.mqtt_acked);
}

void MqttPublisher::on_connect(mosquitto*, void* self, int rc) {
    auto* p = static_cast<MqttPublisher*>(self);
    if (rc == 0) {
        p->connected_.store(true, std::memory_order_release);
        log::info("mqtt connected to {}:{}", p->config_.host, p->config_.port);
    } else {
        log::warn("mqtt connect refused: {}", mosquitto_connack_string(rc));
    }
}

void MqttPublisher::on_disconnect(mosquitto*, void* self, int rc) {
    auto* p = static_cast<MqttPublisher*>(self);
    p->connected_.store(false, std::memory_order_release);
    if (rc != 0) log::warn("mqtt connection lost (rc={}), reconnecting", rc);
}

}  // namespace plantpulse
