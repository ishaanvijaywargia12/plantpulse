#include "mqtt_publisher.hpp"

#include <stdexcept>
#include <thread>

#include <mosquitto.h>

#include "log.hpp"

namespace plantpulse {

MosquittoLibrary::MosquittoLibrary() { mosquitto_lib_init(); }
MosquittoLibrary::~MosquittoLibrary() { mosquitto_lib_cleanup(); }

void MqttPublisher::ClientDeleter::operator()(mosquitto* m) const noexcept { mosquitto_destroy(m); }

MqttPublisher::MqttPublisher(const MqttConfig& config)
    : config_(config),
      client_(mosquitto_new(config.client_id.c_str(), /*clean_session=*/true, this)) {
    if (!client_) throw std::runtime_error("mosquitto_new failed");
    mosquitto_connect_callback_set(client_.get(), &MqttPublisher::on_connect);
    mosquitto_disconnect_callback_set(client_.get(), &MqttPublisher::on_disconnect);
    // Reconnect after 1 s, doubling up to 30 s, while the broker is unreachable.
    mosquitto_reconnect_delay_set(client_.get(), 1, 30, /*exponential=*/true);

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

bool MqttPublisher::publish(const std::string& topic, const std::string& payload) {
    if (!connected()) return false;
    const int rc = mosquitto_publish(client_.get(), /*mid=*/nullptr, topic.c_str(),
                                     static_cast<int>(payload.size()), payload.data(),
                                     config_.qos, /*retain=*/false);
    if (rc != MOSQ_ERR_SUCCESS) {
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
