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
  src/log.cpp
  src/poller.cpp
  src/reading.cpp
  src/thread_pool.cpp)
target_include_directories(pp_core PUBLIC src)
target_link_libraries(pp_core PUBLIC pp_flags nlohmann_json::nlohmann_json Threads::Threads)

# I/O adapters: the thin layer over the C libraries.
add_library(pp_io STATIC
  src/modbus_client.cpp
  src/mqtt_publisher.cpp)
target_link_libraries(pp_io PUBLIC pp_core PkgConfig::MODBUS PkgConfig::MOSQUITTO)

add_executable(plantpulse-collector src/main.cpp)
target_link_libraries(plantpulse-collector PRIVATE pp_io)

if(PLANTPULSE_BUILD_TESTS)
  enable_testing()
  find_package(GTest REQUIRED)
  add_executable(collector_tests
    tests/test_bounded_queue.cpp
    tests/test_config.cpp
    tests/test_decode.cpp
    tests/test_poller.cpp
    tests/test_thread_pool.cpp)
  target_link_libraries(collector_tests PRIVATE pp_core GTest::gtest_main)
  include(GoogleTest)
  gtest_discover_tests(collector_tests)
endif()
