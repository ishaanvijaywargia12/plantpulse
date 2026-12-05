#include "log.hpp"

#include <atomic>
#include <chrono>
#include <iostream>
#include <mutex>

namespace plantpulse::log {
namespace {
std::atomic<Level> g_level{Level::Info};
std::mutex g_mutex;

constexpr std::string_view name_of(Level level) {
    switch (level) {
        case Level::Debug: return "DEBUG";
        case Level::Info: return "INFO";
        case Level::Warn: return "WARN";
        case Level::Error: return "ERROR";
    }
    return "?";
}
}  // namespace

void set_level(Level level) { g_level.store(level, std::memory_order_relaxed); }

Level parse_level(std::string_view name) {
    if (name == "debug") return Level::Debug;
    if (name == "warn") return Level::Warn;
    if (name == "error") return Level::Error;
    return Level::Info;
}

bool enabled(Level level) { return level >= g_level.load(std::memory_order_relaxed); }

void write(Level level, std::string_view message) {
    const auto now = std::chrono::floor<std::chrono::milliseconds>(std::chrono::system_clock::now());
    // Format outside the lock; only the write itself is serialised.
    std::string line = std::format("{:%FT%T}Z {:5} {}\n", now, name_of(level), message);
    std::lock_guard lock(g_mutex);
    std::cerr << line;
}

}  // namespace plantpulse::log
