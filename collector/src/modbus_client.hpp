#pragma once
// RAII wrapper around a libmodbus TCP context.
//
// libmodbus is a C library: modbus_new_tcp_pi() allocates a context that must be closed
// and freed. Holding it in a unique_ptr with a custom deleter means it is released on
// every path (normal destruction, exceptions, early returns) without manual cleanup code.
//
// Thread safety: a libmodbus context is not thread-safe. The Poller guarantees one
// in-flight poll per device, so each ModbusClient is only ever used by one thread at a time.

#include <chrono>
#include <memory>
#include <string>

#include "register_reader.hpp"

struct _modbus;  // libmodbus's opaque type; forward-declared to keep <modbus.h> out of headers
using modbus_t = _modbus;

namespace plantpulse {

class ModbusClient final : public RegisterReader {
public:
    ModbusClient(std::string host, int port, int unit_id, std::chrono::milliseconds timeout);

    ReadResult read_holding(std::uint16_t address, std::uint16_t count) override;
    void reset() override;

private:
    struct ContextDeleter {
        void operator()(modbus_t* ctx) const noexcept;
    };

    bool ensure_connected(std::string& error);

    std::string host_;
    int port_;
    int unit_id_;
    std::chrono::milliseconds timeout_;
    std::unique_ptr<modbus_t, ContextDeleter> ctx_;  // null when disconnected
};

}  // namespace plantpulse
