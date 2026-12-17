#!/usr/bin/env bash
# Kills the collector at 5,000 readings/s while the broker cannot answer, then checks that every
# reading it had taken still arrives. The outage test runs at 30/s, where almost nothing is
# waiting for an acknowledgement; here hundreds of messages are.
#
#   stopped  broker stopped, collector restarted (SIGTERM), broker started
#   hung     broker frozen, collector killed (SIGKILL) and started again, broker thawed
#
# Own containers and network, so it can run beside the stack. Usage: scripts/crash_test.sh
set -euo pipefail
cd "$(dirname "$0")/.."
DEVICES=50
OUT=results/crash
TMP=$(mktemp -d)
mkdir -p "$OUT"
docker build -q -t plantpulse/sim:dev sim >/dev/null
docker build -q --target bench-plc -t plantpulse/bench-plc:dev collector >/dev/null
docker build -q --target runtime -t plantpulse/collector:dev collector >/dev/null

cleanup() {
  docker rm -f pp-crash-probe pp-crash-collector pp-crash-plc pp-crash-broker >/dev/null 2>&1 || true
  docker volume rm pp-crash-log pp-crash-broker >/dev/null 2>&1 || true
  docker network rm pp-crash >/dev/null 2>&1 || true
}
trap 'cleanup; rm -rf "$TMP"' EXIT

# The shipped configuration, with the benchmark's devices at the fastest poll rate.
python3 - "$DEVICES" > "$TMP/collector.json" <<'PY'
import json, sys
c = json.load(open("collector/config/collector.json"))
c["poll_interval_ms"], c["worker_threads"] = 10, 16
c["mqtt"]["host"] = "pp-crash-broker"
c["devices"] = [{"name": f"dev-{i:03}", "host": "pp-crash-plc", "port": 15000 + i,
                 "profile": "rotating-machine-v1"} for i in range(int(sys.argv[1]))]
json.dump(c, sys.stdout)
PY
chmod 755 "$TMP"; chmod 644 "$TMP/collector.json"

polls() { curl -sf http://localhost:29464/metrics | awk '/^plantpulse_polls_total.*"ok"/ {s += $2} END {print s + 0}'; }

run_case() {
  local name=$1 before
  cleanup
  docker network create pp-crash >/dev/null
  docker run -d --name pp-crash-broker --network pp-crash -v pp-crash-broker:/mosquitto/data \
    -v "$PWD/deploy/mosquitto/mosquitto.conf:/mosquitto/config/mosquitto.conf:ro" eclipse-mosquitto:2.0 >/dev/null
  docker run -d --name pp-crash-plc --network pp-crash plantpulse/bench-plc:dev 15000 "$DEVICES" >/dev/null
  sleep 2
  docker run -d --name pp-crash-probe --network pp-crash plantpulse/sim:dev python -m tools.mqtt_probe \
    --host pp-crash-broker --persistent --client-id crash-probe --seconds 40 --max-gaps 1000000 >/dev/null
  sleep 2
  docker run -d --name pp-crash-collector --network pp-crash -p 127.0.0.1:29464:9464 \
    -v "$TMP:/config:ro" -v pp-crash-log:/var/lib/plantpulse/buffer \
    plantpulse/collector:dev --config /config/collector.json >/dev/null
  sleep 8
  if [ "$name" = stopped ]; then
    docker stop pp-crash-broker >/dev/null
    before=$(polls)
    docker restart pp-crash-collector >/dev/null
    sleep 2
    docker start pp-crash-broker >/dev/null
  else
    docker pause pp-crash-broker >/dev/null
    sleep 1
    before=$(polls)
    docker kill -s KILL pp-crash-collector >/dev/null
    docker start pp-crash-collector >/dev/null
    sleep 2
    docker unpause pp-crash-broker >/dev/null
  fi
  docker wait pp-crash-probe >/dev/null
  docker logs pp-crash-probe > "$TMP/probe.json" 2>/dev/null
  docker logs pp-crash-collector > "$TMP/collector.log" 2>&1
  python3 - "$name" "$before" "$TMP" > "$OUT/$name.json" <<'PY'
import json, re, sys
name, before, tmp = sys.argv[1], int(sys.argv[2]), sys.argv[3]
machines = json.load(open(f"{tmp}/probe.json"))["machines"]
log = open(f"{tmp}/collector.log").read()
first, second = sorted({b for m in machines.values() for b in m["runs"]}, key=int)
got = sum(m["runs"][first]["max_seq"] + 1 for m in machines.values())
# A clean shutdown logs its exact count. After SIGKILL the last scrape is a lower bound.
final = re.search(r"shutting down.*?stats polls_ok=(\d+)", log, re.S)
taken = int(final.group(1)) if final and name == "stopped" else before
gaps = sum(m["seq_gaps"] for m in machines.values())
starts = sum(m["runs"][b]["min_seq"] for m in machines.values() for b in (first, second))
recovered = re.search(r"recovered (\d+) records", log)
print(json.dumps({
    "case": name, "readings_per_s": len(machines) * 100,
    "taken_before_the_kill": taken, "arrived_from_that_run": got,
    "lost": max(0, taken - got) + gaps + starts,
    "recovered_from_disk": int(recovered.group(1)) if recovered else 0,
    "duplicates": sum(m["duplicates"] for m in machines.values())}, indent=2))
PY
  cat "$OUT/$name.json"
}

run_case stopped
run_case hung
grep -h '"lost"' "$OUT/stopped.json" "$OUT/hung.json" | grep -vq '"lost": 0,' && { echo "CRASH TEST FAILED" >&2; exit 1; }
echo "CRASH TEST PASSED (zero loss)" >&2
