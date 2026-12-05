// PlantPulse edge collector: polls Modbus TCP devices and publishes readings over MQTT.
//
// Threads:
//   main       - setup, then waits for SIGINT/SIGTERM, then runs the shutdown sequence
//   scheduler  - Poller: ticks every poll interval, submits one poll per idle device
//   pool (N)   - ThreadPool workers: do the Modbus reads and push Readings to the queue
//   publisher  - pops Readings, serialises to JSON, publishes to MQTT
//   stats      - logs counters every 10 s
//   mosquitto  - libmosquitto's own network thread

#include <condition_variable>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <mutex>
#include <string>
#include <string_view>
#include <thread>

#include "bounded_queue.hpp"
#include "config.hpp"
#include "log.hpp"
#include "modbus_client.hpp"
#include "mqtt_publisher.hpp"
#include "poller.hpp"
#include "reading.hpp"
#include "stats.hpp"
#include "thread_pool.hpp"

using namespace plantpulse;

namespace {

struct Args {
    std::string config_path = "/etc/plantpulse/collector.json";
    int poll_ms_override = 0;
    std::string log_level = "info";
};

Args parse_args(int argc, char** argv) {
    Args a;
    for (int i = 1; i < argc; ++i) {
        const std::string_view arg = argv[i];
        auto value = [&]() -> std::string {
            if (i + 1 >= argc) throw std::invalid_argument(std::string(arg) + " needs a value");
            return argv[++i];
        };
        if (arg == "--config") a.config_path = value();
        else if (arg == "--poll-ms") a.poll_ms_override = std::stoi(value());
        else if (arg == "--log-level") a.log_level = value();
        else if (arg == "--help" || arg == "-h") {
            std::cout << "usage: plantpulse-collector [--config FILE] [--poll-ms N] "
                         "[--log-level debug|info|warn|error]\n"
                         "env: POLL_INTERVAL_MS overrides the config poll interval\n";
            std::exit(0);
        } else {
            throw std::invalid_argument("unknown argument " + std::string(arg));
        }
    }
    // The command-line flag wins over the environment variable.
    if (a.poll_ms_override == 0) {
        if (const char* env = std::getenv("POLL_INTERVAL_MS")) a.poll_ms_override = std::stoi(env);
    }
    return a;
}

void log_stats(const CollectorStats& s, std::size_t queue_depth) {
    auto v = [](const std::atomic<std::uint64_t>& c) { return c.load(std::memory_order_relaxed); };
    log::info(
        "stats polls_ok={} poll_errors={} overruns={} backoff_skips={} dropped_queue_full={} "
        "published={} publish_failed={} queue_depth={}",
        v(s.polls_ok), v(s.poll_errors), v(s.poll_overruns), v(s.polls_skipped_backoff),
        v(s.readings_dropped_queue_full), v(s.published), v(s.publish_failed), queue_depth);
}

}  // namespace

int main(int argc, char** argv) {
    Config config;
    try {
        const Args args = parse_args(argc, argv);
        log::set_level(log::parse_level(args.log_level));
        config = load_config(args.config_path);
        if (args.poll_ms_override > 0) {
            if (args.poll_ms_override < 10) throw ConfigError("poll interval must be >= 10 ms");
            config.poll_interval = std::chrono::milliseconds(args.poll_ms_override);
        }
    } catch (const std::exception& e) {
        log::error("startup: {}", e.what());
        return 2;
    }

    // Block SIGINT/SIGTERM before creating any thread. New threads inherit the mask, so no
    // worker can be interrupted by a signal; main() collects them synchronously with
    // sigwait() below. This avoids async signal handlers, which may only call a handful of
    // async-signal-safe functions.
    sigset_t signals;
    sigemptyset(&signals);
    sigaddset(&signals, SIGINT);
    sigaddset(&signals, SIGTERM);
    pthread_sigmask(SIG_BLOCK, &signals, nullptr);

    log::info("plantpulse-collector site={} devices={} poll={}ms workers={} mqtt={}:{}",
              config.site, config.devices.size(), config.poll_interval.count(),
              config.worker_threads, config.mqtt.host, config.mqtt.port);

    // Objects are declared in dependency order. The shutdown sequence below tears the
    // pipeline down front to back explicitly, rather than relying on destruction order.
    MosquittoLibrary mosquitto_lib;
    MqttPublisher publisher(config.mqtt);
    CollectorStats stats;
    BoundedQueue<Reading> queue(config.queue_capacity);
    ThreadPool pool(config.worker_threads);

    const auto timeout = config.modbus_timeout;
    Poller poller(
        config,
        [timeout](const DeviceConfig& d) -> std::unique_ptr<RegisterReader> {
            return std::make_unique<ModbusClient>(d.host, d.port, d.unit_id, timeout);
        },
        pool, queue, stats);

    std::jthread publisher_thread([&] {
        // pop() returns nullopt only once the queue is closed and empty.
        while (auto reading = queue.pop()) {
            const auto topic = topic_for(config.mqtt.topic_prefix, config.site, reading->machine);
            if (publisher.publish(topic, to_json(*reading, config.site)))
                CollectorStats::inc(stats.published);
            else
                CollectorStats::inc(stats.publish_failed);  // M2: spill to disk buffer instead
        }
    });

    std::jthread stats_thread([&](std::stop_token st) {
        std::mutex m;
        std::condition_variable_any cv;
        std::unique_lock lock(m);
        while (!cv.wait_for(lock, st, std::chrono::seconds(10), [] { return false; }) &&
               !st.stop_requested())
            log_stats(stats, queue.size());
    });

    if (!publisher.wait_connected(std::chrono::seconds(10)))
        log::warn("mqtt not connected yet; polling anyway (until M2's disk buffer, readings are "
                  "dropped and counted as publish_failed while the broker is down)");
    poller.start();

    int sig = 0;
    sigwait(&signals, &sig);
    log::info("received signal {}, shutting down", sig);

    // Shutdown, front to back, so nothing is lost inside the process:
    poller.stop();      // 1. no new polls; waits for in-flight polls to finish
    queue.close();      // 2. publisher drains what is queued, then pop() returns nullopt
    publisher_thread.join();
    stats_thread.request_stop();
    stats_thread.join();
    log_stats(stats, queue.size());
    // 3. pool, publisher (disconnect + stop network thread) and library are released by
    //    their destructors as main() returns.
    return 0;
}
