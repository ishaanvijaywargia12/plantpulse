#include <gtest/gtest.h>

#include <atomic>
#include <stdexcept>

#include "thread_pool.hpp"

using plantpulse::ThreadPool;

TEST(ThreadPool, RunsAllTasksBeforeDestructorReturns) {
    std::atomic<int> done{0};
    {
        ThreadPool pool(4);
        for (int i = 0; i < 1000; ++i) pool.submit([&] { done.fetch_add(1); });
    }  // destructor drains the queue and joins
    EXPECT_EQ(done.load(), 1000);
}

TEST(ThreadPool, ThrowingTaskDoesNotKillWorker) {
    std::atomic<int> done{0};
    {
        ThreadPool pool(1);  // one worker: if it died, the second task would never run
        pool.submit([] { throw std::runtime_error("boom"); });
        pool.submit([&] { done.fetch_add(1); });
    }
    EXPECT_EQ(done.load(), 1);
}

TEST(ThreadPool, UsesMultipleThreadsConcurrently) {
    ThreadPool pool(4);
    std::atomic<int> running{0};
    std::atomic<int> peak{0};
    std::atomic<int> finished{0};
    for (int i = 0; i < 4; ++i)
        pool.submit([&] {
            const int now = running.fetch_add(1) + 1;
            int prev = peak.load();
            while (prev < now && !peak.compare_exchange_weak(prev, now)) {
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
            running.fetch_sub(1);
            finished.fetch_add(1);
        });
    while (finished.load() < 4) std::this_thread::sleep_for(std::chrono::milliseconds(5));
    EXPECT_GT(peak.load(), 1);
}

TEST(ThreadPool, RejectsZeroThreads) { EXPECT_THROW(ThreadPool(0), std::invalid_argument); }
