#include <gtest/gtest.h>

#include <thread>

#include "ack_window.hpp"

using namespace plantpulse;

namespace {
bool send(AckWindow& w, int mid) {
    return w.send([mid] { return std::optional(mid); });
}
}  // namespace

TEST(AckWindow, SettlesOnlyWhenEverythingOlderIsAcknowledged) {
    AckWindow w;
    for (int mid : {1, 2, 3}) send(w, mid);
    EXPECT_TRUE(w.acknowledge(2));
    EXPECT_EQ(w.settled(), 0u);  // 1 is still outstanding
    EXPECT_TRUE(w.acknowledge(1));
    EXPECT_EQ(w.settled(), 2u);
    EXPECT_EQ(w.size(), 1u);
}

TEST(AckWindow, RefusedAndUnknownMessagesDoNotCount) {
    AckWindow w;
    EXPECT_FALSE(w.send([] { return std::optional<int>(); }));
    EXPECT_FALSE(w.acknowledge(7));  // reported as failed, delivered anyway
    send(w, 7);                      // the id is reused later
    EXPECT_EQ(w.settled(), 0u);
    EXPECT_TRUE(w.acknowledge(7));
    EXPECT_FALSE(w.acknowledge(7));
    EXPECT_EQ(w.settled(), 1u);
}

TEST(AckWindow, AcknowledgementDuringPublishIsNotMissed) {
    AckWindow w;
    std::jthread broker;
    w.send([&] {
        broker = std::jthread([&] { EXPECT_TRUE(w.acknowledge(1)); });
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
        return std::optional(1);
    });
    broker.join();
    EXPECT_EQ(w.settled(), 1u);
}
