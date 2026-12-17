#include "disk_buffer.hpp"

#include <algorithm>
#include <array>
#include <cerrno>
#include <cstring>
#include <format>
#include <vector>

#include <fcntl.h>
#include <unistd.h>

#include "log.hpp"

namespace plantpulse {
namespace {

constexpr std::size_t kHeaderBytes = 8;
constexpr std::uint32_t kMaxBodyBytes = 64u << 10;  // readings are ~320 bytes; larger is corruption

// The file format is little-endian by definition, written byte by byte, so files do not
// depend on the host's endianness.
void put_u16(std::string& out, std::uint16_t v) {
    out.push_back(static_cast<char>(v & 0xFF));
    out.push_back(static_cast<char>(v >> 8));
}
void put_u32(std::string& out, std::uint32_t v) {
    for (int i = 0; i < 4; ++i) out.push_back(static_cast<char>((v >> (8 * i)) & 0xFF));
}
std::uint32_t get_u32(const unsigned char* p) {
    return std::uint32_t{p[0]} | std::uint32_t{p[1]} << 8 | std::uint32_t{p[2]} << 16 |
           std::uint32_t{p[3]} << 24;
}

bool write_all(int fd, const char* data, std::size_t n) {
    while (n > 0) {
        const ssize_t w = ::write(fd, data, n);
        if (w < 0) {
            if (errno == EINTR) continue;  // interrupted by a signal: retry
            return false;
        }
        data += w;
        n -= static_cast<std::size_t>(w);
    }
    return true;
}

bool pread_exact(int fd, std::uint64_t offset, void* buf, std::size_t n) {
    auto* p = static_cast<char*>(buf);
    while (n > 0) {
        const ssize_t r = ::pread(fd, p, n, static_cast<off_t>(offset));
        if (r < 0 && errno == EINTR) continue;
        if (r <= 0) return false;
        p += r;
        offset += static_cast<std::uint64_t>(r);
        n -= static_cast<std::size_t>(r);
    }
    return true;
}

struct ParsedRecord {
    BufferedMessage message;
    std::uint64_t end = 0;  // offset just past it
};

// Reads the record at `offset`. Returns nullopt if it does not fit before `limit`, its CRC
// does not match, or its layout is inconsistent: all signs of a torn or corrupted write.
std::optional<ParsedRecord> read_record(int fd, std::uint64_t offset, std::uint64_t limit) {
    if (offset + kHeaderBytes > limit) return std::nullopt;
    unsigned char header[kHeaderBytes];
    if (!pread_exact(fd, offset, header, kHeaderBytes)) return std::nullopt;
    const std::uint32_t body_len = get_u32(header);
    const std::uint32_t expected_crc = get_u32(header + 4);
    if (body_len < 2 || body_len > kMaxBodyBytes) return std::nullopt;
    if (offset + kHeaderBytes + body_len > limit) return std::nullopt;

    std::vector<unsigned char> body(body_len);
    if (!pread_exact(fd, offset + kHeaderBytes, body.data(), body_len)) return std::nullopt;
    if (crc32(body.data(), body.size()) != expected_crc) return std::nullopt;

    const std::size_t topic_len = std::size_t{body[0]} | std::size_t{body[1]} << 8;
    if (2 + topic_len > body_len) return std::nullopt;
    const auto* chars = reinterpret_cast<const char*>(body.data());
    return ParsedRecord{{std::string(chars + 2, topic_len),
                         std::string(chars + 2 + topic_len, body_len - 2 - topic_len)},
                        offset + kHeaderBytes + body_len};
}

// The first intact record at or after `offset`. Normally that is `offset` itself; after damage
// it tries every byte until a CRC matches again.
std::optional<ParsedRecord> find_record(int fd, std::uint64_t offset, std::uint64_t limit) {
    for (; offset + kHeaderBytes <= limit; ++offset)
        if (auto rec = read_record(fd, offset, limit)) return rec;
    return std::nullopt;
}

}  // namespace

void UniqueFd::reset() {
    if (fd_ >= 0) ::close(fd_);
    fd_ = -1;
}

std::uint32_t crc32(const void* data, std::size_t size) {
    // Standard CRC-32 (IEEE 802.3, reflected, polynomial 0xEDB88320), table built once.
    static const auto table = [] {
        std::array<std::uint32_t, 256> t{};
        for (std::uint32_t i = 0; i < 256; ++i) {
            std::uint32_t c = i;
            for (int k = 0; k < 8; ++k) c = (c & 1) ? 0xEDB88320u ^ (c >> 1) : c >> 1;
            t[i] = c;
        }
        return t;
    }();
    std::uint32_t crc = 0xFFFFFFFFu;
    const auto* p = static_cast<const unsigned char*>(data);
    for (std::size_t i = 0; i < size; ++i) crc = table[(crc ^ p[i]) & 0xFF] ^ (crc >> 8);
    return crc ^ 0xFFFFFFFFu;
}

DiskBuffer::DiskBuffer(DiskBufferOptions options) : options_(std::move(options)) {
    std::filesystem::create_directories(options_.dir);
    recover();
}

std::filesystem::path DiskBuffer::path_for(std::uint64_t index) const {
    // Zero-padded so lexical order equals numeric order when listing the directory.
    return options_.dir / std::format("seg-{:020}.log", index);
}

void DiskBuffer::recover() {
    std::vector<std::uint64_t> indices;
    for (const auto& entry : std::filesystem::directory_iterator(options_.dir)) {
        const auto name = entry.path().filename().string();
        if (name.size() == 28 && name.starts_with("seg-") && name.ends_with(".log"))
            indices.push_back(std::stoull(name.substr(4, 20)));
    }
    std::sort(indices.begin(), indices.end());

    for (const auto index : indices) {
        Segment seg{index, path_for(index), next_append_};
        const auto file_size = std::filesystem::file_size(seg.path);
        std::uint64_t valid_bytes = 0;
        {
            UniqueFd fd(::open(seg.path.c_str(), O_RDONLY | O_CLOEXEC));
            if (!fd) {
                log::error("disk buffer: cannot open {}: {}", seg.path.string(),
                           std::strerror(errno));
                continue;
            }
            while (auto rec = find_record(fd.get(), seg.size, file_size)) {
                valid_bytes += kHeaderBytes + 2 + rec->message.topic.size() +
                               rec->message.payload.size();
                seg.size = rec->end;
                ++seg.records;
            }
        }
        if (valid_bytes < file_size) {
            ++corrupt_;
            log::warn("disk buffer: skipped {} damaged bytes in {}, kept {} records",
                      file_size - valid_bytes, seg.path.string(), seg.records);
        }
        if (seg.records == 0) {
            std::filesystem::remove(seg.path);
            continue;
        }
        next_append_ += seg.records;
        bytes_ += seg.size;
        segments_.push_back(std::move(seg));
    }
    next_index_ = indices.empty() ? 0 : indices.back() + 1;
    // Old segments are never appended to again; the first append opens a fresh one.
    if (!empty())
        log::info("disk buffer: recovered {} records ({} bytes) in {} segments", records(), bytes_,
                  segments_.size());
}

bool DiskBuffer::open_new_segment() {
    const auto index = next_index_++;
    const auto path = path_for(index);
    // O_EXCL: never reuse an existing file; O_APPEND: every write goes to the end.
    UniqueFd fd(::open(path.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_APPEND | O_CLOEXEC, 0644));
    if (!fd) {
        log::error("disk buffer: cannot create {}: {}", path.string(), std::strerror(errno));
        return false;
    }
    segments_.push_back(Segment{index, path, next_append_});
    writer_ = std::move(fd);
    dir_dirty_ = true;
    return true;
}

bool DiskBuffer::append(const BufferedMessage& message) {
    if (message.topic.size() > 0xFFFF) return false;

    std::string body;
    body.reserve(2 + message.topic.size() + message.payload.size());
    put_u16(body, static_cast<std::uint16_t>(message.topic.size()));
    body += message.topic;
    body += message.payload;
    if (body.size() > kMaxBodyBytes) return false;

    std::string record;
    record.reserve(kHeaderBytes + body.size());
    put_u32(record, static_cast<std::uint32_t>(body.size()));
    put_u32(record, crc32(body.data(), body.size()));
    record += body;

    if (writer_ && segments_.back().size >= options_.segment_bytes) {
        sync();  // a finished segment is made durable before we move on
        writer_.reset();
    }
    if (!writer_ && !open_new_segment()) return false;

    if (!write_all(writer_.get(), record.data(), record.size())) {
        log::error("disk buffer: write failed: {}", std::strerror(errno));
        // Part of the record may be on disk. Never append after it: the next append
        // starts a new segment. Readers stop at the last whole record (Segment::size).
        writer_.reset();
        if (segments_.back().records == 0) {  // nothing valid in it: remove the empty file
            std::error_code ec;
            std::filesystem::remove(segments_.back().path, ec);
            segments_.pop_back();
        }
        return false;
    }
    auto& seg = segments_.back();
    seg.size += record.size();
    ++seg.records;
    ++next_append_;
    bytes_ += record.size();
    dirty_ = true;
    enforce_size_cap();
    return true;
}

void DiskBuffer::seek_reader() {
    const auto seg = std::find_if(segments_.begin(), segments_.end(),
                                  [this](const Segment& s) { return next_read_ < s.end(); });
    if (read_index_ == seg->index) return;
    read_index_ = seg->index;
    read_offset_ = 0;
    reader_.reset();
}

std::optional<BufferedMessage> DiskBuffer::peek() {
    peeked_end_ = 0;
    while (unsent() > 0) {
        seek_reader();
        const auto seg = std::find_if(segments_.begin(), segments_.end(),
                                      [this](const Segment& s) { return s.index == read_index_; });
        if (!reader_) {
            reader_ = UniqueFd(::open(seg->path.c_str(), O_RDONLY | O_CLOEXEC));
            if (!reader_) {
                log::error("disk buffer: cannot open {}: {}", seg->path.string(),
                           std::strerror(errno));
                return std::nullopt;
            }
        }
        if (auto rec = find_record(reader_.get(), read_offset_, seg->size)) {
            peeked_end_ = rec->end;
            return std::move(rec->message);
        }
        // Records that were intact when written are gone: the file was damaged since.
        const auto lost = seg->end() - next_read_;
        corrupt_ += lost;
        log::error("disk buffer: {} records in {} are damaged, skipped", lost, seg->path.string());
        const bool nothing_in_flight = committed_ == next_read_;
        next_read_ = seg->end();
        if (nothing_in_flight) {
            committed_ = next_read_;
            drop_committed_segments();
        }
    }
    return std::nullopt;
}

std::uint64_t DiskBuffer::take() {
    read_offset_ = std::exchange(peeked_end_, 0);
    return next_read_++;
}

std::uint64_t DiskBuffer::take_newest() {
    seek_reader();
    read_offset_ = segments_.back().size;
    peeked_end_ = 0;
    return next_read_++;
}

void DiskBuffer::commit(std::uint64_t id) {
    if (id < committed_) return;  // already gone: evicted by the size cap while in flight
    committed_ = id + 1;
    drop_committed_segments();
}

void DiskBuffer::drop_committed_segments() {
    while (!segments_.empty() && segments_.front().end() <= committed_) drop_front_segment();
}

void DiskBuffer::drop_front_segment() {
    const auto& front = segments_.front();
    // If it is also the segment being written, the next append opens a fresh one.
    if (segments_.size() == 1) writer_.reset();
    if (read_index_ == front.index) {
        reader_.reset();
        read_index_.reset();
        peeked_end_ = 0;
    }
    committed_ = std::max(committed_, front.end());
    next_read_ = std::max(next_read_, front.end());
    bytes_ -= front.size;
    std::error_code ec;
    std::filesystem::remove(front.path, ec);  // unlink; ignore "already gone"
    segments_.pop_front();
}

void DiskBuffer::enforce_size_cap() {
    // Never evict the segment being written (the back one).
    while (bytes_ > options_.max_bytes && segments_.size() > 1) {
        const auto lost = segments_.front().end() - committed_;
        drop_front_segment();
        evicted_ += lost;
        log::warn("disk buffer over {} bytes: evicted oldest segment ({} records)",
                  options_.max_bytes, lost);
    }
}

void DiskBuffer::sync() {
    if (writer_ && dirty_) {
        if (::fsync(writer_.get()) != 0)
            log::error("disk buffer: fsync failed: {}", std::strerror(errno));
        dirty_ = false;
    }
    if (dir_dirty_) {  // without this, a power cut can lose the new file's name
        UniqueFd dir(::open(options_.dir.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC));
        if (!dir || ::fsync(dir.get()) != 0)
            log::error("disk buffer: directory fsync failed: {}", std::strerror(errno));
        dir_dirty_ = false;
    }
}

}  // namespace plantpulse
