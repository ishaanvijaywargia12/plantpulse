#pragma once
// Fixed-size thread pool.
//
// Why a pool and not one thread per device: the work per poll is short and mostly waiting
// on the network, so a few workers serve many devices, and the thread count stays fixed
// however many devices are configured.
//
// Lifetime (RAII): workers start in the constructor. The destructor asks them to stop,
// lets them finish every task already queued, then joins them. Nothing outlives the pool.

#include <condition_variable>
#include <cstddef>
#include <functional>
#include <mutex>
#include <queue>
#include <stop_token>
#include <thread>
#include <vector>

namespace plantpulse {

class ThreadPool {
public:
    explicit ThreadPool(std::size_t threads);
    ~ThreadPool();

    // Workers capture `this`, so the pool must never be copied or moved.
    ThreadPool(const ThreadPool&) = delete;
    ThreadPool& operator=(const ThreadPool&) = delete;

    // Queue a task. Throws std::runtime_error after shutdown has begun.
    void submit(std::function<void()> task);

    std::size_t size() const { return workers_.size(); }

private:
    void worker_loop(std::stop_token stop);

    std::mutex mutex_;
    // condition_variable_any can wait on a std::stop_token, so a stop request wakes
    // sleeping workers without a separate "shutting down" flag.
    std::condition_variable_any cv_;
    std::queue<std::function<void()>> tasks_;
    bool accepting_ = true;
    // Declared last so it is destroyed first: workers are joined while the mutex, cv and
    // task queue they use still exist.
    std::vector<std::jthread> workers_;
};

}  // namespace plantpulse
