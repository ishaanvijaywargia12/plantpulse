#include <gtest/gtest.h>

#include <thread>
#include <vector>

#include "bounded_queue.hpp"

using plantpulse::BoundedQueue;

TEST(BoundedQueue, FifoOrder) {
    BoundedQueue<int> q(4);
    EXPECT_TRUE(q.try_push(1));
    EXPECT_TRUE(q.try_push(2));
    EXPECT_EQ(q.pop(), 1);
    EXPECT_EQ(q.pop(), 2);
}

TEST(BoundedQueue, RejectsWhenFullInsteadOfBlocking) {
    BoundedQueue<int> q(2);
    EXPECT_TRUE(q.try_push(1));
    EXPECT_TRUE(q.try_push(2));
    EXPECT_FALSE(q.try_push(3));
    EXPECT_EQ(q.size(), 2u);
}

TEST(BoundedQueue, CloseDrainsRemainingItemsThenReturnsNullopt) {
    BoundedQueue<int> q(4);
    q.try_push(7);
    q.close();
    EXPECT_FALSE(q.try_push(8));  // closed queues accept nothing new
    EXPECT_EQ(q.pop(), 7);
    EXPECT_EQ(q.pop(), std::nullopt);
}

TEST(BoundedQueue, CloseWakesBlockedConsumer) {
    BoundedQueue<int> q(4);
    std::optional<int> got = 42;
    std::thread consumer([&] { got = q.pop(); });
    std::this_thread::sleep_for(std::chrono::milliseconds(20));
    q.close();
    consumer.join();
    EXPECT_EQ(got, std::nullopt);
}

TEST(BoundedQueue, ManyProducersOneConsumerLosesNothing) {
    constexpr int kProducers = 4;
    constexpr int kPerProducer = 5000;
    BoundedQueue<int> q(kProducers * kPerProducer);  // big enough that nothing is rejected

    long long sum = 0;
    int count = 0;
    std::thread consumer([&] {
        while (auto v = q.pop()) {
            sum += *v;
            ++count;
        }
    });
    {
        std::vector<std::jthread> producers;
        for (int p = 0; p < kProducers; ++p)
            producers.emplace_back([&q] {
                for (int i = 1; i <= kPerProducer; ++i) ASSERT_TRUE(q.try_push(i));
            });
    }  // jthreads join here
    q.close();
    consumer.join();
    EXPECT_EQ(count, kProducers * kPerProducer);
    EXPECT_EQ(sum, kProducers * (static_cast<long long>(kPerProducer) * (kPerProducer + 1) / 2));
}
