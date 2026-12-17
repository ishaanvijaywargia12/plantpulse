cmake_minimum_required(VERSION 3.25)
project(plantpulse_collector LANGUAGES CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(PLANTPULSE_BUILD_TESTS "Build GoogleTest unit tests" ON)
option(PLANTPULSE_WERROR "Treat warnings as errors" ON)
set(PLANTPULSE_SANITIZER "" CACHE STRING "Sanitizer build: '', 'address' (ASan+UBSan) or 'thread' (TSan)")

find_package(Threads REQUIRED)
find_package(nlohmann_json 3.11 REQUIRED)
find_package(PkgConfig REQUIRED)
pkg_check_modules(MODBUS REQUIRED IMPORTED_TARGET libmodbus)
pkg_check_modules(MOSQUITTO REQUIRED IMPORTED_TARGET libmosquitto)

# prometheus-cpp (MIT) is not packaged in Ubuntu 24.04. Fetch one pinned release, verified by
# SHA-256, and build only the "pull" part (HTTP /metrics via its bundled civetweb, MIT).
include(FetchContent)
set(ENABLE_PUSH OFF CACHE BOOL "" FORCE)
set(ENABLE_COMPRESSION OFF CACHE BOOL "" FORCE)
set(ENABLE_TESTING OFF CACHE BOOL "" FORCE)
set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
set(OVERRIDE_CXX_STANDARD_FLAGS OFF CACHE BOOL "" FORCE)
FetchContent_Declare(prometheus-cpp
  URL https://github.com/jupp0r/prometheus-cpp/releases/download/v1.3.0/prometheus-cpp-with-submodules.tar.gz
  URL_HASH SHA256=62bc2cc9772db2314dbaae506ae2a75c8ee897dab053d8729e86a637b018fdb6
  DOWNLOAD_EXTRACT_TIMESTAMP TRUE
  EXCLUDE_FROM_ALL)
FetchContent_MakeAvailable(prometheus-cpp)

# Shared warning/sanitizer flags, applied to every target through this interface library.
add_library(pp_flags INTERFACE)
target_compile_options(pp_flags INTERFACE -Wall -Wextra -Wpedantic -Wshadow -Wnon-virtual-dtor)
if(PLANTPULSE_WERROR)
  target_compile_options(pp_flags INTERFACE -Werror)
endif()
if(PLANTPULSE_SANITIZER STREQUAL "address")
  target_compile_options(pp_flags INTERFACE -fsanitize=address,undefined -fno-omit-frame-pointer)
  target_link_options(pp_flags INTERFACE -fsanitize=address,undefined)
elseif(PLANTPULSE_SANITIZER STREQUAL "thread")
  target_compile_options(pp_flags INTERFACE -fsanitize=thread)
  target_link_options(pp_flags INTERFACE -fsanitize=thread)
endif()

# Core: all logic, no network libraries. Unit tests link only this.
add_library(pp_core STATIC
  src/config.cpp
  src/disk_buffer.cpp
  src/forwarder.cpp
  src/histogram.cpp
  src/log.cpp
  src/poller.cpp
  src/reading.cpp
  src/thread_pool.cpp)
target_include_directories(pp_core PUBLIC src)
target_link_libraries(pp_core PUBLIC pp_flags nlohmann_json::nlohmann_json Threads::Threads)

# I/O adapters: the thin layer over the C libraries.
add_library(pp_io STATIC
  src/metrics_exporter.cpp
  src/modbus_client.cpp
  src/mqtt_publisher.cpp)
target_link_libraries(pp_io PUBLIC pp_core PkgConfig::MODBUS PkgConfig::MOSQUITTO prometheus-cpp::pull)

add_executable(plantpulse-collector src/main.cpp)
target_link_libraries(plantpulse-collector PRIVATE pp_io)

# Load generator for the throughput benchmark (bench/), not shipped in the runtime image.
add_executable(plantpulse-bench-plc tools/bench_plc.cpp)
target_link_libraries(plantpulse-bench-plc PRIVATE pp_flags PkgConfig::MODBUS Threads::Threads)

if(PLANTPULSE_BUILD_TESTS)
  enable_testing()
  find_package(GTest REQUIRED)
  add_executable(collector_tests
    tests/test_ack_window.cpp
    tests/test_bounded_queue.cpp
    tests/test_config.cpp
    tests/test_decode.cpp
    tests/test_disk_buffer.cpp
    tests/test_forwarder.cpp
    tests/test_histogram.cpp
    tests/test_poller.cpp
    tests/test_thread_pool.cpp)
  target_link_libraries(collector_tests PRIVATE pp_core GTest::gtest_main)
  include(GoogleTest)
  gtest_discover_tests(collector_tests)
endif()
