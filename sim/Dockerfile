FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir --root-user-action=ignore -r requirements.txt -r requirements-dev.txt
COPY plantsim ./plantsim
COPY tests ./tests
COPY tools ./tools
RUN useradd --uid 10001 sim && mkdir -p /data && chown sim /data
USER sim
EXPOSE 5020 5021 5022 8080
CMD ["python", "-m", "plantsim.server"]
