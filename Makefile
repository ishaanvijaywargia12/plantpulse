# One-command entry points. Everything runs in Docker; no local toolchain needed.
.PHONY: help test test-sim test-collector up down logs m1 m2 probe fault metrics outage outage-restart bench

PROBE_SECONDS ?= 30
SIM_API_PORT ?= 18080

help:
	@echo "make test            - simulator (pytest) + collector (GoogleTest under ASan/UBSan and TSan)"
	@echo "make m1              - build, start the stack, run the end-to-end probe (milestone 1)"
	@echo "make up | down | logs"
	@echo "make probe           - measure MQTT traffic for PROBE_SECONDS (stack must be up)"
	@echo "make fault M=pump-01 T=overheat D=120   - inject a fault by hand"
	@echo "make metrics         - show the collector's Prometheus metrics"
	@echo "make outage          - broker-outage test (store-and-forward, zero-loss check)"
	@echo "make outage-restart  - same, and restart the collector mid-outage"
	@echo "make bench           - throughput sweep with the libmodbus bench PLC (~6 min)"
	@echo "make m2              - tests + both outage tests (milestone 2)"

test: test-sim test-collector

test-sim:
	docker build -q -t plantpulse/sim:dev sim >/dev/null
	docker run --rm plantpulse/sim:dev python -m pytest -q -p no:cacheprovider

test-collector:
	docker build -q --target test -t plantpulse/collector-test:dev collector >/dev/null
	docker run --rm plantpulse/collector-test:dev

up:
	docker compose up -d --build --wait

down:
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

bench:
	bench/run_bench.sh

m2: test outage outage-restart
	@echo "M2 OK: zero-loss outage tests passed; results in results/."

m1: test up probe
	@echo "M1 OK: stack is up; 'make logs' to watch, 'make down' to stop."
