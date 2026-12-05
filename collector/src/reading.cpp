#include "reading.hpp"

#include <stdexcept>

#include <nlohmann/json.hpp>

namespace plantpulse {

std::optional<double> decode_scaled(std::uint16_t raw, double scale) {
    if (raw == kSensorFault) return std::nullopt;
    return raw * scale;
}

std::uint64_t decode_u64_be(std::span<const std::uint16_t> words) {
    if (words.size() != 4) throw std::invalid_argument("decode_u64_be needs exactly 4 words");
    std::uint64_t value = 0;
    for (std::uint16_t w : words) value = (value << 16) | w;
    return value;
}

Reading decode_block(const DeviceConfig& device, std::span<const std::uint16_t> block,
                     std::int64_t collected_ts_ms) {
    const auto& profile = device.profile;
    if (block.size() < profile.block_count())
        throw std::out_of_range("register block shorter than profile for " + device.name);
    const auto start = profile.block_start();
    // Index relative to the start of the block. span::subspan/operator[] are unchecked, so
    // the size check above is what makes these accesses safe.
    auto at = [&](std::uint16_t address) { return block[address - start]; };

    Reading r;
    r.machine = device.name;
    r.sample_ts_ms = decode_u64_be(block.subspan(profile.timestamp_address - start, 4));
    r.sample_counter = at(profile.counter_address);
    r.collected_ts_ms = collected_ts_ms;
    r.signals.reserve(profile.signals.size());
    for (const auto& s : profile.signals)
        r.signals.push_back({s.name, decode_scaled(at(s.address), s.scale)});
    return r;
}

std::string to_json(const Reading& reading, std::string_view site, std::uint64_t boot_id) {
    nlohmann::json signals = nlohmann::json::object();
    for (const auto& s : reading.signals)
        signals[s.name] = s.value ? nlohmann::json(*s.value) : nlohmann::json(nullptr);
    const nlohmann::json j = {
        {"schema", 1},
        {"site", site},
        {"machine", reading.machine},
        {"boot_id", boot_id},
        {"seq", reading.seq},
        {"sample_ts_ms", reading.sample_ts_ms},
        {"sample_counter", reading.sample_counter},
        {"collected_ts_ms", reading.collected_ts_ms},
        {"signals", std::move(signals)},
    };
    return j.dump();
}

std::string topic_for(std::string_view prefix, std::string_view site, std::string_view machine) {
    std::string topic;
    topic.reserve(prefix.size() + site.size() + machine.size() + 12);
    topic.append(prefix).append("/").append(site).append("/").append(machine).append("/telemetry");
    return topic;
}

}  // namespace plantpulse
