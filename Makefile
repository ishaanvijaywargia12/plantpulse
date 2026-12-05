# One-command entry points. Everything runs in Docker; no local toolchain needed.
.PHONY: help env test test-sim test-collector test-ingest test-detect test-ingest-db up down \
        clean logs m1 m2 m3 m4 probe fault metrics outage outage-restart bench latency \
        ingest-outage eval detect-live

PROBE_SECONDS ?= 30
SIM_API_PORT ?= 18080

help:
	@echo "make test            - simulator, ingest, detect (pytest); collector (GoogleTest under ASan/UBSan and TSan)"
	@echo "make up | down | logs   (down keeps data; 'make clean' also deletes volumes)"
	@echo "make m1              - tests, stack, end-to-end MQTT probe (milestone 1)"
	@echo "make m2              - tests + both broker-outage tests (milestone 2)"
	@echo "make m3              - tests, stack, DB integration test, latency report (milestone 3)"
	@echo "make m4              - tests, offline detector evaluation, live detection check (~45-75 min)"
	@echo "make eval            - offline evaluation: train, tune on validation, score on test (~3 min)"
	@echo "make detect-live     - live check: random faults for LIVE_MIN (30) minutes, scored"
	@echo "make probe           - measure MQTT traffic for PROBE_SECONDS (stack must be up)"
	@echo "make fault M=pump-01 T=overheat D=120   - inject a fault by hand"
	@echo "make metrics         - show the collector's Prometheus metrics"
	@echo "make outage          - broker-outage test (store-and-forward, zero-loss check)"
	@echo "make outage-restart  - same, and restart the collector mid-outage"
	@echo "make ingest-outage   - stop ingest for a while; prove no rows lost; measure catch-up"
	@echo "make latency         - sample-to-DB latency from TimescaleDB (stack must be up)"
	@echo "make bench           - throughput sweep with the libmodbus bench PLC (~6 min)"
	@echo "Grafana: http://localhost:3000   Prometheus: http://localhost:9090"

env:
	@scripts/init_env.sh

test: test-sim test-collector test-ingest test-detect

test-sim:
	docker build -q -t plantpulse/sim:dev sim >/dev/null
	docker run --rm plantpulse/sim:dev python -m pytest -q -p no:cacheprovider

test-collector:
	docker build -q --target test -t plantpulse/collector-test:dev collector >/dev/null
	docker run --rm plantpulse/collector-test:dev

test-ingest:
	docker build -q -t plantpulse/ingest:dev ingest >/dev/null
	docker run --rm plantpulse/ingest:dev python -m pytest -q -p no:cacheprovider

# The detect image builds from the repo root and trains its models during the build.
test-detect:
	docker build -q -f detect/Dockerfile -t plantpulse/detect:dev . >/dev/null
	docker run --rm plantpulse/detect:dev python -m pytest -q -p no:cacheprovider

# Integration test against the running TimescaleDB (as superuser; it deletes its own rows).
test-ingest-db: env
	scripts/test_ingest_db.sh

up: env
	docker compose up -d --build --wait
	scripts/migrate.sh

down:
	docker compose down

clean:
	docker compose down -v

logs:
	docker compose logs -f --tail=50

probe:
	docker compose run --rm --no-deps plant-sim python -m tools.mqtt_probe \
	  --host mosquitto --seconds $(PROBE_SECONDS) --expect pump-01,motor-01,conveyor-01

fault:
	curl -sf -X POST localhost:$(SIM_API_PORT)/faults -H 'Content-Type: application/json' \
	  -d '{"machine":"$(M)","type":"$(T)","duration_s":$(or $(D),60)}' && echo

metrics:
	curl -s localhost:9464/metrics | grep '^plantpulse_'

outage:
	scripts/outage_test.sh

outage-restart:
	RESTART_COLLECTOR=1 scripts/outage_test.sh

ingest-outage:
	scripts/ingest_outage_test.sh

latency:
	scripts/latency_report.sh

bench:
	bench/run_bench.sh

eval:
	scripts/eval.sh

detect-live:
	scripts/live_detect_check.sh

m1: test up probe
	@echo "M1 OK: stack is up; 'make logs' to watch, 'make down' to stop."

m2: test outage outage-restart
	@echo "M2 OK: zero-loss outage tests passed; results in results/."

m3: test up test-ingest-db
	@echo "waiting 60 s for data..." && sleep 60
	# Only rows written in the last 45 s, so a backlog from an earlier run cannot skew it.
	scripts/latency_report.sh '45 seconds'
	@echo "M3 OK: dashboards at http://localhost:3000"

# The live check waits for 26 fault-free minutes before it starts (EWMA warm-up and thermal
# settling), so on a stack that just had faults the whole target can take over an hour.
m4: test eval detect-live
	@echo "M4 OK: offline report in results/m4/report.md; live check in results/m4-live-*/"
