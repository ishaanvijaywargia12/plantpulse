// Poller tests use a fake RegisterReader, so they run with no network and no simulator.

#include <gtest/gtest.h>

#include <atomic>
#include <mutex>
#include <thread>

#include "poller.hpp"

using namespace plantpulse;
using namespace std::chrono_literals;

namespace {

// Scriptable fake device. Shared state lives in a struct the test keeps a pointer to,
// because the Poller owns the reader itself.
struct FakeDeviceState {
    std::atomic<bool> fail{false};
    std::atomic<int> reads{0};
    std::atomic<int> resets{0};
    std::atomic<int> concurrent{0};
    std::atomic<int> max_concurrent{0};
    std::chrono::milliseconds delay{0};
    std::uint16_t temperature_raw = 5000;
};

class FakeReader final : public RegisterReader {
public:
    explicit FakeReader(FakeDeviceState& s) : s_(s) {}
    ReadResult read_holding(std::uint16_t, std::uint16_t count) override {
        const int now = s_.concurrent.fetch_add(1) + 1;
        int prev = s_.max_concurrent.load();
        while (prev < now && !s_.max_concurrent.compare_exchange_weak(prev, now)) {
        }
        if (s_.delay.count() > 0) std::this_thread::sleep_for(s_.delay);
        s_.reads.fetch_add(1);
        s_.concurrent.fetch_sub(1);
        if (s_.fail) return {{}, "simulated timeout"};
        std::vector<std::uint16_t> regs(count, 0);
        regs[3] = 1234;  // sample_ts_ms
        regs[10] = s_.temperature_raw;
        regs[13] = 2950;
        return {std::move(regs), ""};
    }
    void reset() override { s_.resets.fetch_add(1); }

private:
    FakeDeviceState& s_;
};

Config two_device_config(std::chrono::milliseconds interval) {
    Config c;
    c.site = "test";
    c.poll_interval = interval;
    RegisterProfile p;
    p.signals = {{"temperature_c", 10, 0.01}, {"speed_rpm", 13, 1.0}};
    c.devices = {{"pump-01", "h", 1, 1, p}, {"motor-01", "h", 2, 1, p}};
    return c;
}

struct Harness {
    explicit Harness(std::chrono::milliseconds interval = 1000ms, std::size_t queue_cap = 100)
        : config(two_device_config(interval)),
          queue(queue_cap),
          pool(4),
          poller(
              config,
              [this](const DeviceConfig& d) {
                  return std::make_unique<FakeReader>(d.name == "pump-01" ? pump : motor);
              },
              pool, queue, stats, [] { return std::int64_t{99}; }) {}

    Config config;
    FakeDeviceState pump, motor;
    CollectorStats stats;
    BoundedQueue<Reading> queue;
    ThreadPool pool;
    Poller poller;  // declared last: destroyed (and stopped) first
};

}  // namespace

TEST(Poller, DecodesAndAssignsPerDeviceSequenceNumbers) {
    Harness h;
    h.poller.poll_device(0);
    h.poller.poll_device(0);
    h.poller.poll_device(1);

    auto a = h.queue.pop(), b = h.queue.pop(), c = h.queue.pop();
    EXPECT_EQ(a->machine, "pump-01");
    EXPECT_EQ(a->seq, 0u);
    EXPECT_EQ(b->seq, 1u);
    EXPECT_EQ(c->machine, "motor-01");
    EXPECT_EQ(c->seq, 0u);  // sequences are per machine
    EXPECT_EQ(a->sample_ts_ms, 1234u);
    EXPECT_EQ(a->collected_ts_ms, 99);
    EXPECT_DOUBLE_EQ(*a->signals[0].value, 50.0);
    EXPECT_EQ(h.stats.polls_ok.load(), 3u);
}

TEST(Poller, FailureResetsConnectionAndBacksOff) {
    Harness h;
    h.pump.fail = true;
    h.poller.poll_device(0);
    EXPECT_EQ(h.stats.poll_errors.load(), 1u);
    EXPECT_EQ(h.pump.resets.load(), 1);

    h.poller.poll_device(0);  // immediately again: inside the 100 ms back-off window
    EXPECT_EQ(h.pump.reads.load(), 1);
    EXPECT_EQ(h.stats.polls_skipped_backoff.load(), 1u);

    h.pump.fail = false;
    std::this_thread::sleep_for(150ms);  // back-off expired
    h.poller.poll_device(0);
    EXPECT_EQ(h.stats.polls_ok.load(), 1u);
    EXPECT_EQ(h.queue.size(), 1u);
}

TEST(Poller, BackoffDoublesAndIsCapped) {
    EXPECT_EQ(Poller::backoff_for(0), 0ms);
    EXPECT_EQ(Poller::backoff_for(1), 100ms);
    EXPECT_EQ(Poller::backoff_for(2), 200ms);
    EXPECT_EQ(Poller::backoff_for(5), 1600ms);
    EXPECT_EQ(Poller::backoff_for(8), 10'000ms);
    EXPECT_EQ(Poller::backoff_for(1000), 10'000ms);
}

TEST(Poller, FullQueueDropsAndCountsInsteadOfBlocking) {
    Harness h(1000ms, /*queue_cap=*/1);
    h.poller.poll_device(0);
    h.poller.poll_device(0);
    EXPECT_EQ(h.queue.size(), 1u);
    EXPECT_EQ(h.stats.readings_dropped_queue_full.load(), 1u);
}

TEST(Poller, ScheduledPollingNeverOverlapsOnOneDevice) {
    // Each read takes 60 ms but ticks come every 20 ms: the poller must skip ticks for a
    // busy device (overruns) rather than run two reads on it at once.
    Harness h(20ms, 1000);
    h.pump.delay = 60ms;
    h.poller.start();
    std::this_thread::sleep_for(400ms);
    h.poller.stop();

    EXPECT_EQ(h.pump.max_concurrent.load(), 1);
    EXPECT_GT(h.stats.poll_overruns.load(), 0u);
    EXPECT_GT(h.motor.reads.load(), h.pump.reads.load());  // the fast device is not held back
}

TEST(Poller, StopIsPromptAndIdempotent) {
    Harness h(10'000ms);  // a long interval: stop() must interrupt the sleep
    h.poller.start();
    std::this_thread::sleep_for(20ms);
    const auto t0 = std::chrono::steady_clock::now();
    h.poller.stop();
    h.poller.stop();
    EXPECT_LT(std::chrono::steady_clock::now() - t0, 500ms);
}
