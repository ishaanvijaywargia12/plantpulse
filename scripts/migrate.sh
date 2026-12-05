#!/usr/bin/env bash
# Apply idempotent schema changes to an existing database volume. (On a fresh volume the
# same scripts already ran as initdb scripts.) 01-schema.sh is not idempotent and is skipped.
set -euo pipefail
cd "$(dirname "$0")/.."
for f in deploy/timescaledb/0[2-9]-*.sh; do
  docker compose exec -T timescaledb bash "/docker-entrypoint-initdb.d/$(basename "$f")" >/dev/null
  echo "applied $(basename "$f")"
done
