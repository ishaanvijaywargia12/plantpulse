#!/usr/bin/env bash
# Live end-to-end check of anomaly detection: random faults in the running plant, detected by
# the detect service from TimescaleDB, scored against the simulator's ground truth with the
# same code as the offline evaluation.
#
#  1. Wait until the plant has run fault-free long enough: 11 min of history for the
#     EWMA warm-up, plus 15 min after the last fault for temperatures to settle. The
#     simulator process itself must be up for 11 min too: rows from before a restart would
#     give the warm-up a discontinuity (thermal state and load phase reset).
#  2. Restart detect (it warms up on that healthy history), then switch random faults on.
#  3. After LIVE_MIN minutes switch them off, wait for running faults to finish, and score.
#
# usage: scripts/live_detect_check.sh   (env: LIVE_MIN=30 FAULT_INTERVAL_S=300)
set -euo pipefail
cd "$(dirname "$0")/.."
LIVE_MIN=${LIVE_MIN:-30}
FAULT_INTERVAL_S=${FAULT_INTERVAL_S:-300}
SIM=http://localhost:${SIM_API_PORT:-18080}
OUT=results/m4-live-$(date +%Y%m%d-%H%M%S)
mkdir -p "$OUT"
now_ms() { python3 -c 'import time; print(int(time.time() * 1000))'; }
random_faults() { curl -sf -X POST "$SIM/random_faults" -H 'Content-Type: application/json' \
                    -d "{\"mean_interval_s\": $1}" >/dev/null; }
gt() { docker compose exec -T plant-sim cat /data/ground_truth.jsonl 2>/dev/null || true; }

scripts/init_env.sh >/dev/null
docker compose up -d --build --wait >/dev/null 2>&1
scripts/migrate.sh >/dev/null
random_faults 0

# 1. Healthy history: no fault active, the last fault ended >= 26 min ago, the simulator has
#    been up >= 11 min, and there are >= 11 min of rows.
while true; do
  SIM_UP_S=$(python3 -c '
import sys, datetime as d
t = d.datetime.fromisoformat(sys.argv[1][:26].rstrip("Z") + "+00:00")
print(int((d.datetime.now(d.timezone.utc) - t).total_seconds()))' \
    "$(docker inspect -f '{{.State.StartedAt}}' "$(docker compose ps -q plant-sim)")")
  QUIET_S=$(gt | python3 -c '
import json, sys, time
ends = [json.loads(l)["end_ts_ms"] for l in sys.stdin if l.strip()]
print(int(time.time() - max(ends) / 1000) if ends else 10**9)')
  ACTIVE=$(curl -sf "$SIM/faults")
  ROWS=$(docker compose exec -T timescaledb psql -U postgres -d plantpulse -Atq -c \
    "SELECT coalesce(min(n), 0) FROM (SELECT count(*) AS n FROM telemetry
     WHERE time > now() - interval '11 minutes' GROUP BY machine) s")
  if [ "$ACTIVE" = "[]" ] && [ "$QUIET_S" -ge 1560 ] && [ "$SIM_UP_S" -ge 660 ] \
     && [ "$ROWS" -ge 1250 ]; then break; fi
  echo "waiting for healthy history (fault-free ${QUIET_S}/1560 s, simulator up ${SIM_UP_S}/660 s, ${ROWS}/1250 rows)..."
  sleep 30
done

# 2. Fresh detector state, then faults.
docker compose restart detect >/dev/null 2>&1
sleep 20
T_FROM=$(now_ms)
random_faults "$FAULT_INTERVAL_S"
echo "== random faults on (mean ${FAULT_INTERVAL_S}s per machine) for ${LIVE_MIN} min"
sleep $((LIVE_MIN * 60))
random_faults 0

# 3. Let running faults finish (they may last up to 7 min), then give detect time to catch up.
until [ "$(curl -sf "$SIM/faults")" = "[]" ]; do sleep 10; done
T_TO=$(now_ms)
sleep 15
gt > "$OUT/ground_truth.jsonl"
docker compose run --rm --no-deps --user "$(id -u)" -v "$PWD/$OUT:/out" detect \
  python -m plantdetect.livecheck --ground-truth /out/ground_truth.jsonl \
  --from-ms "$T_FROM" --to-ms "$T_TO" --out /out | tee "$OUT/report.txt"

# A laptop that sleeps freezes the Docker VM: no samples, and the plant's physics pauses while
# the fault schedule's wall clock does not. Report any gap so such a run is not taken at face value.
docker compose exec -T timescaledb psql -U postgres -d plantpulse -Atq -c "
  SELECT 'largest sample gap: ' || round(coalesce(max(gap), 0)::numeric, 1) || ' s'
  FROM (SELECT extract(epoch FROM time - lag(time) OVER (PARTITION BY machine ORDER BY time)) AS gap
        FROM telemetry WHERE time BETWEEN to_timestamp($T_FROM / 1000.0) AND to_timestamp($T_TO / 1000.0)) g" \
  | tee -a "$OUT/report.txt"
echo "results in $OUT"
