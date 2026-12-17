#pragma once
// Which published messages has the broker acknowledged?
//
// Messages are published on one thread and acknowledged on libmosquitto's, sometimes before
// the publish call has returned the message id. send() therefore holds the lock while it
// publishes, so an acknowledgement always finds its message. One that does not belong to a
// message in the window is ignored: libmosquitto can report a failed publish and still deliver
// the message later, and the Forwarder sends that one again anyway.

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <deque>
#include <mutex>
#include <optional>

namespace plantpulse {

class AckWindow {
public:
    // `publish` returns the message id, or nullopt if the client refused the message.
    template <class Publish>
    bool send(Publish publish) {
        std::lock_guard lock(mutex_);
        const std::optional<int> mid = publish();
        if (mid) window_.push_back({*mid, false});
        return mid.has_value();
    }

    bool acknowledge(int mid) {  // false if no message in the window has this id
        std::lock_guard lock(mutex_);
        const auto it = std::find_if(window_.begin(), window_.end(), [mid](const Entry& e) {
            return e.mid == mid && !e.acked;
        });
        if (it == window_.end()) return false;
        it->acked = true;
        while (!window_.empty() && window_.front().acked) {
            window_.pop_front();
            ++settled_;
        }
        return true;
    }

    // Number of messages acknowledged with nothing older still outstanding.
    std::uint64_t settled() const {
        std::lock_guard lock(mutex_);
        return settled_;
    }

    // Messages from the oldest unacknowledged one onwards.
    std::size_t size() const {
        std::lock_guard lock(mutex_);
        return window_.size();
    }

private:
    struct Entry {
        int mid;
        bool acked;
    };
    mutable std::mutex mutex_;
    std::deque<Entry> window_;
    std::uint64_t settled_ = 0;
};

}  // namespace plantpulse
