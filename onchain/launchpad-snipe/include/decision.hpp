#pragma once
#include "config.hpp"
#include "types.hpp"
#include "token_registry.hpp"
#include "position_manager.hpp"

#include <string>

namespace snipe {

enum class TradeMode { FRONT_RUN, FAST_COPY, COPY };

inline const char* mode_str(TradeMode m) {
    switch (m) {
        case TradeMode::FRONT_RUN: return "front_run";
        case TradeMode::FAST_COPY: return "fast_copy";
        case TradeMode::COPY:      return "copy";
    }
    return "unknown";
}

struct Decision {
    enum class Action { TRADE, SKIP };
    Action      action    = Action::SKIP;
    TradeMode   mode      = TradeMode::COPY;
    double      size_bnb  = 0.0;
    double      gas_gwei  = 0.0;
    std::string reason;   // populated on SKIP for logging
};

class DecisionEngine {
public:
    DecisionEngine(const Config& cfg, PositionManager& positions,
                   const std::string& rpc_url);

    Decision evaluate(const PendingTx& ptx,
                      const std::string& token,
                      const TokenEntry& entry,
                      uint64_t ms_after_create) const;

private:
    // Fetch bonding curve mcap in USD via RPC eth_call on PROXY_MANAGER.
    // Returns -1.0 on error/timeout (caller should proceed without the gate).
    double fetch_mcap_usd(const std::string& token) const;

    // Select mode from KOL gas price (for auto mode) or from cfg.mode override.
    TradeMode select_mode(double kol_gas_gwei, double& out_our_gas) const;

    const Config&    cfg_;
    PositionManager& positions_;
    std::string      rpc_url_;
};

} // namespace snipe
