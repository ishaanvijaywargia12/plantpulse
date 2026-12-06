#!/bin/bash
# Read-only role for the maintenance copilot (M5). Idempotent, like 02-anomalies.sh.
# The copilot's tools only read: telemetry and alarms. A model cannot write to the plant's
# database even if a tool were misused, because the role it connects as cannot.
set -euo pipefail

psql -v ON_ERROR_STOP=1 --username "${POSTGRES_USER:-postgres}" --dbname "${POSTGRES_DB:-plantpulse}" \
     -v copilot_pw="$COPILOT_DB_PASSWORD" <<'SQL'
SET client_min_messages = warning;
SELECT 'CREATE ROLE copilot LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'copilot')
\gexec
ALTER ROLE copilot PASSWORD :'copilot_pw';
ALTER ROLE copilot SET default_transaction_read_only = on;
ALTER ROLE copilot SET statement_timeout = '10s';
GRANT SELECT ON telemetry, anomalies TO copilot;
SQL
