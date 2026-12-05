#pragma once
// The one seam between polling logic and the network. ModbusClient implements it for real
// devices; tests implement it with a fake. An OPC UA client (M2b) would implement it too.

#include <cstdint>
#include <string>
#include <vector>

namespace plantpulse {

struct ReadResult {
    std::vector<std::uint16_t> registers;
    std::string error;  // empty on success
    bool ok() const { return error.empty(); }
};

class RegisterReader {
public:
    virtual ~RegisterReader() = default;
    // Read `count` holding registers starting at `address`. Connects lazily if needed.
    virtual ReadResult read_holding(std::uint16_t address, std::uint16_t count) = 0;
    // Drop the connection; the next read reconnects. Called after errors.
    virtual void reset() = 0;
};

}  // namespace plantpulse
