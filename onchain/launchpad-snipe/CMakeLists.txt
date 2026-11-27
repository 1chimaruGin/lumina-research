cmake_minimum_required(VERSION 3.20)
project(launchpad-snipe CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

# Aggressive optimizations for low latency
set(CMAKE_CXX_FLAGS_RELEASE "-O3 -march=native -mtune=native -flto -DNDEBUG")
if(NOT CMAKE_BUILD_TYPE)
    set(CMAKE_BUILD_TYPE Release)
endif()

find_package(Boost 1.80 REQUIRED COMPONENTS system)
find_package(OpenSSL REQUIRED)
find_package(CURL REQUIRED)
find_package(nlohmann_json REQUIRED)
find_package(Threads REQUIRED)
find_package(yaml-cpp REQUIRED)

# ── Shared sources (used by both probe and sniper) ────────────────────────────
set(COMMON_SOURCES
    src/config.cpp
    src/token_registry.cpp
    src/dev_monitor.cpp
    src/mempool_listener.cpp
)

set(COMMON_LIBS
    Boost::system
    OpenSSL::SSL
    OpenSSL::Crypto
    CURL::libcurl
    nlohmann_json::nlohmann_json
    yaml-cpp::yaml-cpp
    Threads::Threads
)

# ── probe — monitoring only, no execution ─────────────────────────────────────
add_executable(probe
    src/main_probe.cpp
    ${COMMON_SOURCES}
)
target_include_directories(probe PRIVATE ${CMAKE_SOURCE_DIR}/include)
target_link_libraries(probe PRIVATE ${COMMON_LIBS})

# ── sniper — full execution layer ─────────────────────────────────────────────
add_executable(sniper
    src/main_sniper.cpp
    ${COMMON_SOURCES}
    src/tx_signer.cpp
    src/calldata_builder.cpp
    src/nonce_manager.cpp
    src/position_manager.cpp
    src/decision.cpp
    src/submitter.cpp
    src/price_tracker.cpp
    src/sell_engine.cpp
    src/exit_manager.cpp
)
target_include_directories(sniper PRIVATE ${CMAKE_SOURCE_DIR}/include)
target_link_libraries(sniper PRIVATE ${COMMON_LIBS})

# ── Unit tests ────────────────────────────────────────────────────────────────
add_executable(test_probe
    tests/test_probe.cpp
    src/token_registry.cpp
    src/tx_signer.cpp
    src/calldata_builder.cpp
    src/nonce_manager.cpp
    src/position_manager.cpp
)
target_include_directories(test_probe PRIVATE ${CMAKE_SOURCE_DIR}/include)
target_link_libraries(test_probe PRIVATE
    OpenSSL::SSL
    OpenSSL::Crypto
    CURL::libcurl
    Threads::Threads
)

enable_testing()
add_test(NAME probe_unit_tests COMMAND test_probe)
