# Built from the repository root: scenario generation for the eval runs the simulator's
# models and the M4 detectors, so the image includes both, as the detect image does.
FROM python:3.12-slim
WORKDIR /app
COPY detect/requirements.txt ./detect-requirements.txt
COPY detect/requirements-dev.txt copilot/requirements.txt ./
RUN pip install --no-cache-dir --root-user-action=ignore \
      -r detect-requirements.txt -r requirements-dev.txt -r requirements.txt
COPY sim/plantsim ./plantsim
COPY detect/plantdetect ./plantdetect
COPY detect/config/detectors.json ./config/detectors.json
# Same deterministic training as the detect image (24 h healthy, seed 11).
RUN python -m plantdetect.train --out /app/models/models.joblib
ENV DETECT_CONFIG=/app/config/detectors.json DETECT_MODELS=/app/models/models.joblib
COPY copilot/corpus ./corpus
COPY copilot/eval ./eval
COPY copilot/plantcopilot ./plantcopilot
COPY copilot/tests ./tests
RUN useradd --uid 10001 copilot
USER copilot
ENTRYPOINT ["python", "-m", "plantcopilot"]
CMD ["--help"]
