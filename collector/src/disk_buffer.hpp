#pragma once
// Write-ahead log for store-and-forward. Every message is appended here before it is sent, and
// leaves only once the broker has acknowledged it, so a crash at any point loses nothing that
// was appended.
//
// Two positions move through the log:
//   take()    the next message to send has been handed to the MQTT client
//   commit()  the broker has acknowledged this message and every one before it
// After a restart both start from the oldest record still on disk.
//
// On disk: a directory of append-only segment files, seg-<index>.log. Each record is
//
//     [u32 body_len][u32 crc32(body)][u16 topic_len][topic bytes][payload bytes]
//      \______ header (8 bytes) ____/\__________________ body ___________________/
//
// Why segments: a fully replayed segment is deleted with one unlink(), so disk space is
// reclaimed without rewriting files, and the oldest data can be evicted cheaply when the
// size cap is hit. Why a CRC: a crash can leave a half-written record at the end of a file, and
// a disk can damage one in the middle. Damaged bytes are skipped up to the next record whose CRC
// matches, so they cost the records they hit and nothing else.
//
// Durability: every append is one write() syscall, so a record survives a process crash
// (it is in the kernel page cache). sync() calls fsync() for power-loss safety; the
// Forwarder calls it at most once per fsync interval, trading <= 1 interval of data on
// power loss for not paying an fsync per message.
//
// Delivery is at-least-once. The positions are kept in memory, so after a crash the oldest
// segment is replayed from its start: up to segment_bytes of duplicates, dropped downstream.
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

    // The oldest message not yet taken.
    std::optional<BufferedMessage> peek();
    std::uint64_t take();         // takes the peeked message; returns its id for commit()
    std::uint64_t take_newest();  // takes the only untaken message without reading it back
    void commit(std::uint64_t id);

    void sync();  // fsync the segment being written

    bool empty() const { return records() == 0; }
    std::uint64_t records() const { return next_append_ - committed_; }  // not acknowledged
    std::uint64_t unsent() const { return next_append_ - next_read_; }
    std::uint64_t bytes() const { return bytes_; }
    std::uint64_t evicted_records() const { return evicted_; }
    std::uint64_t corrupt_records() const { return corrupt_; }

private:
    struct Segment {
        std::uint64_t index = 0;
        std::filesystem::path path;
        std::uint64_t first = 0;    // id of its first record
        std::uint64_t size = 0;     // bytes up to the end of its last valid record
        std::uint64_t records = 0;  // valid records
        std::uint64_t end() const { return first + records; }
    };

    std::filesystem::path path_for(std::uint64_t index) const;
    void recover();
    bool open_new_segment();
    void drop_front_segment();
    void drop_committed_segments();
    void enforce_size_cap();
    void seek_reader();  // points the reader at the segment that holds next_read_

    DiskBufferOptions options_;
    std::deque<Segment> segments_;  // oldest first; back() is the one being written
    UniqueFd writer_;               // open on segments_.back() while it accepts appends
    bool dirty_ = false;            // writes since the last fsync
    bool dir_dirty_ = false;        // files created since the last fsync of the directory

    // Record ids count up from 0 in each run: committed_ <= next_read_ <= next_append_.
    std::uint64_t committed_ = 0;
    std::uint64_t next_read_ = 0;
    std::uint64_t next_append_ = 0;

    UniqueFd reader_;                         // opened by the first peek() of a segment
    std::optional<std::uint64_t> read_index_;  // segment the reader is in
    std::uint64_t read_offset_ = 0;
    std::uint64_t peeked_end_ = 0;  // where the record returned by peek() ends, 0 if none

    std::uint64_t next_index_ = 0;
    std::uint64_t bytes_ = 0;
    std::uint64_t evicted_ = 0;
    std::uint64_t corrupt_ = 0;
};

}  // namespace plantpulse
