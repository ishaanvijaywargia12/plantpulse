#include "thread_pool.hpp"

#include <exception>
#include <stdexcept>

#include "log.hpp"

namespace plantpulse {

ThreadPool::ThreadPool(std::size_t threads) {
    if (threads == 0) throw std::invalid_argument("ThreadPool needs at least one thread");
    workers_.reserve(threads);
    for (std::size_t i = 0; i < threads; ++i)
        // jthread passes its own stop_token as the first argument.
        workers_.emplace_back([this](std::stop_token st) { worker_loop(st); });
}

ThreadPool::~ThreadPool() {
    {
        std::lock_guard lock(mutex_);
        accepting_ = false;
    }
    // Ask every worker to stop first, then join them all (jthread's destructor joins).
    // Asking first lets them wind down in parallel instead of one after another.
    for (auto& w : workers_) w.request_stop();
    workers_.clear();
}

void ThreadPool::submit(std::function<void()> task) {
    {
        std::lock_guard lock(mutex_);
        if (!accepting_) throw std::runtime_error("ThreadPool is shutting down");
        tasks_.push(std::move(task));
    }
    cv_.notify_one();
}

void ThreadPool::worker_loop(std::stop_token stop) {
    for (;;) {
        std::function<void()> task;
        {
            std::unique_lock lock(mutex_);
            // Returns when a task is queued or a stop is requested.
            cv_.wait(lock, stop, [this] { return !tasks_.empty(); });
            // Drain queued work even after a stop request; exit only when nothing is left.
            if (tasks_.empty()) return;
            task = std::move(tasks_.front());
            tasks_.pop();
        }
        // Run the task without holding the lock so other workers can take tasks.
        try {
            task();
        } catch (const std::exception& e) {
            // An exception escaping a thread function calls std::terminate; contain it here.
            log::error("thread pool task threw: {}", e.what());
        } catch (...) {
            log::error("thread pool task threw a non-std exception");
        }
    }
}

}  // namespace plantpulse
