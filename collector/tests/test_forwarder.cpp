#include <gtest/gtest.h>

#include <filesystem>
#include <random>
#include <vector>

#include <unistd.h>

#include "forwarder.hpp"

using namespace plantpulse;
namespace fs = std::filesystem;

namespace {

struct FakeSink final : MessageSink {
    bool up = true;
    bool acks = true;  // false: the broker takes messages but never acknowledges them
    std::uint64_t acked = 0;
    std::vector<std::string> delivered;
    bool ready() const override { return up; }
    std::uint64_t settled() const override { return acked; }
    bool publish(const std::string&, const std::string& payload) override {
        if (!up) return false;
        delivered.push_back(payload);
        if (acks) acked = delivered.size();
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
    EXPECT_EQ(buffer.records(), 1u);  // on disk until the acknowledgement is seen
    f.drain(0);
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
        std::uint64_t settled() const override { return delivered.size(); }
    } sink;
    CollectorStats stats;
    DiskBuffer buffer({dir});
    for (int i = 0; i < 5; ++i) buffer.append({"t", std::to_string(i)});
    Forwarder f(sink, &buffer, stats);

    EXPECT_EQ(f.drain(100), 2u);
    EXPECT_EQ(buffer.unsent(), 3u);  // the failed one was not taken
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

TEST_F(ForwarderTest, KilledWithUnacknowledgedMessagesSendsThemAgain) {
    CollectorStats stats;
    {
        FakeSink sink;
        sink.acks = false;  // a broker that hangs: messages go out, nothing comes back
        DiskBuffer buffer({dir});
        Forwarder f(sink, &buffer, stats);
        for (int i = 0; i < 20; ++i) f.handle("t", std::to_string(i));
        EXPECT_EQ(sink.delivered, range(0, 20));
    }  // killed
    FakeSink sink;
    DiskBuffer buffer({dir});
    Forwarder f(sink, &buffer, stats);
    f.drain(1000);
    EXPECT_EQ(sink.delivered, range(0, 20));
    f.drain(0);
    EXPECT_TRUE(buffer.empty());
}

TEST_F(ForwarderTest, FullDiskStillSendsAndNeverRemovesAnotherMessage) {
    if (::geteuid() == 0) GTEST_SKIP() << "root ignores directory permissions";
    FakeSink sink;
    sink.acks = false;
    CollectorStats stats;
    DiskBuffer buffer({dir});
    Forwarder f(sink, &buffer, stats);
    fs::permissions(dir, fs::perms::owner_read | fs::perms::owner_exec);
    f.handle("t", "0");  // cannot be logged
    fs::permissions(dir, fs::perms::owner_all);
    f.handle("t", "1");
    EXPECT_EQ(sink.delivered, range(0, 2));
    sink.acked = 1;  // only the first, which was never on disk
    f.drain(0);
    EXPECT_EQ(buffer.records(), 1u);
    sink.acked = 2;
    f.drain(0);
    EXPECT_TRUE(buffer.empty());
}
