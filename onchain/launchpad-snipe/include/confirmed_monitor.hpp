#pragma once
// ConfirmedMonitor — catches KOL swaps visible only after block confirmation.
//
// Use cases:
//   - KOLs using private mempool (e.g. K via BlockRazor at 1 gwei) — never appear pending.
//   - Cross-validation: confirm that pending hits actually landed on-chain.
//
// Detection:
//   HTTP poll: eth_blockNumber every 500ms (~2 CU/s, negligible)
//   HTTP fetch: eth_getBlockByNumber(n, true) when a new block arrives and tokens are watched
//   Fires same OnKolSignalCallback as MempoolListener with:
//     ptx.detection_type = DetectionType::CONFIRMED
//     ptx.block_number   = block number where tx was confirmed
//
// Uses HTTP-only — does NOT consume a WSS connection slot.

#include "config.hpp"
#include "token_registry.hpp"
#include "types.hpp"
#include "mempool_listener.hpp"   // reuse OnKolSignalCallback

#include <atomic>
#include <string>

namespace snipe {

class ConfirmedMonitor {
public:
    ConfirmedMonitor(const Config& cfg, TokenRegistry& registry,
                     OnKolSignalCallback cb);
    ~ConfirmedMonitor();

    ConfirmedMonitor(const ConfirmedMonitor&) = delete;
    ConfirmedMonitor& operator=(const ConfirmedMonitor&) = delete;

    void run();
    void stop();
    bool is_running() const { return running_.load(); }

private:
    // Returns current chain head block number (0 on failure).
    uint64_t fetch_block_number() const;

    // Fetch full block (with all txs) by block number. Returns {} on failure.
    nlohmann::json fetch_block(uint64_t block_number) const;

    // Scan all txs in a block for KOL swaps on watched tokens.
    void scan_block(const nlohmann::json& block);

    const Config&       cfg_;
    TokenRegistry&      registry_;
    OnKolSignalCallback on_signal_;
    std::atomic<bool>   running_{false};
};

} // namespace snipe
