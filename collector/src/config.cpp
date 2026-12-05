#include "config.hpp"

#include <algorithm>
#include <fstream>
#include <map>
#include <set>
#include <sstream>

#include <nlohmann/json.hpp>

namespace plantpulse {
namespace {
using nlohmann::json;

template <class T>
T get_or(const json& j, const char* key, T fallback) {
    return j.contains(key) ? j.at(key).get<T>() : fallback;
}

RegisterProfile parse_profile(const json& j) {
    RegisterProfile p;
    p.timestamp_address = get_or<std::uint16_t>(j, "timestamp_address", 0);
    p.counter_address = get_or<std::uint16_t>(j, "counter_address", 4);
    std::set<std::string> names;
    for (const auto& s : j.at("signals")) {
        SignalSpec spec{s.at("name").get<std::string>(), s.at("address").get<std::uint16_t>(),
                        get_or<double>(s, "scale", 1.0)};
        if (!names.insert(spec.name).second) throw ConfigError("duplicate signal " + spec.name);
        if (spec.scale <= 0) throw ConfigError("scale must be positive for " + spec.name);
        p.signals.push_back(std::move(spec));
    }
    if (p.signals.empty()) throw ConfigError("register profile has no signals");
    if (p.block_count() > kMaxRegistersPerRead)
        throw ConfigError("register profile spans more than 125 registers");
    return p;
}

Config parse(const json& root) {
    Config cfg;
    cfg.site = root.at("site").get<std::string>();
    cfg.poll_interval = std::chrono::milliseconds(get_or<int>(root, "poll_interval_ms", 1000));
    cfg.worker_threads = get_or<std::size_t>(root, "worker_threads", 4);
    cfg.queue_capacity = get_or<std::size_t>(root, "queue_capacity", 10'000);
    if (root.contains("modbus"))
        cfg.modbus_timeout =
            std::chrono::milliseconds(get_or<int>(root.at("modbus"), "response_timeout_ms", 500));

    if (root.contains("mqtt")) {
        const auto& m = root.at("mqtt");
        cfg.mqtt.host = get_or<std::string>(m, "host", cfg.mqtt.host);
        cfg.mqtt.port = get_or<int>(m, "port", cfg.mqtt.port);
        cfg.mqtt.client_id = get_or<std::string>(m, "client_id", cfg.mqtt.client_id);
        cfg.mqtt.qos = get_or<int>(m, "qos", cfg.mqtt.qos);
        cfg.mqtt.keepalive_s = get_or<int>(m, "keepalive_s", cfg.mqtt.keepalive_s);
        cfg.mqtt.topic_prefix = get_or<std::string>(m, "topic_prefix", cfg.mqtt.topic_prefix);
        cfg.mqtt.max_unacked = get_or<std::size_t>(m, "max_unacked", cfg.mqtt.max_unacked);
        cfg.mqtt.reconnect_max_s = get_or<int>(m, "reconnect_max_s", cfg.mqtt.reconnect_max_s);
        cfg.mqtt.max_inflight = get_or<int>(m, "max_inflight", cfg.mqtt.max_inflight);
    }
    if (root.contains("buffer")) {
        const auto& b = root.at("buffer");
        cfg.buffer.enabled = get_or<bool>(b, "enabled", cfg.buffer.enabled);
        cfg.buffer.dir = get_or<std::string>(b, "dir", cfg.buffer.dir);
        cfg.buffer.segment_bytes = get_or<std::uint64_t>(b, "segment_bytes", cfg.buffer.segment_bytes);
        cfg.buffer.max_bytes = get_or<std::uint64_t>(b, "max_bytes", cfg.buffer.max_bytes);
        cfg.buffer.fsync_interval =
            std::chrono::milliseconds(get_or<int>(b, "fsync_interval_ms", 1000));
    }
    if (root.contains("metrics"))
        cfg.metrics.bind = get_or<std::string>(root.at("metrics"), "bind", cfg.metrics.bind);

    std::map<std::string, RegisterProfile> profiles;
    for (const auto& [name, body] : root.at("register_profiles").items())
        profiles.emplace(name, parse_profile(body));

    std::set<std::string> device_names;
    for (const auto& d : root.at("devices")) {
        DeviceConfig dev;
        dev.name = d.at("name").get<std::string>();
        dev.host = d.at("host").get<std::string>();
        dev.port = get_or<int>(d, "port", 502);
        dev.unit_id = get_or<int>(d, "unit_id", 1);
        const auto profile_name = d.at("profile").get<std::string>();
        const auto it = profiles.find(profile_name);
        if (it == profiles.end()) throw ConfigError("unknown profile " + profile_name);
        dev.profile = it->second;  // copied: each device owns its own (small) profile
        if (!device_names.insert(dev.name).second)
            throw ConfigError("duplicate device " + dev.name);
        cfg.devices.push_back(std::move(dev));
    }

    // Validate once here so the rest of the code can rely on these invariants.
    if (cfg.site.empty()) throw ConfigError("site must not be empty");
    if (cfg.devices.empty()) throw ConfigError("no devices configured");
    if (cfg.devices.size() > kMaxDevicesPerProcess)
        throw ConfigError("too many devices for one collector (libmodbus select() limit); shard them");
    if (cfg.poll_interval < std::chrono::milliseconds(10))
        throw ConfigError("poll_interval_ms must be >= 10");
    if (cfg.worker_threads == 0) throw ConfigError("worker_threads must be >= 1");
    if (cfg.queue_capacity == 0) throw ConfigError("queue_capacity must be >= 1");
    if (cfg.mqtt.qos < 0 || cfg.mqtt.qos > 2) throw ConfigError("mqtt.qos must be 0, 1 or 2");
    if (cfg.mqtt.max_unacked == 0) throw ConfigError("mqtt.max_unacked must be >= 1");
    if (cfg.buffer.enabled) {
        if (cfg.buffer.segment_bytes < 4096) throw ConfigError("buffer.segment_bytes must be >= 4096");
        // The cap must leave room for at least one finished segment plus the one being written.
        if (cfg.buffer.max_bytes < 2 * cfg.buffer.segment_bytes)
            throw ConfigError("buffer.max_bytes must be >= 2 * buffer.segment_bytes");
    }
    return cfg;
}
}  // namespace

std::uint16_t RegisterProfile::block_start() const {
    std::uint16_t lo = std::min(timestamp_address, counter_address);
    for (const auto& s : signals) lo = std::min(lo, s.address);
    return lo;
}

std::uint16_t RegisterProfile::block_count() const {
    unsigned hi = std::max<unsigned>(timestamp_address + 3u, counter_address);
    for (const auto& s : signals) hi = std::max<unsigned>(hi, s.address);
    return static_cast<std::uint16_t>(hi - block_start() + 1);
}

Config parse_config(std::string_view json_text) {
    try {
        return parse(json::parse(json_text));
    } catch (const json::exception& e) {
        // Normalise library exceptions into our own type so callers handle one error kind.
        throw ConfigError(std::string("invalid config: ") + e.what());
    }
}

Config load_config(const std::filesystem::path& path) {
    std::ifstream in(path);
    if (!in) throw ConfigError("cannot open config file " + path.string());
    std::ostringstream buf;
    buf << in.rdbuf();
    return parse_config(buf.str());
}

}  // namespace plantpulse
