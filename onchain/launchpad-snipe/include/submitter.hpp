#pragma once
#include "decision.hpp"

#include <string>

namespace snipe {

struct SubmitResult {
    bool        success  = false;
    std::string tx_hash;
    std::string error;
    std::string provider;  // "quicknode" | "puissant" | "blockrazor"
};

class Submitter {
public:
    Submitter(const std::string& rpc_url,
              const std::string& puissant_url,
              const std::string& blockrazor_url,
              const std::string& blockrazor_key);

    // FRONT_RUN / FAST_COPY: fire to all available providers in parallel threads.
    // COPY: QuickNode only.
    // Returns first successful result, or last failure if all fail.
    SubmitResult send(const std::string& raw_tx_hex, TradeMode mode) const;

private:
    SubmitResult send_rpc(const std::string& raw_tx) const;
    SubmitResult send_puissant(const std::string& raw_tx) const;
    SubmitResult send_blockrazor(const std::string& raw_tx) const;

    std::string rpc_url_;
    std::string puissant_url_;
    std::string blockrazor_url_;
    std::string blockrazor_key_;
};

} // namespace snipe
