#pragma once
// Thread-safe nonce manager. Fetches pending nonce from RPC once at startup,
// then increments atomically per submitted tx. Never fetches per-tx (race-free).

#include <atomic>
#include <cstdint>
#include <string>

namespace snipe {

class NonceManager {
public:
    NonceManager() = default;

    // Fetch eth_getTransactionCount(addr, "pending") and initialise counter.
    // Throws on RPC failure.
    void init(const std::string& rpc_url, const std::string& address);

    // Return current nonce and increment atomically. Thread-safe.
    uint64_t next();

    uint64_t current() const { return nonce_.load(std::memory_order_relaxed); }

private:
    std::atomic<uint64_t> nonce_{0};
    std::atomic<bool>     initialised_{false};
};

} // namespace snipe
