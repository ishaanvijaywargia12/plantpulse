#pragma once
// Poll scheduler.
//
// One scheduler thread ticks every poll_interval and hands each device's poll to the
// thread pool. Rules:
//   * At most one poll per device is in flight. A device has one connection that is not
//     thread-safe, and stacking up late polls would only grow a backlog. If a tick finds
//     the device still busy, the tick is skipped and counted as an overrun.
//   * Ticks are scheduled against absolute time (next += interval), so the poll rate does
//     not drift by however long each loop iteration takes.
//   * A device that fails backs off exponentially (100 ms .. 10 s) before reconnecting, so
//     a dead PLC does not get hammered with connection attempts.

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include "bounded_queue.hpp"
#include "config.hpp"
#include "reading.hpp"
#include "register_reader.hpp"
#include "stats.hpp"
#include "thread_pool.hpp"

namespace plantpulse {

class Poller {
public:
    using ReaderFactory = std::function<std::unique_ptr<RegisterReader>(const DeviceConfig&)>;
    using WallClock = std::function<std::int64_t()>;  // epoch ms; injectable for tests

    Poller(const Config& config, ReaderFactory make_reader, ThreadPool& pool,
           BoundedQueue<Reading>& out, CollectorStats& stats, WallClock wall_clock = {});
    ~Poller();  // stops the scheduler

    Poller(const Poller&) = delete;
    Poller& operator=(const Poller&) = delete;

    void start();
    void stop();  // idempotent; returns once the scheduler thread has exited

    // Poll one device synchronously. Public so tests can drive polling deterministically.
    void poll_device(std::size_t index);

    std::size_t device_count() const { return devices_.size(); }

    struct DeviceStatus {
        std::string name;
        bool up = false;  // last poll succeeded
        std::uint64_t polls_ok = 0;
        std::uint64_t poll_errors = 0;
    };
    std::vector<DeviceStatus> device_status() const;  // thread-safe (atomics only)

    static std::chrono::milliseconds backoff_for(std::uint32_t consecutive_failures);

private:
    using SteadyClock = std::chrono::steady_clock;

    // Per-device state. Only the task holding `busy` touches the non-atomic fields, so
    // they need no mutex. Held by unique_ptr because std::atomic is neither copyable nor
    // movable, and so its address stays stable while tasks reference it.
    struct Device {
        DeviceConfig config;
        std::unique_ptr<RegisterReader> reader;
        std::atomic<bool> busy{false};
        std::uint64_t next_seq = 0;
        std::uint32_t consecutive_failures = 0;
        SteadyClock::time_point retry_after{};
        // Read by the metrics thread, so atomic.
        std::atomic<bool> up{false};
        std::atomic<std::uint64_t> polls_ok{0};
        std::atomic<std::uint64_t> poll_errors{0};
    };

    void run(std::stop_token stop);
    void submit_poll(Device& device, std::size_t index);

    std::chrono::milliseconds interval_;
    ThreadPool& pool_;
    BoundedQueue<Reading>& out_;
    CollectorStats& stats_;
    WallClock wall_clock_;
    std::vector<std::unique_ptr<Device>> devices_;

    std::mutex sleep_mutex_;
    std::condition_variable_any sleep_cv_;  // lets stop() interrupt the tick sleep
    std::jthread scheduler_;                // last member: joined before the rest is destroyed
};

}  // namespace plantpulse
