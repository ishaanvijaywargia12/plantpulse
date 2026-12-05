#include "modbus_client.hpp"

#include <cerrno>
#include <format>

#include <modbus.h>

namespace plantpulse {

void ModbusClient::ContextDeleter::operator()(modbus_t* ctx) const noexcept {
    modbus_close(ctx);  // safe on a context that never connected
    modbus_free(ctx);
}

ModbusClient::ModbusClient(std::string host, int port, int unit_id,
                           std::chrono::milliseconds timeout)
    : host_(std::move(host)), port_(port), unit_id_(unit_id), timeout_(timeout) {}

bool ModbusClient::ensure_connected(std::string& error) {
    if (ctx_) return true;
    // The _pi ("protocol independent") variant resolves host names via getaddrinfo, so
    // Docker/Kubernetes service names work. Plain modbus_new_tcp() accepts only IP addresses.
    std::unique_ptr<modbus_t, ContextDeleter> ctx(
        modbus_new_tcp_pi(host_.c_str(), std::to_string(port_).c_str()));
    if (!ctx) {
        error = std::format("modbus_new_tcp_pi: {}", modbus_strerror(errno));
        return false;
    }
    const auto secs = static_cast<std::uint32_t>(timeout_.count() / 1000);
    const auto usecs = static_cast<std::uint32_t>((timeout_.count() % 1000) * 1000);
    modbus_set_response_timeout(ctx.get(), secs, usecs);
    modbus_set_slave(ctx.get(), unit_id_);
    if (modbus_connect(ctx.get()) == -1) {
        error = std::format("connect {}:{}: {}", host_, port_, modbus_strerror(errno));
        return false;  // ctx is freed here by its deleter
    }
    ctx_ = std::move(ctx);  // keep it only once it is connected
    return true;
}

ReadResult ModbusClient::read_holding(std::uint16_t address, std::uint16_t count) {
    ReadResult result;
    if (!ensure_connected(result.error)) return result;
    result.registers.resize(count);
    const int n = modbus_read_registers(ctx_.get(), address, count, result.registers.data());
    if (n != count) {
        result.registers.clear();
        result.error = n == -1 ? std::format("read: {}", modbus_strerror(errno))
                               : std::format("short read: {} of {} registers", n, count);
    }
    return result;
}

void ModbusClient::reset() { ctx_.reset(); }

}  // namespace plantpulse
