#!/bin/bash
# Runs once, on first start of an empty database volume (docker-entrypoint-initdb.d).
# Least privilege: the ingest service may only insert/select telemetry; Grafana may only read.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v ingest_pw="$INGEST_DB_PASSWORD" -v grafana_pw="$GRAFANA_DB_PASSWORD" <<'SQL'
CREATE EXTENSION IF NOT EXISTS timescaledb;

-- One row per collector reading. A wide table (one column per signal) rather than a narrow
-- (signal, value) table: the signal set is fixed by the register profile, rows stay small,
-- and "all signals of a machine at time t" -- what detectors and dashboards read -- is a
-- single row, not a pivot.
CREATE TABLE telemetry (
    time            timestamptz      NOT NULL,  -- PLC sample time (from the registers)
    site            text             NOT NULL,
    machine         text             NOT NULL,
    boot_id         bigint           NOT NULL,  -- collector run; seq restarts per run
    seq             bigint           NOT NULL,
    sample_counter  integer,
    temperature_c   double precision,           -- NULL = sensor fault (0xFFFF), never 0
    vibration_mm_s  double precision,
    current_a       double precision,
    speed_rpm       double precision,
    collected_at    timestamptz      NOT NULL,  -- collector received the Modbus response
    ingested_at     timestamptz      NOT NULL DEFAULT clock_timestamp()  -- row written
);

-- Hypertable: Postgres table partitioned into 1-day chunks by time. Queries over recent
-- data touch only recent chunks, and old chunks can be dropped whole (cheap retention).
SELECT create_hypertable('telemetry', by_range('time', INTERVAL '1 day'));

-- De-duplication key for at-least-once delivery (redelivered MQTT messages, disk-buffer
-- replays). Unique indexes on a hypertable must include the partitioning column; a
-- duplicate carries the same sample time, so including it changes nothing.
CREATE UNIQUE INDEX telemetry_dedup ON telemetry (machine, boot_id, seq, time);
-- The common query: one machine, recent time range.
CREATE INDEX telemetry_machine_time ON telemetry (machine, time DESC);

CREATE ROLE ingest LOGIN PASSWORD :'ingest_pw';
GRANT SELECT, INSERT ON telemetry TO ingest;

CREATE ROLE grafana_reader LOGIN PASSWORD :'grafana_pw';
GRANT SELECT ON telemetry TO grafana_reader;
SQL
