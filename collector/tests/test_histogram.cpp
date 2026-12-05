#include <gtest/gtest.h>

#include <thread>
#include <vector>

#include "histogram.hpp"

using plantpulse::Histogram;

TEST(Histogram, CumulativeBucketsWithInclusiveUpperBounds) {
    Histogram h({0.1, 0.5, 1.0});
    for (double v : {0.05, 0.1, 0.3, 0.7, 5.0}) h.observe(v);
    const auto s = h.snapshot();
    EXPECT_EQ(s.cumulative, (std::vector<std::uint64_t>{2, 3, 4, 5}));  // last is +Inf
    EXPECT_EQ(s.count, 5u);
    EXPECT_DOUBLE_EQ(s.sum, 6.15);
}

TEST(Histogram, ConcurrentObserversLoseNothing) {
    Histogram h({1.0});
    {
        std::vector<std::jthread> threads;
        for (int t = 0; t < 4; ++t)
            threads.emplace_back([&h] {
                for (int i = 0; i < 10000; ++i) h.observe(0.5);
            });
    }
    EXPECT_EQ(h.snapshot().count, 40000u);
    EXPECT_DOUBLE_EQ(h.snapshot().sum, 20000.0);
}

TEST(Histogram, RejectsUnsortedBounds) { EXPECT_THROW(Histogram({1.0, 0.5}), std::invalid_argument); }
