// PlantPulse edge collector: polls Modbus TCP devices and publishes readings over MQTT.
//
// Threads:
//   main       - setup, then waits for SIGINT/SIGTERM, then runs the shutdown sequence
//   scheduler  - Poller: ticks every poll interval, submits one poll per idle device
//   pool (N)   - ThreadPool workers: do the Modbus reads and push Readings to the queue
//   publisher  - pops Readings, serialises to JSON, writes them to the disk log, publishes
//                them to MQTT, and removes them once the broker has acknowledged them
//   metrics    - prometheus-cpp's HTTP server threads (GET /metrics)
//   stats      - logs counters every 10 s
//   mosquitto  - libmosquitto's own network thread

#include <condition_variable>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <mutex>
#include <optional>
#include <string>
#include <string_view>
#include <thread>

#include "bounded_queue.hpp"
#include "config.hpp"
#include "disk_buffer.hpp"
#include "forwarder.hpp"
#include "log.hpp"
#include "metrics_exporter.hpp"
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
        "published={} acked={} spilled={} replayed={} buffered={} dropped_no_buffer={} "
        "buffer_errors={} evicted={} queue_depth={}",
        v(s.polls_ok), v(s.poll_errors), v(s.poll_overruns), v(s.polls_skipped_backoff),
        v(s.readings_dropped_queue_full), v(s.published), v(s.mqtt_acked), v(s.spilled_to_disk),
        v(s.replayed_from_disk), v(s.buffer_records), v(s.publish_failed),
        v(s.buffer_write_errors), v(s.buffer_evicted), queue_depth);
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

    log::info("plantpulse-collector site={} devices={} poll={}ms workers={} mqtt={}:{} buffer={}",
              config.site, config.devices.size(), config.poll_interval.count(),
              config.worker_threads, config.mqtt.host, config.mqtt.port,
              config.buffer.enabled ? config.buffer.dir : "off");

    // boot_id: this run's start time. Lets consumers tell runs apart, since seq restarts at 0.
    const auto boot_id = static_cast<std::uint64_t>(
        std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::system_clock::now().time_since_epoch())
            .count());

    // Objects are declared in dependency order. The shutdown sequence below tears the
    // pipeline down front to back explicitly, rather than relying on destruction order.
    CollectorStats stats;
    std::optional<DiskBuffer> buffer;  // engaged only when store-and-forward is enabled
    try {
        if (config.buffer.enabled)
            buffer.emplace(DiskBufferOptions{config.buffer.dir, config.buffer.segment_bytes,
                                             config.buffer.max_bytes});
    } catch (const std::exception& e) {
        log::error("startup: disk buffer: {}", e.what());
        return 2;
    }
    MosquittoLibrary mosquitto_lib;
    MqttPublisher publisher(config.mqtt, stats);
    Forwarder forwarder(publisher, buffer ? &*buffer : nullptr, stats, config.buffer.fsync_interval);
    BoundedQueue<Reading> queue(config.queue_capacity);
    ThreadPool pool(config.worker_threads);

    const auto timeout = config.modbus_timeout;
    Poller poller(
        config,
        [timeout](const DeviceConfig& d) -> std::unique_ptr<RegisterReader> {
            return std::make_unique<ModbusClient>(d.host, d.port, d.unit_id, timeout);
        },
        pool, queue, stats);

    std::unique_ptr<MetricsExporter> metrics;
    if (!config.metrics.bind.empty()) {
        try {
            metrics = std::make_unique<MetricsExporter>(
                config.metrics.bind,
                MetricsSources{&stats, [&poller] { return poller.device_status(); },
                               [&publisher] { return publisher.connected(); },
                               [&publisher] { return publisher.unacked(); },
                               [&queue] { return queue.size(); }});
            log::info("metrics on http://{}/metrics", config.metrics.bind);
        } catch (const std::exception& e) {
            // Metrics are useful but not essential: keep collecting data without them.
            log::error("metrics endpoint disabled: cannot bind {}: {}", config.metrics.bind, e.what());
        }
    }

    // The publisher thread is the only user of `forwarder` and `buffer`.
    std::jthread publisher_thread([&] {
        for (;;) {
            // Wake at least every 100 ms so the disk backlog drains even with no new readings.
            if (auto reading = queue.pop_for(std::chrono::milliseconds(100))) {
                const auto topic = topic_for(config.mqtt.topic_prefix, config.site, reading->machine);
                forwarder.handle(topic, to_json(*reading, config.site, boot_id));
            } else if (queue.drained()) {
                break;  // shutdown: queue closed and empty
            }
            forwarder.drain(256);  // bounded, so live readings are never starved
            forwarder.maybe_sync();
        }
        // Last, bounded attempt to empty the disk backlog. Whatever is left stays on disk
        // and is replayed by the next run.
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(3);
        while (forwarder.backlog() && publisher.connected() &&
               std::chrono::steady_clock::now() < deadline)
            if (forwarder.drain(1024) == 0) std::this_thread::sleep_for(std::chrono::milliseconds(50));
        if (buffer) buffer->sync();
    });

    std::jthread stats_thread([&](std::stop_token st) {
        std::mutex m;
        std::condition_variable_any cv;
        std::unique_lock lock(m);
        while (!cv.wait_for(lock, st, std::chrono::seconds(10), [] { return false; }) &&
               !st.stop_requested())
            log_stats(stats, queue.size());
    });

    // Give the broker a moment so a normal start publishes directly, but never hold up
    // polling for long: with the disk buffer on, nothing is lost while it is unreachable.
    if (!publisher.wait_connected(std::chrono::seconds(2)))
        log::warn("mqtt not connected yet; polling anyway ({})",
                  buffer ? "readings are buffered on disk" : "readings are dropped: buffer is off");
    poller.start();

    int sig = 0;
    sigwait(&signals, &sig);
    log::info("received signal {}, shutting down", sig);

    // Shutdown, front to back, so nothing is lost inside the process:
    poller.stop();   // 1. no new polls; waits for in-flight polls to finish
    queue.close();   // 2. publisher forwards what is queued, tries to drain the disk backlog
    publisher_thread.join();
    // 3. give the broker a moment to acknowledge what was sent, then remove it from the log.
    //    Anything it does not acknowledge stays there and the next run sends it again.
    if (publisher.unacked() > 0 && publisher.connected())
        publisher.wait_for_acks(std::chrono::seconds(5));
    forwarder.drain(0);
    if (buffer && !buffer->empty())
        log::info("{} messages kept on disk for the next run", buffer->records());
    else if (!buffer && publisher.unacked() > 0)
        log::warn("{} messages unacknowledged at shutdown and lost: buffer is off",
                  publisher.unacked());
    stats_thread.request_stop();
    stats_thread.join();
    log_stats(stats, queue.size());
    // 4. metrics server, pool, MQTT client (disconnect + stop network thread), library and
    //    disk buffer are released by their destructors as main() returns.
    return 0;
}
