#pragma once
#include "config.hpp"
#include "calldata_builder.hpp"
#include "tx_signer.hpp"
#include "nonce_manager.hpp"
#include "submitter.hpp"

#include <string>

namespace snipe {

class SellEngine {
public:
    SellEngine(const Config& cfg,
               CalldataBuilder& builder,
               TxSigner& signer,
               NonceManager& nonces,
               Submitter& submitter);

    // ERC20 approve(aggregator, uint256.max) — send once before first sell.
    // Returns tx_hash on success. Throws on error.
    std::string send_approve(const std::string& token_addr);

    // Sign + submit sell for amount_wei token-wei units.
    // Uses copy gas (minimum) and 100% slippage (amountOutMin in template).
    // Returns SubmitResult.
    SubmitResult send_sell(const std::string& token_addr, double amount_wei);

    // Whether the sell calldata template is configured and ready.
    bool builder_sell_ready() const { return builder_.sell_ready(); }

private:
    const Config&     cfg_;
    CalldataBuilder&  builder_;
    TxSigner&         signer_;
    NonceManager&     nonces_;
    Submitter&        submitter_;
};

} // namespace snipe
