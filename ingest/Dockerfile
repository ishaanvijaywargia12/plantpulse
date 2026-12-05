FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt -r requirements-dev.txt
COPY plantingest ./plantingest
COPY tests ./tests
RUN useradd --uid 10001 ingest
USER ingest
EXPOSE 9465
CMD ["python", "-m", "plantingest.service"]
