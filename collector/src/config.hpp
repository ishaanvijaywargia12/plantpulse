#pragma once
// Collector configuration: plain value types, parsed and validated once at startup.
// Everything downstream can then trust the values (e.g. a register block always fits in
// one Modbus request) instead of re-checking them on every poll.

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace plantpulse {

struct ConfigError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

struct SignalSpec {
    std::string name;
    std::uint16_t address = 0;
    double scale = 1.0;
};

// Where things live in a device's holding registers.
struct RegisterProfile {
    std::uint16_t timestamp_address = 0;  // 4 registers: u64 epoch ms, big-endian words
    std::uint16_t counter_address = 4;    // 1 register: PLC heartbeat counter
    std::vector<SignalSpec> signals;

    // Smallest contiguous block that covers every register above, so one FC3 request
    // per poll fetches everything.
    std::uint16_t block_start() const;
    std::uint16_t block_count() const;
};

struct DeviceConfig {
    std::string name;
    std::string host;
    int port = 502;
    int unit_id = 1;
    RegisterProfile profile;
};

struct MqttConfig {
    std::string host = "localhost";
    int port = 1883;
    std::string client_id = "plantpulse-collector";
    int qos = 1;
    int keepalive_s = 30;
    std::string topic_prefix = "plantpulse";
    // Messages handed to libmosquitto but not yet acknowledged (PUBACK). Beyond this the
    // broker is treated as not ready and new messages go to the disk buffer instead of
    // piling up in memory (e.g. during a network partition that TCP has not noticed yet).
    std::size_t max_unacked = 1000;
    // QoS 1 messages libmosquitto keeps on the wire before waiting for PUBACKs. Its own
    // default is 20, which capped throughput at ~34k msgs/s in the M2 benchmark (about
    // 20 / round-trip time); 200 carried the full 80k msgs/s offered. See RESULTS.md.
    int max_inflight = 200;
    int reconnect_max_s = 5;  // back-off cap between reconnect attempts (starts at 1 s)
};

struct BufferConfig {
    bool enabled = true;
    std::string dir = "/var/lib/plantpulse/buffer";
    std::uint64_t segment_bytes = 4ull << 20;
    std::uint64_t max_bytes = 256ull << 20;
    std::chrono::milliseconds fsync_interval{1000};
};

struct MetricsConfig {
    std::string bind = "0.0.0.0:9464";  // empty disables the endpoint
};

struct Config {
    std::string site;
    std::chrono::milliseconds poll_interval{1000};
    std::size_t worker_threads = 4;
    std::size_t queue_capacity = 10'000;
    std::chrono::milliseconds modbus_timeout{500};
    MqttConfig mqtt;
    BufferConfig buffer;
    MetricsConfig metrics;
    std::vector<DeviceConfig> devices;
};

// Max registers in one Modbus FC3 request (Modbus spec, 125 x 16 bit).
inline constexpr std::uint16_t kMaxRegistersPerRead = 125;

// libmodbus waits on sockets with select(), which cannot handle file descriptors >= 1024
// (FD_SETSIZE); glibc aborts the process if it sees one. Each device holds one socket, and
// the process needs some descriptors of its own (MQTT, metrics, disk buffer, stdio), so
// one collector process is capped well below 1024 devices. Beyond that: shard devices
// across several collectors, or replace libmodbus I/O with an epoll-based client.
inline constexpr std::size_t kMaxDevicesPerProcess = 900;

Config parse_config(std::string_view json_text);  // throws ConfigError
Config load_config(const std::filesystem::path& path);  // throws ConfigError

}  // namespace plantpulse
