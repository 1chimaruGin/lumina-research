#pragma once

#include "config.hpp"
#include "token_registry.hpp"

#include <atomic>
#include <functional>
#include <string>

namespace snipe {

// Subscribes to eth_subscribe("logs") on PROXY_MANAGER for TOKEN_CREATE events.
// Filters by magnetic dev set. Adds matching tokens to registry with 60s TTL.
// on_token_added: called immediately after each token enters the registry.
//                 Use to wake the mempool listener with zero delay.
class DevMonitor {
public:
    explicit DevMonitor(const Config& cfg, TokenRegistry& registry,
                        std::function<void()> on_token_added = nullptr);
    ~DevMonitor();

    DevMonitor(const DevMonitor&) = delete;
    DevMonitor& operator=(const DevMonitor&) = delete;

    void run();
    void stop();
    bool is_running() const { return running_.load(); }

private:
    const Config&          cfg_;
    TokenRegistry&         registry_;
    std::function<void()>  on_token_added_;
    std::atomic<bool>      running_{false};
    std::atomic<int>       ws_fd_{-1};    // raw fd — closed in stop() to unblock ws.read()

    void connect_and_subscribe();
    void handle_log(const std::string& topic0, const std::string& data,
                    const std::vector<std::string>& topics);
};

}  // namespace snipe
