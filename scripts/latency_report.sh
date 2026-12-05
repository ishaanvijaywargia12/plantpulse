#!/usr/bin/env bash
# End-to-end latency from TimescaleDB itself: every row carries the PLC sample time (time),
# when the collector got it (collected_at) and when the row was written (ingested_at).
# usage: scripts/latency_report.sh [window, default '5 minutes']
set -euo pipefail
cd "$(dirname "$0")/.."
WINDOW=${1:-5 minutes}
docker compose exec -T timescaledb psql -U postgres -d plantpulse -v window="$WINDOW" -P pager=off <<'SQL'
\echo Window: :window (rows written in that window)
WITH r AS (
  SELECT extract(epoch FROM ingested_at - time) * 1000         AS sample_to_db,
         extract(epoch FROM collected_at - time) * 1000        AS sample_to_collector,
         extract(epoch FROM ingested_at - collected_at) * 1000 AS collector_to_db
  FROM telemetry
  WHERE ingested_at > now() - (:'window')::interval
)
SELECT 'PLC sample -> row in DB' AS stage, count(*) AS rows,
       round(percentile_cont(0.50) WITHIN GROUP (ORDER BY sample_to_db)::numeric, 1) AS p50_ms,
       round(percentile_cont(0.99) WITHIN GROUP (ORDER BY sample_to_db)::numeric, 1) AS p99_ms,
       round(max(sample_to_db)::numeric, 1) AS max_ms
FROM r
UNION ALL
SELECT 'PLC sample -> collector', count(*),
       round(percentile_cont(0.50) WITHIN GROUP (ORDER BY sample_to_collector)::numeric, 1),
       round(percentile_cont(0.99) WITHIN GROUP (ORDER BY sample_to_collector)::numeric, 1),
       round(max(sample_to_collector)::numeric, 1)
FROM r
UNION ALL
SELECT 'collector -> row in DB (MQTT + ingest batch)', count(*),
       round(percentile_cont(0.50) WITHIN GROUP (ORDER BY collector_to_db)::numeric, 1),
       round(percentile_cont(0.99) WITHIN GROUP (ORDER BY collector_to_db)::numeric, 1),
       round(max(collector_to_db)::numeric, 1)
FROM r;
SQL
