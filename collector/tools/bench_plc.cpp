// Benchmark PLC: N Modbus TCP servers (ports base .. base+N-1) built on libmodbus, so the
// device side is fast enough to find the collector's limit (the Python simulator is not).
//
// Each port gets its own thread, libmodbus context and register map, so nothing is shared
// between threads. Every request refreshes the timestamp and counter registers, matching
// the register layout of the real simulator (sim/plantsim/registers.py).
//
// libmodbus uses select(), so a process must stay below 1024 file descriptors. Each device
// here holds two (listener + client), so one bench-plc process serves at most ~500 devices.
//
// usage: plantpulse-bench-plc <base_port> <count>

#include <atomic>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <memory>
#include <string>
#include <thread>
#include <vector>

#include <modbus.h>
#include <unistd.h>

namespace {

struct ContextDeleter {
    void operator()(modbus_t* c) const noexcept { modbus_free(c); }
};
struct MappingDeleter {
    void operator()(modbus_mapping_t* m) const noexcept { modbus_mapping_free(m); }
};

std::uint64_t now_ms() {
    using namespace std::chrono;
    return static_cast<std::uint64_t>(
        duration_cast<milliseconds>(system_clock::now().time_since_epoch()).count());
}

void serve(int port) {
    std::unique_ptr<modbus_t, ContextDeleter> ctx(
        modbus_new_tcp_pi("0.0.0.0", std::to_string(port).c_str()));
    std::unique_ptr<modbus_mapping_t, MappingDeleter> map(modbus_mapping_new(0, 0, 14, 0));
    if (!ctx || !map) {
        std::fprintf(stderr, "port %d: setup failed\n", port);
        return;
    }
    auto* regs = map->tab_registers;
    regs[10] = 5000;  // 50.00 C
    regs[11] = 180;   // 1.80 mm/s
    regs[12] = 1500;  // 15.00 A
    regs[13] = 2950;  // rpm

    const int listener = modbus_tcp_pi_listen(ctx.get(), 4);
    if (listener < 0) {
        std::fprintf(stderr, "port %d: listen failed: %s\n", port, modbus_strerror(errno));
        return;
    }
    std::uint16_t counter = 0;
    std::uint8_t query[MODBUS_TCP_MAX_ADU_LENGTH];
    for (;;) {
        int listener_copy = listener;
        if (modbus_tcp_pi_accept(ctx.get(), &listener_copy) < 0) continue;
        for (;;) {  // serve this connection until the client goes away
            const int len = modbus_receive(ctx.get(), query);
            if (len < 0) break;
            if (len == 0) continue;  // not for us (other unit id)
            const auto ts = now_ms();
            for (int i = 0; i < 4; ++i) regs[i] = static_cast<std::uint16_t>(ts >> (48 - 16 * i));
            regs[4] = ++counter;
            if (modbus_reply(ctx.get(), query, len, map.get()) < 0) break;
        }
        modbus_close(ctx.get());  // closes the client socket; the listener stays open
    }
}

}  // namespace

int main(int argc, char** argv) {
    if (argc != 3) {
        std::fprintf(stderr, "usage: %s <base_port> <count>\n", argv[0]);
        return 2;
    }
    const int base = std::atoi(argv[1]);
    const int count = std::atoi(argv[2]);
    if (count < 1 || count > 500) {
        std::fprintf(stderr, "count must be 1..500 (select() FD_SETSIZE limit)\n");
        return 2;
    }
    std::vector<std::jthread> servers;
    servers.reserve(static_cast<std::size_t>(count));
    for (int i = 0; i < count; ++i) servers.emplace_back(serve, base + i);
    std::fprintf(stderr, "bench-plc: %d devices on ports %d-%d\n", count, base, base + count - 1);
    return 0;  // jthreads join (forever) here
}
