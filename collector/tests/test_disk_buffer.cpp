#include <gtest/gtest.h>

#include <filesystem>
#include <fstream>
#include <random>

#include "disk_buffer.hpp"

using namespace plantpulse;
namespace fs = std::filesystem;

namespace {

// Each test gets its own empty directory, removed afterwards (RAII again).
class TempDir {
public:
    TempDir() {
        std::random_device rd;
        path_ = fs::temp_directory_path() / ("pp-buffer-test-" + std::to_string(rd()));
        fs::create_directories(path_);
    }
    ~TempDir() { fs::remove_all(path_); }
    const fs::path& path() const { return path_; }

private:
    fs::path path_;
};

BufferedMessage msg(int i) {
    return {"plantpulse/s/m" + std::to_string(i % 3) + "/telemetry",
            R"({"seq":)" + std::to_string(i) + "}"};
}

std::size_t segment_files(const fs::path& dir) {
    return static_cast<std::size_t>(std::distance(fs::directory_iterator(dir), fs::directory_iterator{}));
}

}  // namespace

TEST(Crc32, StandardCheckValue) {
    EXPECT_EQ(crc32("123456789", 9), 0xCBF43926u);  // the published CRC-32 check value
}

TEST(DiskBuffer, FifoAndPeekDoesNotConsume) {
    TempDir dir;
    DiskBuffer b({dir.path()});
    EXPECT_TRUE(b.empty());
    for (int i = 0; i < 5; ++i) ASSERT_TRUE(b.append(msg(i)));
    EXPECT_EQ(b.records(), 5u);

    EXPECT_EQ(b.peek(), msg(0));
    EXPECT_EQ(b.peek(), msg(0));  // still there until pop()
    for (int i = 0; i < 5; ++i) {
        ASSERT_EQ(b.peek(), msg(i));
        b.pop();
    }
    EXPECT_TRUE(b.empty());
    EXPECT_EQ(b.peek(), std::nullopt);
}

TEST(DiskBuffer, InterleavedAppendAndReplayKeepOrder) {
    TempDir dir;
    DiskBuffer b({dir.path(), /*segment_bytes=*/256, /*max_bytes=*/1 << 20});
    int next_in = 0, next_out = 0;
    for (int round = 0; round < 50; ++round) {
        for (int k = 0; k < 3; ++k) ASSERT_TRUE(b.append(msg(next_in++)));
        for (int k = 0; k < 2; ++k) {
            ASSERT_EQ(b.peek(), msg(next_out++));
            b.pop();
        }
    }
    while (auto m = b.peek()) {
        ASSERT_EQ(*m, msg(next_out++));
        b.pop();
    }
    EXPECT_EQ(next_out, next_in);
}

TEST(DiskBuffer, SurvivesRestartAndReplaysUnconsumed) {
    TempDir dir;
    {
        DiskBuffer b({dir.path()});
        for (int i = 0; i < 10; ++i) b.append(msg(i));
    }  // "crash": the object is gone, files remain
    DiskBuffer b({dir.path()});
    EXPECT_EQ(b.records(), 10u);
    for (int i = 0; i < 10; ++i) {
        ASSERT_EQ(b.peek(), msg(i));
        b.pop();
    }
    b.append(msg(99));  // appends after recovery go to a fresh segment
    EXPECT_EQ(b.peek(), msg(99));
}

TEST(DiskBuffer, PartlyConsumedSegmentIsReplayedAgainAfterRestart) {
    // Documents the at-least-once trade-off: the read position is kept in memory only.
    TempDir dir;
    {
        DiskBuffer b({dir.path()});
        for (int i = 0; i < 4; ++i) b.append(msg(i));
        b.peek();
        b.pop();  // msg(0) delivered
    }
    DiskBuffer b({dir.path()});
    EXPECT_EQ(b.records(), 4u);
    EXPECT_EQ(b.peek(), msg(0));  // replayed once more
}

TEST(DiskBuffer, RollsSegmentsAndDeletesThemWhenReplayed) {
    TempDir dir;
    DiskBuffer b({dir.path(), /*segment_bytes=*/200, /*max_bytes=*/1 << 20});
    for (int i = 0; i < 40; ++i) b.append(msg(i));
    EXPECT_GT(segment_files(dir.path()), 3u);
    while (b.peek()) b.pop();
    EXPECT_EQ(segment_files(dir.path()), 0u);  // all disk space reclaimed
    EXPECT_EQ(b.bytes(), 0u);
}

TEST(DiskBuffer, EvictsOldestSegmentsBeyondSizeCap) {
    TempDir dir;
    DiskBuffer b({dir.path(), /*segment_bytes=*/200, /*max_bytes=*/600});
    for (int i = 0; i < 200; ++i) ASSERT_TRUE(b.append(msg(i)));
    EXPECT_LE(b.bytes(), 600u + 200u);  // cap plus at most one partly filled segment
    EXPECT_GT(b.evicted_records(), 0u);
    EXPECT_EQ(b.records() + b.evicted_records(), 200u);  // every record accounted for
    // What remains is the newest data, still in order.
    auto first = b.peek();
    ASSERT_TRUE(first);
    EXPECT_EQ(*first, msg(static_cast<int>(b.evicted_records())));
}

TEST(DiskBuffer, TornTailFromCrashIsCutOff) {
    TempDir dir;
    {
        DiskBuffer b({dir.path()});
        for (int i = 0; i < 3; ++i) b.append(msg(i));
    }
    const auto seg = fs::directory_iterator(dir.path())->path();
    {
        std::ofstream f(seg, std::ios::binary | std::ios::app);
        f.write("\x40\x00\x00\x00\x12\x34", 6);  // half a header: a write cut short
    }
    DiskBuffer b({dir.path()});
    EXPECT_EQ(b.records(), 3u);
    EXPECT_EQ(b.corrupt_records(), 1u);
    for (int i = 0; i < 3; ++i) {
        ASSERT_EQ(b.peek(), msg(i));
        b.pop();
    }
}

TEST(DiskBuffer, CrcMismatchStopsAtDamagedRecord) {
    TempDir dir;
    {
        DiskBuffer b({dir.path()});
        for (int i = 0; i < 3; ++i) b.append(msg(i));
    }
    const auto seg = fs::directory_iterator(dir.path())->path();
    const auto first_len = 8 + 2 + msg(0).topic.size() + msg(0).payload.size();
    {
        std::fstream f(seg, std::ios::binary | std::ios::in | std::ios::out);
        f.seekp(static_cast<std::streamoff>(first_len + 12));  // inside record 2's body
        f.put('X');
    }
    DiskBuffer b({dir.path()});
    EXPECT_EQ(b.records(), 1u);  // only the record before the damage is trusted
    EXPECT_EQ(b.peek(), msg(0));
}
