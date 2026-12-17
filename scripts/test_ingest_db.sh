#!/usr/bin/env bash
# Runs the ingest writer's integration test against the stack's TimescaleDB.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
export PLANTPULSE_TEST_DSN="host=timescaledb dbname=plantpulse user=postgres password=${POSTGRES_PASSWORD}"
# -e NAME (no value) passes the variable through without putting the password on the command line.
docker compose run --rm --no-deps -e PLANTPULSE_TEST_DSN ingest \
  python -m pytest -q -p no:cacheprovider tests/test_ingest.py -k 'writer or database'
