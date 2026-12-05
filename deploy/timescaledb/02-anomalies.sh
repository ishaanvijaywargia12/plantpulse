#!/bin/bash
# Alarm events written by the detect service (M4). Idempotent: it runs once as an initdb
# script on a fresh volume, and again from scripts/migrate.sh on every `make up`.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-postgres}" --dbname "${POSTGRES_DB:-plantpulse}" \
     -v detect_pw="$DETECT_DB_PASSWORD" <<'SQL'
SET client_min_messages = warning;  -- re-runs: no "already exists, skipping" notices
-- One row per alarm. Low volume, so a plain table, not a hypertable.
CREATE TABLE IF NOT EXISTS anomalies (
    machine     text             NOT NULL,
    detector    text             NOT NULL,   -- rules | ewma | iforest
    signal      text             NOT NULL,   -- signal blamed when raised
    started_at  timestamptz      NOT NULL,   -- first anomalous sample
    raised_at   timestamptz      NOT NULL,   -- debounce satisfied: detection time
    ended_at    timestamptz,                 -- NULL while the alarm is open
    peak_score  double precision,
    created_at  timestamptz      NOT NULL DEFAULT now(),
    updated_at  timestamptz      NOT NULL DEFAULT now(),
    PRIMARY KEY (machine, detector, started_at)
);
CREATE INDEX IF NOT EXISTS anomalies_raised ON anomalies (raised_at DESC);

-- The detect service reads new rows by ingest time (see plantdetect/service.py).
CREATE INDEX IF NOT EXISTS telemetry_ingested_at ON telemetry (ingested_at);

SELECT 'CREATE ROLE detect LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'detect')
\gexec
ALTER ROLE detect PASSWORD :'detect_pw';
GRANT SELECT ON telemetry TO detect;
GRANT SELECT, INSERT, UPDATE ON anomalies TO detect;
GRANT SELECT ON anomalies TO grafana_reader;
SQL
