#!/usr/bin/env bash
# Broker-outage test for store-and-forward.
#
#   1. Start the stack with a fast poll rate, and a probe subscribed with a persistent
#      session (the broker keeps its subscription across a restart).
#   2. After WARM_S seconds, stop Mosquitto for OUTAGE_S seconds, then start it again.
#   3. Sample the collector's /metrics every 0.5 s throughout.
#   4. Report: messages lost (per-machine seq gaps), duplicates, disk-buffer peak, time to
#      reconnect, and time to drain the backlog.
#
# Usage: scripts/outage_test.sh   (env: POLL_MS=100 WARM_S=15 OUTAGE_S=30 RECOVER_S=30
#                                       RESTART_COLLECTOR=1 also restarts the collector mid-outage,
#                                       so the backlog must survive on disk, not just in memory)
set -euo pipefail
cd "$(dirname "$0")/.."

POLL_MS=${POLL_MS:-100}
WARM_S=${WARM_S:-15}
OUTAGE_S=${OUTAGE_S:-30}
RECOVER_S=${RECOVER_S:-30}
RESTART_COLLECTOR=${RESTART_COLLECTOR:-0}
METRICS_URL=${METRICS_URL:-http://localhost:9464/metrics}
STAMP=$(date +%Y%m%d-%H%M%S)
OUT=results/outage-${STAMP}
mkdir -p "$OUT"

now() { python3 -c 'import time; print(f"{time.time():.3f}")'; }
metric() { awk -v m="$1" '$1==m {print $2}' "$2"; }

T_START=$(date -u +%Y-%m-%dT%H:%M:%SZ)
echo "== starting stack (poll ${POLL_MS} ms)"
POLL_INTERVAL_MS=$POLL_MS docker compose up -d --build --wait >/dev/null 2>&1
sleep 3

PROBE_S=$((WARM_S + OUTAGE_S + RECOVER_S + 5))
echo "== probe subscribed for ${PROBE_S} s (persistent session)"
docker compose run --rm -T --no-deps plant-sim python -m tools.mqtt_probe \
  --host mosquitto --seconds "$PROBE_S" --persistent --client-id "outage-probe-$STAMP" \
  --expect pump-01,motor-01,conveyor-01 > "$OUT/probe.json" 2> "$OUT/probe.err" &
PROBE_PID=$!

# Metrics sampler: t, mqtt_connected, buffer_records, spilled, replayed, acked
(
  echo "t,connected,buffer_records,spilled,replayed,acked" > "$OUT/metrics.csv"
  while true; do
    if curl -sf "$METRICS_URL" > "$OUT/.m" 2>/dev/null; then
      echo "$(now),$(metric plantpulse_mqtt_connected "$OUT/.m"),$(metric plantpulse_buffer_records "$OUT/.m"),$(metric plantpulse_buffer_spilled_total "$OUT/.m"),$(metric plantpulse_buffer_replayed_total "$OUT/.m"),$(metric plantpulse_mqtt_acked_total "$OUT/.m")" >> "$OUT/metrics.csv"
    fi
    sleep 0.5
  done
) 2>/dev/null &
SAMPLER_PID=$!
stop_sampler() { { kill "$SAMPLER_PID" && wait "$SAMPLER_PID"; } 2>/dev/null || true; }
trap stop_sampler EXIT

sleep $((WARM_S + 3))
echo "== stopping broker for ${OUTAGE_S} s"
T_DOWN=$(now)
docker compose stop mosquitto >/dev/null 2>&1
if [ "$RESTART_COLLECTOR" = "1" ]; then
  sleep $((OUTAGE_S / 2))
  echo "== restarting collector while the broker is down"
  docker compose restart collector >/dev/null 2>&1
  sleep $((OUTAGE_S - OUTAGE_S / 2))
else
  sleep "$OUTAGE_S"
fi
echo "== starting broker"
docker compose start mosquitto >/dev/null 2>&1
T_UP=$(now)

wait $PROBE_PID || true
stop_sampler
# The collector logs its final counters on shutdown; used below to check that nothing was
# lost at the end of the first run (after its last message the probe saw).
docker compose logs --no-log-prefix --since "$T_START" collector > "$OUT/collector.log" 2>&1 || true
cp "$OUT/.m" "$OUT/final-metrics.txt"; rm -f "$OUT/.m"

python3 - "$OUT" "$T_DOWN" "$T_UP" "$POLL_MS" "$OUTAGE_S" "$RESTART_COLLECTOR" <<'PY'
import csv, json, sys
out, t_down, t_up, poll_ms, outage_s = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
restarted = sys.argv[6] == "1"
import re
rows = [r for r in csv.DictReader(open(f"{out}/metrics.csv")) if r["buffer_records"]]
for r in rows:
    for k in r: r[k] = float(r[k])
probe = json.load(open(f"{out}/probe.json"))
after_up = [r for r in rows if r["t"] >= t_up]
reconnect = next((r["t"] for r in after_up if r["connected"] == 1), None)
peak = max((r["buffer_records"] for r in rows), default=0)
drained = next((r["t"] for r in after_up if r["connected"] == 1 and r["buffer_records"] == 0), None)
summary = {
    "poll_interval_ms": poll_ms,
    "devices": 3,
    "outage_s": outage_s,
    "collector_restarted_mid_outage": restarted,
    "collector_runs_seen": max(m["collector_runs"] for m in probe["machines"].values()),
    "probe_messages": probe["messages"],
    "seq_gaps_total": sum(m["seq_gaps"] for m in probe["machines"].values()),
    "duplicates_total": sum(m["duplicates"] for m in probe["machines"].values()),
    "buffer_peak_records": int(peak),
    # Counters restart with the process, so these are for the last collector run only.
    "spilled_last_run": int(rows[-1]["spilled"]) if rows else None,
    "replayed_last_run": int(rows[-1]["replayed"]) if rows else None,
    "reconnect_after_broker_up_s": round(reconnect - t_up, 2) if reconnect else None,
    "drained_after_broker_up_s": round(drained - t_up, 2) if drained else None,
    "drain_after_reconnect_s": round(drained - reconnect, 2) if drained and reconnect else None,
    "sampling_resolution_s": 0.5,
    "probe_errors": probe["error_count"],
}
# Run boundaries. Inside a run, seq gaps already prove no loss. At the boundaries:
#  - every run after the first must start at seq 0 (nothing lost at its start);
#  - a run that ended must have its last seq == polls_ok - 1 for that run, i.e. the probe
#    received the very last reading that run produced.
boundary_problems = []
boots = sorted({int(b) for m in probe["machines"].values() for b in m["runs"]})
for name, m in probe["machines"].items():
    for i, b in enumerate(boots):
        r = m["runs"].get(str(b))
        if r is None:
            boundary_problems.append(f"{name}: no messages from run {b}")
        elif i > 0 and r["min_seq"] != 0:
            boundary_problems.append(f"{name}: run {b} starts at seq {r['min_seq']}")
if len(boots) > 1:
    log = open(f"{out}/collector.log").read()
    # Final stats line printed after "shutting down" in the earlier run.
    idx = log.find("shutting down")
    final = re.search(r"stats polls_ok=(\d+)", log[idx:]) if idx >= 0 else None
    if final:
        polls_first_run = int(final.group(1))
        seen = sum(m["runs"][str(boots[0])]["max_seq"] + 1 for m in probe["machines"].values())
        summary["first_run_polls_ok"] = polls_first_run
        summary["first_run_last_seq_plus_one_sum"] = seen
        if seen != polls_first_run:
            boundary_problems.append(f"first run produced {polls_first_run} readings, probe saw up to {seen}")
    else:
        boundary_problems.append("could not find the first run's final stats line")
summary["boundary_problems"] = boundary_problems
json.dump(summary, open(f"{out}/summary.json", "w"), indent=2)
print(json.dumps(summary, indent=2))
ok = not boundary_problems and summary["seq_gaps_total"] == 0 and summary["probe_errors"] == 0 and summary["replayed_last_run"]
print("OUTAGE TEST", "PASSED (zero loss)" if ok else "FAILED", file=sys.stderr)
sys.exit(0 if ok else 1)
PY
