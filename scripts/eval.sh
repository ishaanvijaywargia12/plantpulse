#!/usr/bin/env bash
# Offline detector evaluation (M4): train on healthy data, tune on validation, score on test.
# Writes results/m4/report.{json,md} and the chosen thresholds to detect/config/detectors.json,
# which the live service reads. About 3 minutes.
set -euo pipefail
cd "$(dirname "$0")/.."
docker build -q -f detect/Dockerfile -t plantpulse/detect:dev . >/dev/null
mkdir -p results/m4
docker run --rm --user "$(id -u)" \
  -v "$PWD/results/m4:/out" -v "$PWD/detect/config:/cfg" \
  plantpulse/detect:dev python -m plantdetect.evaluate --out /out --config /cfg/detectors.json
# The service image bakes in detect/config, so rebuild it with the new thresholds.
docker build -q -f detect/Dockerfile -t plantpulse/detect:dev . >/dev/null
