# syntax=docker/dockerfile:1
# Multi-stage build:
#   deps    - compiler + library headers (Ubuntu 24.04 packages, licences in PLAN.md)
#   build   - Release build of the collector and tests
#   test    - Debug builds under ASan+UBSan and TSan; `docker run` executes both test suites
#   runtime - minimal image with only the binary and runtime shared libraries

FROM ubuntu:24.04 AS deps
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      g++ cmake ninja-build pkg-config \
      libmodbus-dev libmosquitto-dev nlohmann-json3-dev libgtest-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src

FROM deps AS build
COPY CMakeLists.txt ./
COPY src ./src
COPY tests ./tests
COPY tools ./tools
RUN cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Release && cmake --build build

FROM deps AS test
COPY CMakeLists.txt ./
COPY src ./src
COPY tests ./tests
COPY tools ./tools
RUN cmake -S . -B build-asan -G Ninja -DCMAKE_BUILD_TYPE=Debug -DPLANTPULSE_SANITIZER=address \
 && cmake --build build-asan \
 && cmake -S . -B build-tsan -G Ninja -DCMAKE_BUILD_TYPE=Debug -DPLANTPULSE_SANITIZER=thread \
 && cmake --build build-tsan
ENV UBSAN_OPTIONS=halt_on_error=1:print_stacktrace=1 \
    TSAN_OPTIONS=halt_on_error=1
CMD ["sh", "-c", "echo '== ASan+UBSan' && ctest --test-dir build-asan --output-on-failure && echo '== TSan' && ctest --test-dir build-tsan --output-on-failure"]

FROM ubuntu:24.04 AS runtime
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      libmodbus5 libmosquitto1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/build/plantpulse-collector /usr/local/bin/plantpulse-collector
COPY config/collector.json /etc/plantpulse/collector.json
# Store-and-forward directory. A named volume mounted here inherits this ownership.
RUN mkdir -p /var/lib/plantpulse/buffer && chown -R 10001 /var/lib/plantpulse
USER 10001
EXPOSE 9464
ENTRYPOINT ["plantpulse-collector"]
CMD ["--config", "/etc/plantpulse/collector.json"]

# Benchmark device simulator (bench/compose.yaml).
FROM ubuntu:24.04 AS bench-plc
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
      libmodbus5 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /src/build/plantpulse-bench-plc /usr/local/bin/plantpulse-bench-plc
USER 10001
ENTRYPOINT ["plantpulse-bench-plc"]
