# One-command entry points. Everything runs in Docker; no local toolchain needed.
.PHONY: help env test test-sim test-collector test-ingest test-detect test-ingest-db up down \
        clean logs m1 m2 m3 m4 probe fault metrics outage outage-restart bench latency \
        ingest-outage crash eval detect-live test-copilot retrieval-eval copilot-baseline \
        copilot-eval copilot-eval-local ask m5

PROBE_SECONDS ?= 30
SIM_API_PORT ?= 18080

help:
	@echo "make test            - simulator, ingest, detect (pytest); collector (GoogleTest under ASan/UBSan and TSan)"
	@echo "make up | down | logs   (down keeps data; 'make clean' also deletes volumes)"
	@echo "make m1              - tests, stack, end-to-end MQTT probe (milestone 1)"
	@echo "make m2              - tests + both broker-outage tests (milestone 2)"
	@echo "make m3              - tests, stack, DB integration test, latency report (milestone 3)"
	@echo "make m4              - tests, offline detector evaluation, live detection check (~45-75 min)"
	@echo "make eval            - offline evaluation: train, tune on validation, score on test (~5 min)"
	@echo "make detect-live     - live check: random faults for LIVE_MIN (30) minutes, scored"
	@echo "make m5              - tests, retrieval eval, baseline and local-model copilot eval (free)"
	@echo "make retrieval-eval  - score manual search (BM25) on labelled queries; no LLM"
	@echo "make copilot-baseline - score the no-LLM lookup-table baseline on the scenarios"
	@echo "make copilot-eval-local - score the copilot with a free local model (Ollama, qwen3:8b; slow)"
	@echo "make copilot-eval    - score the copilot with Claude (needs ANTHROPIC_API_KEY; costs money)"
	@echo "make ask Q=\"why did pump-01 alarm?\"  - ask the copilot about the live plant"
	@echo "make probe           - measure MQTT traffic for PROBE_SECONDS (stack must be up)"
	@echo "make fault M=pump-01 T=overheat D=120   - inject a fault by hand"
	@echo "make metrics         - show the collector's Prometheus metrics"
	@echo "make outage          - broker-outage test (store-and-forward, zero-loss check)"
	@echo "make outage-restart  - same, and restart the collector mid-outage"
	@echo "make crash           - kill the collector at 5,000 readings/s with the broker down or hung"
	@echo "make ingest-outage   - stop ingest for a while; prove no rows lost; measure catch-up"
	@echo "make latency         - sample-to-DB latency from TimescaleDB (stack must be up)"
	@echo "make bench           - throughput sweep with the libmodbus bench PLC (~6 min)"
	@echo "Grafana: http://localhost:3000   Prometheus: http://localhost:9090"

env:
	@scripts/init_env.sh

test: test-sim test-collector test-ingest test-detect test-copilot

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

test-copilot:
	docker build -q -f copilot/Dockerfile -t plantpulse/copilot:dev . >/dev/null
	docker run --rm --entrypoint python plantpulse/copilot:dev -m pytest -q -p no:cacheprovider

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

crash:
	scripts/crash_test.sh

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

retrieval-eval:
	docker build -q -f copilot/Dockerfile -t plantpulse/copilot:dev . >/dev/null
	docker run --rm plantpulse/copilot:dev retrieval-eval

copilot-baseline:
	scripts/copilot_eval.sh baseline

copilot-eval:
	scripts/copilot_eval.sh claude

copilot-eval-local:
	scripts/copilot_eval.sh ollama

# Uses the native Ollama app by default (see compose.yaml, OLLAMA_URL).
ask: env
	docker compose --profile tools run --rm copilot ask "$(Q)"

m1: test up probe
	@echo "M1 OK: stack is up; 'make logs' to watch, 'make down' to stop."

m2: test outage outage-restart
	@echo "M2 OK: zero-loss outage tests passed; results in results/."

m3: test up test-ingest-db
	@echo "waiting 60 s for data..." && sleep 60
	# Only rows written in the last 45 s, so a backlog from an earlier run cannot skew it.
	scripts/latency_report.sh '45 seconds'
	@echo "M3 OK: dashboards at http://localhost:3000"

# The live check waits for 26 fault-free minutes before it starts (thermal settling), so on a stack that just had faults the whole target can take over an hour.
m4: test eval detect-live
	@echo "M4 OK: offline report in results/m4/report.md; live check in results/m4-live-*/"

m5: test retrieval-eval copilot-baseline copilot-eval-local
	@echo "M5 OK: reports in results/m5-ollama/ and results/m5-baseline/"
