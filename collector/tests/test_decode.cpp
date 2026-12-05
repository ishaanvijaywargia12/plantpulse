#include <gtest/gtest.h>

#include <nlohmann/json.hpp>

#include "reading.hpp"

using namespace plantpulse;

namespace {
DeviceConfig test_device() {
    DeviceConfig d;
    d.name = "pump-01";
    d.profile.timestamp_address = 0;
    d.profile.counter_address = 4;
    d.profile.signals = {{"temperature_c", 10, 0.01}, {"speed_rpm", 13, 1.0}};
    return d;
}
}  // namespace

TEST(Decode, ScaledValueAndSentinel) {
    EXPECT_DOUBLE_EQ(*decode_scaled(5524, 0.01), 55.24);
    EXPECT_DOUBLE_EQ(*decode_scaled(0, 0.01), 0.0);
    EXPECT_EQ(decode_scaled(kSensorFault, 0.01), std::nullopt);
}

TEST(Decode, U64BigEndianWordOrder) {
    const std::uint64_t ts = 1'733'400'000'123ULL;
    const std::vector<std::uint16_t> words = {
        static_cast<std::uint16_t>(ts >> 48), static_cast<std::uint16_t>(ts >> 32),
        static_cast<std::uint16_t>(ts >> 16), static_cast<std::uint16_t>(ts)};
    EXPECT_EQ(decode_u64_be(words), ts);
    EXPECT_THROW(decode_u64_be(std::vector<std::uint16_t>{1, 2, 3}), std::invalid_argument);
}

TEST(Decode, BlockToReading) {
    std::vector<std::uint16_t> block(14, 0);
    block[3] = 1000;           // sample_ts_ms = 1000
    block[4] = 77;             // counter
    block[10] = 4321;          // 43.21 C
    block[13] = kSensorFault;  // rpm sensor fault
    const Reading r = decode_block(test_device(), block, 5555);
    EXPECT_EQ(r.machine, "pump-01");
    EXPECT_EQ(r.sample_ts_ms, 1000u);
    EXPECT_EQ(r.sample_counter, 77);
    EXPECT_EQ(r.collected_ts_ms, 5555);
    ASSERT_EQ(r.signals.size(), 2u);
    EXPECT_DOUBLE_EQ(*r.signals[0].value, 43.21);
    EXPECT_EQ(r.signals[1].value, std::nullopt);
}

TEST(Decode, ShortBlockThrows) {
    std::vector<std::uint16_t> block(5, 0);
    EXPECT_THROW(decode_block(test_device(), block, 0), std::out_of_range);
}

TEST(Decode, JsonPayloadAndTopic) {
    Reading r;
    r.machine = "motor-01";
    r.seq = 9;
    r.sample_ts_ms = 1000;
    r.sample_counter = 3;
    r.collected_ts_ms = 1010;
    r.signals = {{"temperature_c", 55.24}, {"vibration_mm_s", std::nullopt}};

    const auto j = nlohmann::json::parse(to_json(r, "blr-plant-1", 1700000000000ULL));
    EXPECT_EQ(j["schema"], 1);
    EXPECT_EQ(j["site"], "blr-plant-1");
    EXPECT_EQ(j["machine"], "motor-01");
    EXPECT_EQ(j["seq"], 9);
    EXPECT_EQ(j["boot_id"], 1700000000000ULL);
    EXPECT_DOUBLE_EQ(j["signals"]["temperature_c"].get<double>(), 55.24);
    EXPECT_TRUE(j["signals"]["vibration_mm_s"].is_null());  // bad quality is null, not 0
    EXPECT_EQ(topic_for("plantpulse", "blr-plant-1", "motor-01"),
              "plantpulse/blr-plant-1/motor-01/telemetry");
}
