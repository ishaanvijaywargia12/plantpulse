# Built from the repository root (see compose.yaml): the image includes the simulator's models
# so it can generate its healthy training data and train at build time, reproducibly.
FROM python:3.12-slim
WORKDIR /app
COPY detect/requirements.txt detect/requirements-dev.txt ./
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt -r requirements-dev.txt
COPY sim/plantsim ./plantsim
COPY detect/plantdetect ./plantdetect
# Train on 24 simulated healthy hours (seed 11). Deterministic: same code, same model.
RUN python -m plantdetect.train --out /app/models/models.joblib
COPY detect/tests ./tests
COPY detect/config ./config
RUN useradd --uid 10001 detect
USER detect
EXPOSE 9466
CMD ["python", "-m", "plantdetect.service"]
