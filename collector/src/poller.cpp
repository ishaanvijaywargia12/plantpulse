#include "poller.hpp"

#include <algorithm>
#include <exception>

#include "log.hpp"

namespace plantpulse {
namespace {

std::int64_t system_now_ms() {
    using namespace std::chrono;
    return duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count();
}

// Clears a device's busy flag when the poll task ends, however it ends (RAII guard).
// memory_order_release pairs with the acquire in exchange() on the scheduler thread, so the
// next poll of this device sees every write this poll made to the device state.
class BusyGuard {
public:
    explicit BusyGuard(std::atomic<bool>& flag) : flag_(flag) {}
    ~BusyGuard() { flag_.store(false, std::memory_order_release); }
    BusyGuard(const BusyGuard&) = delete;
    BusyGuard& operator=(const BusyGuard&) = delete;

private:
    std::atomic<bool>& flag_;
};

}  // namespace

Poller::Poller(const Config& config, ReaderFactory make_reader, ThreadPool& pool,
               BoundedQueue<Reading>& out, CollectorStats& stats, WallClock wall_clock)
    : interval_(config.poll_interval),
      pool_(pool),
      out_(out),
      stats_(stats),
      wall_clock_(wall_clock ? std::move(wall_clock) : WallClock(system_now_ms)) {
    devices_.reserve(config.devices.size());
    for (const auto& dc : config.devices) {
        auto device = std::make_unique<Device>();
        device->config = dc;
        device->reader = make_reader(dc);
        devices_.push_back(std::move(device));
    }
}

Poller::~Poller() { stop(); }

void Poller::start() {
    scheduler_ = std::jthread([this](std::stop_token st) { run(st); });
}

void Poller::stop() {
    if (!scheduler_.joinable()) return;
    scheduler_.request_stop();  // wakes run() through the stop_token-aware wait
    scheduler_.join();
    // No new polls can start now, but some may still be running on pool threads, and they
    // use this object. Wait for them so the Poller can never be destroyed under a task.
    // Polls are bounded by the Modbus timeout, so this wait is short.
    for (const auto& d : devices_)
        while (d->busy.load(std::memory_order_acquire))
            std::this_thread::sleep_for(std::chrono::milliseconds(1));
}

std::vector<Poller::DeviceStatus> Poller::device_status() const {
    std::vector<DeviceStatus> out;
    out.reserve(devices_.size());
    for (const auto& d : devices_)
        out.push_back({d->config.name, d->up.load(std::memory_order_relaxed),
                       d->polls_ok.load(std::memory_order_relaxed),
                       d->poll_errors.load(std::memory_order_relaxed)});
    return out;
}

std::chrono::milliseconds Poller::backoff_for(std::uint32_t consecutive_failures) {
    if (consecutive_failures == 0) return std::chrono::milliseconds(0);
    // 100, 200, 400, ... capped at 10 s. Shift capped first so it cannot overflow.
    const auto shift = std::min<std::uint32_t>(consecutive_failures - 1, 7);
    return std::min(std::chrono::milliseconds(100LL << shift), std::chrono::milliseconds(10'000));
}

void Poller::run(std::stop_token stop) {
    log::info("poller started: {} devices every {} ms", devices_.size(), interval_.count());
    auto next_tick = SteadyClock::now();
    while (!stop.stop_requested()) {
        for (std::size_t i = 0; i < devices_.size(); ++i) submit_poll(*devices_[i], i);

        next_tick += interval_;
        const auto now = SteadyClock::now();
        if (now > next_tick + interval_) {
            // We are more than a whole tick late (e.g. the host was suspended). Re-anchor
            // instead of firing a burst of catch-up ticks.
            next_tick = now;
            CollectorStats::inc(stats_.scheduler_lag_resets);
        }
        std::unique_lock lock(sleep_mutex_);
        // Sleeps until next_tick, or returns early if stop is requested. The predicate is
        // always false: only time or a stop request should end the wait.
        sleep_cv_.wait_until(lock, stop, next_tick, [] { return false; });
    }
    log::info("poller stopped");
}

void Poller::submit_poll(Device& device, std::size_t index) {
    // exchange returns the previous value: if it was already true, a poll is in flight.
    if (device.busy.exchange(true, std::memory_order_acquire)) {
        CollectorStats::inc(stats_.poll_overruns);
        return;
    }
    try {
        pool_.submit([this, index] {
            BusyGuard guard(devices_[index]->busy);
            poll_device(index);
        });
    } catch (const std::exception& e) {
        device.busy.store(false, std::memory_order_release);  // task never ran
        log::warn("could not schedule poll for {}: {}", device.config.name, e.what());
    }
}

void Poller::poll_device(std::size_t index) {
    Device& d = *devices_.at(index);
    const auto& profile = d.config.profile;

    if (d.consecutive_failures > 0 && SteadyClock::now() < d.retry_after) {
        CollectorStats::inc(stats_.polls_skipped_backoff);
        return;
    }

    const auto started = SteadyClock::now();
    ReadResult result = d.reader->read_holding(profile.block_start(), profile.block_count());
    const std::int64_t collected = wall_clock_();
    stats_.poll_duration_seconds.observe(
        std::chrono::duration<double>(SteadyClock::now() - started).count());

    if (!result.ok()) {
        CollectorStats::inc(stats_.poll_errors);
        d.poll_errors.fetch_add(1, std::memory_order_relaxed);
        d.up.store(false, std::memory_order_relaxed);
        ++d.consecutive_failures;
        const auto wait = backoff_for(d.consecutive_failures);
        d.retry_after = SteadyClock::now() + wait;
        d.reader->reset();
        // Log the first failure and then every 10th, so a dead device does not flood logs.
        if (d.consecutive_failures == 1 || d.consecutive_failures % 10 == 0)
            log::warn("poll {} failed ({} in a row, retry in {} ms): {}", d.config.name,
                      d.consecutive_failures, wait.count(), result.error);
        return;
    }
    if (d.consecutive_failures > 0) {
        log::info("{} recovered after {} failed polls", d.config.name, d.consecutive_failures);
        d.consecutive_failures = 0;
    }

    Reading reading;
    try {
        reading = decode_block(d.config, result.registers, collected);
    } catch (const std::exception& e) {
        CollectorStats::inc(stats_.poll_errors);
        log::warn("decode {} failed: {}", d.config.name, e.what());
        return;
    }
    reading.seq = d.next_seq++;
    CollectorStats::inc(stats_.polls_ok);
    d.polls_ok.fetch_add(1, std::memory_order_relaxed);
    d.up.store(true, std::memory_order_relaxed);
    if (!out_.try_push(std::move(reading))) CollectorStats::inc(stats_.readings_dropped_queue_full);
}

}  // namespace plantpulse
