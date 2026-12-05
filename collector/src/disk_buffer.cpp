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
constexpr std::uint32_t kMaxBodyBytes = 16u << 20;  // anything larger must be corruption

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
    std::uint64_t length = 0;  // header + body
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
                        kHeaderBytes + body_len};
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
        Segment seg{index, path_for(index)};
        const auto file_size = std::filesystem::file_size(seg.path);
        {
            UniqueFd fd(::open(seg.path.c_str(), O_RDONLY | O_CLOEXEC));
            if (!fd) continue;
            while (auto rec = read_record(fd.get(), seg.size, file_size)) {
                seg.size += rec->length;
                ++seg.records;
            }
        }
        if (seg.size < file_size) {
            // A torn tail from a crash mid-write. Cut it off so the file holds only whole records.
            ++corrupt_;
            log::warn("disk buffer: {} has {} trailing bad bytes, truncating", seg.path.string(),
                      file_size - seg.size);
            std::filesystem::resize_file(seg.path, seg.size);
        }
        if (seg.records == 0) {
            std::filesystem::remove(seg.path);
            continue;
        }
        records_ += seg.records;
        bytes_ += seg.size;
        segments_.push_back(std::move(seg));
    }
    next_index_ = indices.empty() ? 0 : indices.back() + 1;
    // Old segments are never appended to again; the first append opens a fresh one.
    if (records_ > 0)
        log::info("disk buffer: recovered {} records ({} bytes) in {} segments", records_, bytes_,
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
    segments_.push_back(Segment{index, path});
    writer_ = std::move(fd);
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
    ++records_;
    bytes_ += record.size();
    dirty_ = true;
    enforce_size_cap();
    return true;
}

std::optional<BufferedMessage> DiskBuffer::peek() {
    while (!segments_.empty()) {
        auto& front = segments_.front();
        if (!reader_) {
            reader_ = UniqueFd(::open(front.path.c_str(), O_RDONLY | O_CLOEXEC));
            read_offset_ = 0;
            if (!reader_) {
                log::error("disk buffer: cannot open {}: {}", front.path.string(),
                           std::strerror(errno));
                return std::nullopt;
            }
        }
        if (auto rec = read_record(reader_.get(), read_offset_, front.size)) {
            peeked_len_ = rec->length;
            return std::move(rec->message);
        }
        // A record that passed the CRC when written fails now: the file was damaged on
        // disk. Skip the rest of this segment rather than replay garbage.
        if (segments_.size() == 1) writer_.reset();
        const auto lost = drop_front_segment();
        corrupt_ += lost;
        log::error("disk buffer: corrupt segment, skipped {} records", lost);
    }
    return std::nullopt;
}

void DiskBuffer::pop() {
    if (peeked_len_ == 0 || segments_.empty()) return;  // nothing was peeked
    auto& front = segments_.front();
    read_offset_ += peeked_len_;
    peeked_len_ = 0;
    ++front.consumed;
    --records_;
    if (front.consumed == front.records) {
        // Fully replayed: delete the file. If it is also the segment being written, close
        // the writer first; the next append opens a fresh segment.
        if (segments_.size() == 1) writer_.reset();
        drop_front_segment();
    }
}

std::uint64_t DiskBuffer::drop_front_segment() {
    auto& front = segments_.front();
    const std::uint64_t remaining = front.records - front.consumed;
    records_ -= remaining;
    bytes_ -= front.size;
    reader_.reset();
    read_offset_ = 0;
    peeked_len_ = 0;
    std::error_code ec;
    std::filesystem::remove(front.path, ec);  // unlink; ignore "already gone"
    segments_.pop_front();
    return remaining;
}

void DiskBuffer::enforce_size_cap() {
    // Never evict the segment being written (the back one).
    while (bytes_ > options_.max_bytes && segments_.size() > 1) {
        const auto lost = drop_front_segment();
        evicted_ += lost;
        log::warn("disk buffer over {} bytes: evicted oldest segment ({} records)",
                  options_.max_bytes, lost);
    }
}

void DiskBuffer::sync() {
    if (writer_ && dirty_) {
        ::fsync(writer_.get());
        dirty_ = false;
    }
}

}  // namespace plantpulse
