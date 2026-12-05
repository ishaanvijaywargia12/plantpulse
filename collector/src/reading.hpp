#pragma once
// A Reading is one decoded poll of one device: the unit that flows from pollers, through
// the queue, to the MQTT publisher. It is a plain value type and is moved, not copied,
// through the pipeline.

#include <cstdint>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <vector>

#include "config.hpp"

namespace plantpulse {

// Raw register value a PLC uses to say "sensor fault". Decoded as "no value".
inline constexpr std::uint16_t kSensorFault = 0xFFFF;

struct SignalValue {
    std::string name;
    std::optional<double> value;  // nullopt = bad quality; never replaced with a guess
};

struct Reading {
    std::string machine;
    std::uint64_t seq = 0;               // per-machine publish sequence, for gap detection
    std::uint64_t sample_ts_ms = 0;      // PLC sample time from the registers
    std::uint16_t sample_counter = 0;    // PLC heartbeat
    std::int64_t collected_ts_ms = 0;    // when the collector got the response
    std::vector<SignalValue> signals;
};

// Pure decoding helpers (no I/O), unit-tested in tests/test_decode.cpp.
std::optional<double> decode_scaled(std::uint16_t raw, double scale);
std::uint64_t decode_u64_be(std::span<const std::uint16_t> words);  // expects 4 words

// Decode a register block that starts at profile.block_start(). Throws std::out_of_range
// if the block is shorter than the profile needs.
Reading decode_block(const DeviceConfig& device, std::span<const std::uint16_t> block,
                     std::int64_t collected_ts_ms);

// boot_id identifies one collector run (its start time, epoch ms). seq restarts at 0 on
// every run, so (machine, boot_id, seq) is the unique key consumers can de-duplicate on.
std::string to_json(const Reading& reading, std::string_view site, std::uint64_t boot_id);
std::string topic_for(std::string_view prefix, std::string_view site, std::string_view machine);

}  // namespace plantpulse
