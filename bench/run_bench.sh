#!/usr/bin/env bash
# Collector throughput benchmark. For each case (devices, workers, poll interval) it starts
# the bench stack, waits WARM_S, then measures for MEASURE_S using the collector's own
# Prometheus counters (broker-acknowledged messages, overruns, poll latency histogram) and
# a `docker stats` CPU sample.
#
# usage: bench/run_bench.sh "devices:workers:poll_ms[:max_inflight] ..."  (default: CASES)
set -euo pipefail
cd "$(dirname "$0")"

# Each bench-plc process serves <= 400 devices and the collector <= 900 (libmodbus select()
# limit, see collector/src/config.hpp), so larger cases split devices over two PLC containers.
# 10 ms is the collector's minimum poll interval.
CASES=${1:-"50:4:10:200 100:4:10:200 200:4:10:200 400:4:10:200 800:4:10:200 400:16:10:200 800:16:10:200 800:16:10:20"}
WARM_S=${WARM_S:-5}
MEASURE_S=${MEASURE_S:-30}
STAMP=$(date +%Y%m%d-%H%M%S)
OUT=../results/bench-${STAMP}.csv
mkdir -p generated ../results
docker compose build -q 2>&1 | grep -i error || true
docker build -q --target runtime -t plantpulse/collector:dev ../collector >/dev/null

echo "devices,workers,poll_ms,max_inflight,offered_per_s,acked_per_s,overrun_per_s,poll_p50_ms,poll_p99_ms,collector_cpu_pct,broker_cpu_pct,plc_cpu_pct,dropped,errors" > "$OUT"

scrape() { curl -sf http://localhost:19464/metrics; }

for c in $CASES; do
  IFS=: read -r DEV WORK POLL INFL <<< "$c"
  INFL=${INFL:-20}
  python3 - "$DEV" "$WORK" "$POLL" "$INFL" > generated/collector.json <<'PY'
import json, sys
n, workers, poll, inflight = map(int, sys.argv[1:5])
print(json.dumps({
  "site": "bench", "poll_interval_ms": poll, "worker_threads": workers,
  "queue_capacity": 100000,
  "modbus": {"response_timeout_ms": 500},
  "mqtt": {"host": "mosquitto", "qos": 1, "client_id": "bench-collector", "max_unacked": 5000,
           "max_inflight": inflight},
  "buffer": {"enabled": True, "dir": "/tmp/buffer"},
  "metrics": {"bind": "0.0.0.0:9464"},
  "register_profiles": {"p": {"timestamp_address": 0, "counter_address": 4, "signals": [
      {"name": "temperature_c", "address": 10, "scale": 0.01},
      {"name": "vibration_mm_s", "address": 11, "scale": 0.01},
      {"name": "current_a", "address": 12, "scale": 0.01},
      {"name": "speed_rpm", "address": 13, "scale": 1}]}},
  "devices": [{"name": f"dev-{i:03}", "host": "bench-plc" if i < 400 else "bench-plc2",
               "port": 15000 + i % 400, "profile": "p"} for i in range(n)]}))
PY
  D1=$(( DEV < 400 ? DEV : 400 )); D2=$(( DEV > 400 ? DEV - 400 : 1 ))
  BENCH_DEVICES=$D1 BENCH_DEVICES2=$D2 docker compose up -d --force-recreate --wait >/dev/null 2>&1
  sleep "$WARM_S"
  scrape > generated/m0.txt; T0=$(python3 -c 'import time;print(time.time())')
  sleep $((MEASURE_S / 2))
  # One docker stats snapshot for all three containers (collector, broker, bench PLC).
  STATS=$(docker stats --no-stream --format '{{.Name}} {{.CPUPerc}}' | tr -d '%')
  CPU=$(awk '/bench-collector-1/ {print $2}' <<< "$STATS")
  BROKER_CPU=$(awk '/bench-mosquitto-1/ {print $2}' <<< "$STATS")
  PLC_CPU=$(awk '/bench-bench-plc/ {s += $2} END {print s}' <<< "$STATS")
  sleep $((MEASURE_S - MEASURE_S / 2))
  scrape > generated/m1.txt; T1=$(python3 -c 'import time;print(time.time())')
  python3 - "$DEV" "$WORK" "$POLL" "$T0" "$T1" "$CPU" "$BROKER_CPU" "$PLC_CPU" "$INFL" >> "$OUT" <<'PY'
import re, sys
dev, work, poll = map(int, sys.argv[1:4]); t0, t1, cpu, bcpu, pcpu = map(float, sys.argv[4:9]); infl = int(sys.argv[9])
def parse(path):
    m = {}
    for line in open(path):
        if line.startswith("#") or not line.strip(): continue
        k, v = line.rsplit(" ", 1)
        m[k] = float(v)
    return m
a, b = parse("generated/m0.txt"), parse("generated/m1.txt")
dt = t1 - t0
d = lambda k: b.get(k, 0) - a.get(k, 0)
total = lambda m, pat: sum(v for k, v in m.items() if re.fullmatch(pat, k))
# Poll-latency quantiles from the histogram delta (upper bound of the bucket that crosses q).
buckets = sorted((float(re.search(r'le="([^"]+)"', k).group(1)), d(k))
                 for k in b if k.startswith("plantpulse_poll_duration_seconds_bucket"))
count = d("plantpulse_poll_duration_seconds_count")
def q(p):
    for le, c in buckets:
        if count and c >= p * count: return le * 1000
    return float("inf")
dropped = total(b, r'plantpulse_readings_dropped_total\{.*\}') - total(a, r'plantpulse_readings_dropped_total\{.*\}')
errors = total(b, r'plantpulse_polls_total\{.*result="error"\}') - total(a, r'plantpulse_polls_total\{.*result="error"\}')
print(f"{dev},{work},{poll},{infl},{dev*1000/poll:.0f},{d('plantpulse_mqtt_acked_total')/dt:.0f},"
      f"{d('plantpulse_poll_overruns_total')/dt:.0f},{q(0.5):g},{q(0.99):g},{cpu:.0f},{bcpu:.0f},{pcpu:.0f},{dropped:.0f},{errors:.0f}")
PY
  tail -1 "$OUT"
done
docker compose down -v >/dev/null 2>&1
echo "results: $OUT"
column -s, -t < "$OUT"
