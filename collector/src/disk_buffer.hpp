#pragma once
// Disk-backed FIFO for store-and-forward: when the broker is unreachable, messages are
// appended here and replayed in order once it is back.
//
// On disk: a directory of append-only segment files, seg-<index>.log. Each record is
//
//     [u32 body_len][u32 crc32(body)][u16 topic_len][topic bytes][payload bytes]
//      \______ header (8 bytes) ____/\__________________ body ___________________/
//
// Why segments: a fully replayed segment is deleted with one unlink(), so disk space is
// reclaimed without rewriting files, and the oldest data can be evicted cheaply when the
// size cap is hit. Why a CRC: a crash or power loss can leave a half-written record at
// the end of a file. On startup each segment is scanned and anything after the first bad
// record is ignored instead of being replayed as garbage.
//
// Durability: every append is one write() syscall, so a record survives a process crash
// (it is in the kernel page cache). sync() calls fsync() for power-loss safety; the
// Forwarder calls it at most once per fsync interval, trading <= 1 interval of data on
// power loss for not paying an fsync per message.
//
// Delivery is at-least-once: pop() is called only after the broker accepted a message,
// so a crash between publish and pop replays that message once more after restart.
//
// Threading: not thread-safe by design. Exactly one thread (the publisher) owns it.

#include <cstdint>
#include <deque>
#include <filesystem>
#include <optional>
#include <string>
#include <utility>

namespace plantpulse {

struct BufferedMessage {
    std::string topic;
    std::string payload;
    bool operator==(const BufferedMessage&) const = default;
};

struct DiskBufferOptions {
    std::filesystem::path dir;
    std::uint64_t segment_bytes = 4ull << 20;  // roll to a new file after 4 MiB
    std::uint64_t max_bytes = 256ull << 20;    // evict oldest segments beyond 256 MiB
};

// Move-only owner of a POSIX file descriptor (RAII: closed exactly once).
class UniqueFd {
public:
    UniqueFd() = default;
    explicit UniqueFd(int fd) : fd_(fd) {}
    ~UniqueFd() { reset(); }
    UniqueFd(UniqueFd&& other) noexcept : fd_(std::exchange(other.fd_, -1)) {}
    UniqueFd& operator=(UniqueFd&& other) noexcept {
        if (this != &other) {
            reset();
            fd_ = std::exchange(other.fd_, -1);
        }
        return *this;
    }
    UniqueFd(const UniqueFd&) = delete;
    UniqueFd& operator=(const UniqueFd&) = delete;

    int get() const { return fd_; }
    explicit operator bool() const { return fd_ >= 0; }
    void reset();

private:
    int fd_ = -1;
};

std::uint32_t crc32(const void* data, std::size_t size);

class DiskBuffer {
public:
    explicit DiskBuffer(DiskBufferOptions options);  // creates dir, recovers old segments

    DiskBuffer(const DiskBuffer&) = delete;
    DiskBuffer& operator=(const DiskBuffer&) = delete;

    bool append(const BufferedMessage& message);  // false on I/O error

    // Oldest unconsumed message, without removing it. Call pop() once it is delivered.
    std::optional<BufferedMessage> peek();
    void pop();

    void sync();  // fsync the segment being written

    bool empty() const { return records_ == 0; }
    std::uint64_t records() const { return records_; }
    std::uint64_t bytes() const { return bytes_; }
    std::uint64_t evicted_records() const { return evicted_; }
    std::uint64_t corrupt_records() const { return corrupt_; }

private:
    struct Segment {
        std::uint64_t index = 0;
        std::filesystem::path path;
        std::uint64_t size = 0;      // bytes of valid records
        std::uint64_t records = 0;   // valid records written
        std::uint64_t consumed = 0;  // records already popped (front segment only)
    };

    std::filesystem::path path_for(std::uint64_t index) const;
    void recover();
    bool open_new_segment();
    std::uint64_t drop_front_segment();  // returns how many unconsumed records it held
    void enforce_size_cap();

    DiskBufferOptions options_;
    std::deque<Segment> segments_;  // oldest first; back() is the one being written
    UniqueFd writer_;               // open on segments_.back() while it accepts appends
    bool dirty_ = false;            // writes since the last fsync

    UniqueFd reader_;               // open on segments_.front()
    std::uint64_t read_offset_ = 0;
    std::uint64_t peeked_len_ = 0;  // size of the record returned by peek(), 0 if none

    std::uint64_t next_index_ = 0;
    std::uint64_t records_ = 0;
    std::uint64_t bytes_ = 0;
    std::uint64_t evicted_ = 0;
    std::uint64_t corrupt_ = 0;
};

}  // namespace plantpulse
