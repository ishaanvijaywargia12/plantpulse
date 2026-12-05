#!/usr/bin/env bash
# Ingest-outage test: the database path must lose nothing while the ingest service is down,
# and must catch up. It also measures ingest throughput: the backlog that builds up in the
# broker during the outage is written as fast as ingest can go.
#
#  1. Recreate the collector (a fresh boot_id, so its seq starts at 0) polling every POLL_MS.
#  2. Stop ingest for OUTAGE_S. The broker queues messages for ingest's persistent session.
#  3. Start ingest; time until it has caught up (newest row in the DB < 1 s old).
#  4. Stop the collector (it logs its final polls_ok), let ingest drain, then check that the
#     rows of that collector run are exactly seq 0..polls_ok-1: nothing lost, nothing doubled.
#
# usage: scripts/ingest_outage_test.sh   (env: POLL_MS=10 OUTAGE_S=120)
set -euo pipefail
cd "$(dirname "$0")/.."
POLL_MS=${POLL_MS:-10}
OUTAGE_S=${OUTAGE_S:-120}
OUT=results/ingest-outage-$(date +%Y%m%d-%H%M%S)
mkdir -p "$OUT"
sql() { docker compose exec -T timescaledb psql -U postgres -d plantpulse -Atq -c "$1"; }
now() { python3 -c 'import time; print(f"{time.time():.3f}")'; }

scripts/init_env.sh
POLL_INTERVAL_MS=$POLL_MS docker compose up -d --build --wait >/dev/null 2>&1
T_START=$(date -u +%Y-%m-%dT%H:%M:%SZ)
POLL_INTERVAL_MS=$POLL_MS docker compose up -d --force-recreate --wait collector >/dev/null 2>&1
sleep 10
BOOT=$(sql "SELECT max(boot_id) FROM telemetry")
echo "== collector run boot_id=$BOOT, $((3 * 1000 / POLL_MS)) msgs/s; stopping ingest for ${OUTAGE_S} s"
docker compose stop ingest >/dev/null 2>&1
sleep "$OUTAGE_S"
ROWS_BEFORE=$(sql "SELECT count(*) FROM telemetry WHERE boot_id = $BOOT")
echo "== starting ingest"
T_UP=$(now)
docker compose start ingest >/dev/null 2>&1
while true; do
  AGE=$(sql "SELECT coalesce(extract(epoch FROM now() - max(time)), 999) FROM telemetry WHERE boot_id = $BOOT")
  python3 -c "import sys; sys.exit(0 if float('$AGE') < 1.0 else 1)" && break
  sleep 0.25
done
T_CAUGHT=$(now)
ROWS_CAUGHT=$(sql "SELECT count(*) FROM telemetry WHERE boot_id = $BOOT")
echo "== caught up; stopping collector and letting ingest drain"
docker compose stop collector >/dev/null 2>&1
sleep 5
POLLS_OK=$(docker compose logs --no-log-prefix --since "$T_START" collector | grep -o 'stats polls_ok=[0-9]*' | tail -1 | cut -d= -f2)
read -r N MIN MAX < <(sql "SELECT count(*), min(seq), max(seq) FROM telemetry WHERE boot_id = $BOOT" | tr '|' ' ')
# seq is per machine: sum over machines of (max - min + 1) is the number of distinct readings.
EXPECTED_SPAN=$(sql "SELECT sum(max_seq - min_seq + 1) FROM (SELECT machine, min(seq) AS min_seq, max(seq) AS max_seq FROM telemetry WHERE boot_id = $BOOT GROUP BY machine) s")
MIN_SEQ=$(sql "SELECT max(min_seq) FROM (SELECT min(seq) AS min_seq FROM telemetry WHERE boot_id = $BOOT GROUP BY machine) s")
DUPES=$(curl -s 'http://localhost:9090/api/v1/query?query=sum(plantingest_rows_duplicate_total)' | python3 -c 'import sys,json; r=json.load(sys.stdin)["data"]["result"]; print(int(float(r[0]["value"][1])) if r else 0)')
docker compose start collector >/dev/null 2>&1

python3 - "$OUT" "$POLL_MS" "$OUTAGE_S" "$T_UP" "$T_CAUGHT" "$ROWS_BEFORE" "$ROWS_CAUGHT" "$POLLS_OK" "$N" "$EXPECTED_SPAN" "$MIN_SEQ" "$DUPES" <<'PY'
import json, sys
out, poll, outage, t_up, t_caught, before, caught, polls_ok, n, span, min_seq, dupes = sys.argv[1:]
t_up, t_caught = float(t_up), float(t_caught)
backlog_written = int(caught) - int(before)
catch_up = t_caught - t_up
s = {
    "poll_interval_ms": int(poll), "offered_msgs_per_s": 3 * 1000 // int(poll), "ingest_outage_s": int(outage),
    "catch_up_s": round(catch_up, 2),
    "rows_written_during_catch_up": backlog_written,
    "catch_up_rows_per_s": round(backlog_written / catch_up) if catch_up > 0 else None,
    "collector_polls_ok": int(polls_ok), "rows_in_db_for_run": int(n),
    "seq_gaps": int(span) - int(n), "every_machine_starts_at_seq_0": int(min_seq) == 0,
    "duplicates_skipped_by_ingest": int(dupes),
}
s["zero_loss"] = s["rows_in_db_for_run"] == s["collector_polls_ok"] and s["seq_gaps"] == 0 and s["every_machine_starts_at_seq_0"]
json.dump(s, open(f"{out}/summary.json", "w"), indent=2)
print(json.dumps(s, indent=2))
print("INGEST OUTAGE TEST", "PASSED" if s["zero_loss"] else "FAILED", file=sys.stderr)
sys.exit(0 if s["zero_loss"] else 1)
PY
