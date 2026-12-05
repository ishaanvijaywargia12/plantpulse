#include <gtest/gtest.h>

#include <string>

#include "config.hpp"

using namespace plantpulse;

namespace {
// A valid config; tests patch pieces of it to check validation.
std::string make_config(const std::string& devices_json = R"([{"name":"pump-01","host":"sim","port":5020,"profile":"p"}])",
                        const std::string& extra = "") {
    return R"({"site":"s1","poll_interval_ms":250,)" + extra + R"(
      "register_profiles":{"p":{"timestamp_address":0,"counter_address":4,
        "signals":[{"name":"temperature_c","address":10,"scale":0.01},
                   {"name":"speed_rpm","address":13}]}},
      "devices":)" + devices_json + "}";
}
}  // namespace

TEST(Config, ParsesValidConfigWithDefaults) {
    const Config c = parse_config(make_config());
    EXPECT_EQ(c.site, "s1");
    EXPECT_EQ(c.poll_interval.count(), 250);
    EXPECT_EQ(c.worker_threads, 4u);  // default
    EXPECT_EQ(c.mqtt.qos, 1);         // default
    ASSERT_EQ(c.devices.size(), 1u);
    const auto& d = c.devices[0];
    EXPECT_EQ(d.unit_id, 1);
    EXPECT_EQ(d.profile.signals.size(), 2u);
    EXPECT_DOUBLE_EQ(d.profile.signals[1].scale, 1.0);
}

TEST(Config, BlockCoversHeaderAndSignalsInOneRead) {
    const Config c = parse_config(make_config());
    EXPECT_EQ(c.devices[0].profile.block_start(), 0);
    EXPECT_EQ(c.devices[0].profile.block_count(), 14);  // registers 0..13
}

TEST(Config, RejectsInvalidInput) {
    EXPECT_THROW(parse_config("{not json"), ConfigError);
    EXPECT_THROW(parse_config(make_config("[]")), ConfigError);  // no devices
    EXPECT_THROW(parse_config(make_config(
                     R"([{"name":"a","host":"h","profile":"p"},{"name":"a","host":"h","profile":"p"}])")),
                 ConfigError);  // duplicate device
    EXPECT_THROW(parse_config(make_config(R"([{"name":"a","host":"h","profile":"missing"}])")),
                 ConfigError);
    EXPECT_THROW(parse_config(make_config(
                     R"([{"name":"pump-01","host":"sim","profile":"p"}])", R"("mqtt":{"qos":3},)")),
                 ConfigError);
}

TEST(Config, RejectsBlockLargerThanOneModbusRequest) {
    const std::string cfg = R"({"site":"s","register_profiles":{"p":{"signals":[
        {"name":"far","address":200}]}},"devices":[{"name":"a","host":"h","profile":"p"}]})";
    EXPECT_THROW(parse_config(cfg), ConfigError);
}

TEST(Config, RejectsMoreDevicesThanSelectCanHandle) {
    std::string devices = "[";
    for (std::size_t i = 0; i <= kMaxDevicesPerProcess; ++i)
        devices += (i ? "," : "") + std::string(R"({"name":"d)") + std::to_string(i) +
                   R"(","host":"h","profile":"p"})";
    devices += "]";
    EXPECT_THROW(parse_config(make_config(devices)), ConfigError);
}

TEST(Config, RejectsTooFastPolling) {
    std::string cfg = make_config();
    cfg.replace(cfg.find("250"), 3, "5");
    EXPECT_THROW(parse_config(cfg), ConfigError);
}
