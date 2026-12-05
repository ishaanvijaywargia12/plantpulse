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
};

struct Config {
    std::string site;
    std::chrono::milliseconds poll_interval{1000};
    std::size_t worker_threads = 4;
    std::size_t queue_capacity = 10'000;
    std::chrono::milliseconds modbus_timeout{500};
    MqttConfig mqtt;
    std::vector<DeviceConfig> devices;
};

// Max registers in one Modbus FC3 request (Modbus spec, 125 x 16 bit).
inline constexpr std::uint16_t kMaxRegistersPerRead = 125;

Config parse_config(std::string_view json_text);  // throws ConfigError
Config load_config(const std::filesystem::path& path);  // throws ConfigError

}  // namespace plantpulse
