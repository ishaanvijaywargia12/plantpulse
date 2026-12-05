#include <gtest/gtest.h>

#include <filesystem>
#include <random>
#include <vector>

#include "forwarder.hpp"

using namespace plantpulse;
namespace fs = std::filesystem;

namespace {

struct FakeSink final : MessageSink {
    bool up = true;
    std::vector<std::string> delivered;
    bool ready() const override { return up; }
    bool publish(const std::string&, const std::string& payload) override {
        if (!up) return false;
        delivered.push_back(payload);
        return true;
    }
};

struct Fixture : ::testing::Test {
    fs::path dir = fs::temp_directory_path() / ("pp-fwd-test-" + std::to_string(std::random_device{}()));
    ~Fixture() override { fs::remove_all(dir); }
};

std::vector<std::string> range(int from, int to) {
    std::vector<std::string> v;
    for (int i = from; i < to; ++i) v.push_back(std::to_string(i));
    return v;
}

}  // namespace

using ForwarderTest = Fixture;

TEST_F(ForwarderTest, PublishesDirectlyWhenBrokerIsUp) {
    FakeSink sink;
    CollectorStats stats;
    DiskBuffer buffer({dir});
    Forwarder f(sink, &buffer, stats);
    f.handle("t", "1");
    EXPECT_EQ(sink.delivered, range(1, 2));
    EXPECT_TRUE(buffer.empty());
    EXPECT_EQ(stats.spilled_to_disk.load(), 0u);
}

TEST_F(ForwarderTest, OutageSpillsThenReplaysInOrderWithNoLoss) {
    FakeSink sink;
    CollectorStats stats;
    DiskBuffer buffer({dir});
    Forwarder f(sink, &buffer, stats);

    for (int i = 0; i < 3; ++i) f.handle("t", std::to_string(i));  // broker up
    sink.up = false;
    for (int i = 3; i < 10; ++i) f.handle("t", std::to_string(i));  // outage
    EXPECT_EQ(stats.spilled_to_disk.load(), 7u);
    EXPECT_EQ(stats.buffer_records.load(), 7u);

    sink.up = true;
    f.handle("t", "10");  // backlog exists: must queue behind it, not jump ahead
    EXPECT_EQ(sink.delivered, range(0, 3));

    f.drain(1000);
    EXPECT_EQ(sink.delivered, range(0, 11));  // everything, in order
    EXPECT_FALSE(f.backlog());
    EXPECT_EQ(stats.buffer_records.load(), 0u);
    EXPECT_EQ(stats.replayed_from_disk.load(), 8u);
}

TEST_F(ForwarderTest, DrainStopsWhenBrokerDropsAgainAndKeepsTheRest) {
    struct FlakySink final : MessageSink {
        int budget = 2;  // accepts two messages, then fails
        std::vector<std::string> delivered;
        bool ready() const override { return true; }
        bool publish(const std::string&, const std::string& p) override {
            if (budget-- <= 0) return false;
            delivered.push_back(p);
            return true;
        }
    } sink;
    CollectorStats stats;
    DiskBuffer buffer({dir});
    for (int i = 0; i < 5; ++i) buffer.append({"t", std::to_string(i)});
    Forwarder f(sink, &buffer, stats);

    EXPECT_EQ(f.drain(100), 2u);
    EXPECT_EQ(buffer.records(), 3u);  // the failed one was not popped
    EXPECT_EQ(buffer.peek()->payload, "2");
}

TEST_F(ForwarderTest, WithoutBufferFailuresAreCountedAsDropped) {
    FakeSink sink;
    sink.up = false;
    CollectorStats stats;
    Forwarder f(sink, nullptr, stats);
    f.handle("t", "x");
    EXPECT_EQ(stats.publish_failed.load(), 1u);
    EXPECT_EQ(f.drain(10), 0u);
}
