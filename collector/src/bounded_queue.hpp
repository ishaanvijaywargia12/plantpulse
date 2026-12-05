#pragma once
// Bounded multi-producer / single-consumer queue between pollers and the publisher.
//
// Policy: producers never block. If the queue is full, try_push() returns false and the
// caller counts a drop. A poller that blocked here would hold its device "busy" and miss
// poll ticks, so failing fast keeps polling on schedule. (M2 puts a disk buffer behind the
// publisher, so in practice the queue only fills if the publisher itself stalls.)
//
// close() wakes the consumer; pop() then drains what is left and returns nullopt when the
// queue is both closed and empty. That gives a clean "finish what you have" shutdown.

#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <deque>
#include <mutex>
#include <optional>

namespace plantpulse {

template <class T>
class BoundedQueue {
public:
    explicit BoundedQueue(std::size_t capacity) : capacity_(capacity) {}

    BoundedQueue(const BoundedQueue&) = delete;
    BoundedQueue& operator=(const BoundedQueue&) = delete;

    bool try_push(T item) {
        {
            std::lock_guard lock(mutex_);
            if (closed_ || items_.size() >= capacity_) return false;
            items_.push_back(std::move(item));
        }
        // Notify after unlocking so the woken consumer does not immediately block on the mutex.
        not_empty_.notify_one();
        return true;
    }

    // Blocks until an item is available or the queue is closed and drained.
    std::optional<T> pop() {
        std::unique_lock lock(mutex_);
        // The predicate form handles spurious wake-ups.
        not_empty_.wait(lock, [this] { return closed_ || !items_.empty(); });
        if (items_.empty()) return std::nullopt;  // closed and drained
        T item = std::move(items_.front());
        items_.pop_front();
        return item;
    }

    // Like pop(), but gives up after `timeout` so the caller can do periodic work
    // (replaying the disk buffer) even when no new readings arrive.
    template <class Rep, class Period>
    std::optional<T> pop_for(std::chrono::duration<Rep, Period> timeout) {
        std::unique_lock lock(mutex_);
        if (!not_empty_.wait_for(lock, timeout, [this] { return closed_ || !items_.empty(); }))
            return std::nullopt;  // timed out
        if (items_.empty()) return std::nullopt;
        T item = std::move(items_.front());
        items_.pop_front();
        return item;
    }

    // True once close() was called and every item has been taken.
    bool drained() const {
        std::lock_guard lock(mutex_);
        return closed_ && items_.empty();
    }

    void close() {
        {
            std::lock_guard lock(mutex_);
            closed_ = true;
        }
        not_empty_.notify_all();
    }

    std::size_t size() const {
        std::lock_guard lock(mutex_);
        return items_.size();
    }

private:
    const std::size_t capacity_;
    mutable std::mutex mutex_;  // mutable: size() is logically const but must lock
    std::condition_variable not_empty_;
    std::deque<T> items_;
    bool closed_ = false;
};

}  // namespace plantpulse
